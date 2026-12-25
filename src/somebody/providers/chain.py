"""Pluggable N-tier model + 2-tier model-free (default 6-tier) fallback chain."""

from __future__ import annotations

import time

from somebody.corpus.lock import VerifiedCorpus
from somebody.models import (
    ProvidersConfig,
    ProviderSpec,
    ReplyCandidate,
    SelectionTrace,
    Sticker,
)
from somebody.prompt.builder import BuiltPrompt
from somebody.providers.anthropic import AnthropicProvider
from somebody.providers.base import (
    BaseProvider,
    ProviderError,
    ProviderRequest,
    QuotaExceededError,
    ToolCallViolationError,
)
from somebody.providers.cli_agent import CLIAgentProvider
from somebody.providers.gemini import GeminiProvider
from somebody.providers.mock import MockLLMProvider
from somebody.providers.openai_compat import OpenAICompatProvider
from somebody.providers.quota import QuotaCircuitBreaker
from somebody.selector.dedup import DedupManager, Reservation
from somebody.selector.local_fallback import LocalFallbackSelector
from somebody.selector.parser import CandidateParser
from somebody.selector.sampler import WeightedSampler


def create_provider(
    spec: ProviderSpec,
    corpus: VerifiedCorpus | None = None,
    stickers: list[Sticker] | None = None,
) -> BaseProvider:
    """Instantiate a concrete provider from its ProviderSpec."""
    if spec.type == "openai_compat":
        return OpenAICompatProvider(spec)
    if spec.type == "gemini":
        return GeminiProvider(spec)
    if spec.type == "anthropic":
        return AnthropicProvider(spec)
    if spec.type == "cli_agent":
        return CLIAgentProvider(spec)
    if spec.type == "mock":
        if corpus is None:
            raise ValueError("MockLLMProvider requires a VerifiedCorpus")
        return MockLLMProvider(corpus=corpus, stickers=stickers, spec=spec)
    raise ValueError(f"Unsupported provider type: {spec.type!r}")


class ProviderChain:
    """Orchestrates ordered model providers + Tier N+1 local lexical match + Tier N+2 random floor."""

    def __init__(
        self,
        providers: list[BaseProvider],
        parser: CandidateParser,
        dedup: DedupManager,
        sampler: WeightedSampler,
        local_fallback: LocalFallbackSelector,
        quota_breaker: QuotaCircuitBreaker | None = None,
        enable_local_lexical: bool = True,
        enable_random_floor: bool = True,
    ) -> None:
        self.providers = providers
        self.parser = parser
        self.dedup = dedup
        self.sampler = sampler
        self.local_fallback = local_fallback
        self.quota_breaker = quota_breaker or QuotaCircuitBreaker()
        self.enable_local_lexical = enable_local_lexical
        self.enable_random_floor = enable_random_floor

    @classmethod
    def from_config(
        cls,
        config: ProvidersConfig,
        corpus: VerifiedCorpus,
        stickers: list[Sticker],
        parser: CandidateParser,
        dedup: DedupManager,
        sampler: WeightedSampler,
        quota_breaker: QuotaCircuitBreaker | None = None,
        mock_only: bool = False,
    ) -> ProviderChain:
        if mock_only:
            providers: list[BaseProvider] = [MockLLMProvider(corpus=corpus, stickers=stickers)]
        else:
            providers = [
                create_provider(spec, corpus=corpus, stickers=stickers)
                for spec in config.providers
                if spec.enabled
            ]
        local_fb = LocalFallbackSelector(
            corpus=corpus,
            min_lexical_score=config.fallback.local_min_score,
        )
        return cls(
            providers=providers,
            parser=parser,
            dedup=dedup,
            sampler=sampler,
            local_fallback=local_fb,
            quota_breaker=quota_breaker or QuotaCircuitBreaker(),
            enable_local_lexical=config.fallback.enable_local_lexical,
            enable_random_floor=config.fallback.enable_random_floor,
        )

    async def select_and_reserve(
        self,
        *,
        chat_id: str,
        trigger_type: str,
        prompt: BuiltPrompt,
        effective_target_text: str,
        trigger_text: str,
        images: list | None = None,
    ) -> tuple[SelectionTrace, Reservation | None]:
        """Try configured model tiers in order, then local lexical match, then random clean floor."""
        t_start = time.perf_counter()
        fallback_events: list[str] = []
        last_raw_output = ""
        last_parsed: list[ReplyCandidate] = []
        last_filtered_reasons: list[str] = []

        req = ProviderRequest(
            prompt=prompt,
            images=images or [],
            context_preview=effective_target_text,
        )

        # Model tiers (default Tiers 1..4)
        for idx, provider in enumerate(self.providers, start=1):
            bucket = provider.quota_bucket
            if self.quota_breaker.is_in_cooldown(bucket):
                rem = self.quota_breaker.remaining_seconds(bucket)
                fallback_events.append(f"tier{idx}:{provider.name}:skipped_cooldown({rem:.0f}s)")
                continue

            try:
                resp = await provider.generate(req)
            except QuotaExceededError as exc:
                applied = self.quota_breaker.record_quota_exceeded(
                    bucket=exc.bucket or bucket,
                    error_text=str(exc),
                    retry_after_seconds=exc.retry_after_seconds,
                    bucket_max_cooldown=provider.spec.max_cooldown_seconds,
                )
                fallback_events.append(f"tier{idx}:{provider.name}:quota_exceeded(cooldown={applied:.0f}s)")
                continue
            except ToolCallViolationError as exc:
                fallback_events.append(f"tier{idx}:{provider.name}:tool_violation({exc})")
                continue
            except ProviderError as exc:
                fallback_events.append(f"tier{idx}:{provider.name}:error({exc})")
                continue
            except Exception as exc:
                fallback_events.append(f"tier{idx}:{provider.name}:unexpected({exc})")
                continue

            self.quota_breaker.record_success(bucket)
            last_raw_output = resp.text
            parsed = self.parser.parse(resp.text)
            last_parsed = parsed
            if not parsed:
                fallback_events.append(f"tier{idx}:{provider.name}:zero_valid_candidates")
                continue

            chosen, reservation, reasons, used_prefix = await self.dedup.reserve_selection(
                chat_id=chat_id,
                candidates=parsed,
                picker=self.sampler.sample,
                trigger_text=trigger_text,
            )
            last_filtered_reasons = reasons
            if chosen is not None and reservation is not None:
                surviving_preview = [chosen] if used_prefix else [
                    c for c in parsed if all(f"rank={c.rank} blocked" not in r for r in reasons)
                ]
                trace = SelectionTrace(
                    trigger_type=trigger_type,
                    provider_name=provider.name,
                    provider_tier=idx,
                    raw_output=resp.text,
                    parsed_candidates=parsed,
                    surviving_candidates=surviving_preview or [chosen],
                    filtered_reasons=reasons,
                    selected_candidate=chosen,
                    selected_items=list(chosen.items),
                    used_prefix_rescue=used_prefix,
                    prompt_token_estimate=prompt.total_token_estimate,
                    static_prefix_token_estimate=prompt.static_token_estimate,
                    dynamic_suffix_token_estimate=prompt.dynamic_token_estimate,
                    latency_ms=(time.perf_counter() - t_start) * 1000.0,
                    fallback_events=fallback_events,
                )
                return trace, reservation

            fallback_events.append(f"tier{idx}:{provider.name}:all_candidates_deduped")

        # Model-free Tier 5: Local lexical overlap matcher
        lexical_tier = max(5, len(self.providers) + 1)
        if self.enable_local_lexical:
            avoid = self.dedup.compute_avoid(chat_id, trigger_text=trigger_text)
            lex_cand, lex_score = self.local_fallback.lexical_match(
                query_text=effective_target_text,
                avoid_texts=avoid.avoid_texts,
            )
            if lex_cand is not None:
                chosen, reservation, reasons, used_prefix = await self.dedup.reserve_selection(
                    chat_id=chat_id,
                    candidates=[lex_cand],
                    picker=lambda cands: cands[0],
                    trigger_text=trigger_text,
                )
                if chosen is not None and reservation is not None:
                    fallback_events.append(f"tier{lexical_tier}:local_lexical(score={lex_score:.3f})")
                    trace = SelectionTrace(
                        trigger_type=trigger_type,
                        provider_name="local_lexical",
                        provider_tier=lexical_tier,
                        raw_output=last_raw_output,
                        parsed_candidates=last_parsed,
                        surviving_candidates=[chosen],
                        filtered_reasons=[*last_filtered_reasons, *reasons],
                        selected_candidate=chosen,
                        selected_items=list(chosen.items),
                        used_prefix_rescue=used_prefix,
                        prompt_token_estimate=prompt.total_token_estimate,
                        static_prefix_token_estimate=prompt.static_token_estimate,
                        dynamic_suffix_token_estimate=prompt.dynamic_token_estimate,
                        latency_ms=(time.perf_counter() - t_start) * 1000.0,
                        fallback_events=fallback_events,
                    )
                    return trace, reservation
            fallback_events.append(f"tier{lexical_tier}:local_lexical:no_match")

        # Model-free Tier 6: Random clean utterance floor
        random_tier = lexical_tier + 1
        if self.enable_random_floor:
            avoid = self.dedup.compute_avoid(chat_id, trigger_text=trigger_text)
            rand_cand = self.local_fallback.random_floor(
                avoid_texts=avoid.avoid_texts,
                trigger_text=trigger_text,
            )
            chosen, reservation, reasons, _ = await self.dedup.reserve_selection(
                chat_id=chat_id,
                candidates=[rand_cand],
                picker=lambda cands: cands[0],
                trigger_text="",
            )
            if chosen is None or reservation is None:
                # Tiny corpus edge case where every sentence is in recent history: guarantee a reply anyway
                chosen = rand_cand
                reservation = Reservation(
                    reservation_id="res-floor-direct",
                    chat_id=chat_id,
                    items=list(rand_cand.items),
                    created_at=time.time(),
                )
            fallback_events.append(f"tier{random_tier}:random_floor")
            trace = SelectionTrace(
                trigger_type=trigger_type,
                provider_name="random_floor",
                provider_tier=random_tier,
                raw_output=last_raw_output,
                parsed_candidates=last_parsed,
                surviving_candidates=[chosen],
                filtered_reasons=[*last_filtered_reasons, *reasons],
                selected_candidate=chosen,
                selected_items=list(chosen.items),
                used_prefix_rescue=False,
                prompt_token_estimate=prompt.total_token_estimate,
                static_prefix_token_estimate=prompt.static_token_estimate,
                dynamic_suffix_token_estimate=prompt.dynamic_token_estimate,
                latency_ms=(time.perf_counter() - t_start) * 1000.0,
                fallback_events=fallback_events,
            )
            return trace, reservation

        trace = SelectionTrace(
            trigger_type=trigger_type,
            provider_name="none",
            provider_tier=0,
            raw_output=last_raw_output,
            parsed_candidates=last_parsed,
            surviving_candidates=[],
            filtered_reasons=last_filtered_reasons,
            selected_candidate=None,
            selected_items=[],
            prompt_token_estimate=prompt.total_token_estimate,
            static_prefix_token_estimate=prompt.static_token_estimate,
            dynamic_suffix_token_estimate=prompt.dynamic_token_estimate,
            latency_ms=(time.perf_counter() - t_start) * 1000.0,
            fallback_events=fallback_events,
        )
        return trace, None
