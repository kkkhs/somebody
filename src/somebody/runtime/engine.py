"""Core SomebodyEngine orchestrating triggers, context, prompt, provider chain, sender, audit, and graceful drain."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

from somebody.adapters.base import IMAdapter, InMemoryAdapter
from somebody.config import (
    load_persona_config,
    load_providers_config,
    load_stickers,
)
from somebody.context.builder import ContextBuilder, FormattedContext
from somebody.corpus.lock import VerifiedCorpus, verify_corpus_lock
from somebody.models import (
    IncomingMessage,
    PersonaConfig,
    ProvidersConfig,
    SelectionTrace,
    Sticker,
)
from somebody.prompt.builder import BuiltPrompt, PromptBuilder
from somebody.providers.chain import ProviderChain
from somebody.providers.quota import QuotaCircuitBreaker
from somebody.runtime.audit import AuditLogger
from somebody.runtime.sender import HumanPacedSender
from somebody.selector.dedup import DedupManager
from somebody.selector.parser import CandidateParser
from somebody.selector.sampler import WeightedSampler
from somebody.triggers.echo import EchoTrigger
from somebody.triggers.hot_reaction import HotReactionWatcher
from somebody.triggers.mention import MentionTrigger

logger = logging.getLogger(__name__)


class DemoLiveRefusedError(RuntimeError):
    """Fail-closed guard refusing to connect demo data (is_demo: true) to live IM unless explicitly overridden."""


@dataclass(slots=True)
class SimulationResult:
    context: FormattedContext
    prompt: BuiltPrompt
    trace: SelectionTrace


class SomebodyEngine:
    """Full end-to-end Pick-Only clone bot runtime."""

    def __init__(
        self,
        *,
        data_dir: Path,
        persona: PersonaConfig,
        corpus: VerifiedCorpus,
        stickers: list[Sticker],
        providers_config: ProvidersConfig,
        adapter: IMAdapter,
        audit_path: Path | None = None,
        mock_llm: bool = False,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        poll_sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.time,
        monotonic_clock: Callable[[], float] = time.monotonic,
        quota_breaker: QuotaCircuitBreaker | None = None,
    ) -> None:
        self.data_dir = data_dir
        self.persona = persona
        self.corpus = corpus
        self.stickers = stickers
        self.providers_config = providers_config
        self.adapter = adapter
        self.audit_path = audit_path
        self._sleep = sleep_fn
        self._stopping = False
        self._in_flight: set[asyncio.Task[None]] = set()

        # Bind locked corpus + sticker whitelist directly to the IM adapter for final pre-send enforcement
        self.adapter.bind_provenance(corpus, stickers)

        self.audit = AuditLogger(audit_path)
        self.dedup = DedupManager(
            config=persona.dedup,
            corpus=corpus,
            stickers=stickers,
            clock=clock,
        )
        if audit_path is not None and audit_path.is_file():
            replayed = self.dedup.replay_from_audit(audit_path)
            logger.info("Replayed %d sent items from %s", replayed, audit_path)

        self.parser = CandidateParser(corpus=corpus, stickers=stickers, max_burst=persona.max_burst)
        self.sampler = WeightedSampler(weights=persona.candidate_weights)
        self.prompt_builder = PromptBuilder(persona=persona, corpus=corpus, stickers=stickers)
        self.context_builder = ContextBuilder(
            bot_name=persona.name,
            config=persona.context,
            fetch_message=adapter.get_message,
            download_image=adapter.download_image,
        )
        self.quota_breaker = quota_breaker or QuotaCircuitBreaker(clock=monotonic_clock, wall_clock=clock)
        self.chain = ProviderChain.from_config(
            config=providers_config,
            corpus=corpus,
            stickers=stickers,
            parser=self.parser,
            dedup=self.dedup,
            sampler=self.sampler,
            quota_breaker=self.quota_breaker,
            mock_only=mock_llm,
        )
        self.sender = HumanPacedSender(
            adapter=adapter,
            dedup=self.dedup,
            typing_config=persona.typing_delay,
            sleep_fn=sleep_fn,
        )

        # Three triggers
        self.mention_trigger = MentionTrigger(persona.triggers.mention)
        self.echo_trigger = EchoTrigger(
            persona.triggers.echo,
            allowed_chat_ids=persona.triggers.mention.allowed_chat_ids,
        )
        self.hot_watcher = HotReactionWatcher(
            config=persona.triggers.hot_reaction,
            allowed_chat_ids=persona.triggers.mention.allowed_chat_ids,
            count_reactions=adapter.count_reactions,
            on_hot_triggered=self._on_hot_reaction_triggered,
            clock=monotonic_clock,
            sleep_fn=poll_sleep_fn,
        )

    @classmethod
    def from_data_dir(
        cls,
        data_dir: Path,
        *,
        providers_file: Path | None = None,
        adapter: IMAdapter | None = None,
        audit_path: Path | None = None,
        mock_llm: bool = False,
        apply_env_overrides: bool = True,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> SomebodyEngine:
        """Load and strictly verify all data-dir artifacts before constructing the engine."""
        persona = load_persona_config(data_dir, apply_env_overrides=apply_env_overrides)
        corpus = verify_corpus_lock(data_dir)
        stickers = load_stickers(data_dir)
        providers_cfg = load_providers_config(providers_file)
        resolved_adapter = adapter or InMemoryAdapter(require_sticker_image_key=False)
        return cls(
            data_dir=data_dir,
            persona=persona,
            corpus=corpus,
            stickers=stickers,
            providers_config=providers_cfg,
            adapter=resolved_adapter,
            audit_path=audit_path,
            mock_llm=mock_llm,
            sleep_fn=sleep_fn,
        )

    def assert_live_allowed(self, *, allow_demo_live: bool = False) -> None:
        """Enforce is_demo safety lock before connecting to real Feishu/Lark."""
        if self.persona.is_demo and not allow_demo_live:
            raise DemoLiveRefusedError(
                f"Refusing to connect demo persona '{self.persona.name}' (is_demo: true) to live IM. "
                "Use `somebody init <dir>` to create your own data directory, or pass --allow-demo-live explicitly."
            )

    def _track_task(self, coro: Awaitable[None]) -> asyncio.Task[None]:
        task = asyncio.create_task(coro)
        self._in_flight.add(task)
        task.add_done_callback(self._in_flight.discard)
        return task

    async def start(self, *, allow_demo_live: bool = False, is_live_im: bool = True) -> None:
        if is_live_im:
            self.assert_live_allowed(allow_demo_live=allow_demo_live)
        self._stopping = False
        self.hot_watcher.start()
        await self.adapter.start(
            on_message=self.handle_incoming_message,
            on_reaction=self.handle_reaction_event,
        )
        self.audit.write_event(
            "startup",
            {
                "persona": self.persona.name,
                "corpus_version": self.corpus.manifest.version,
                "corpus_count": len(self.corpus),
                "sticker_count": len(self.stickers),
                "is_demo": self.persona.is_demo,
            },
        )

    async def shutdown(self, timeout_seconds: float = 570.0) -> int:
        """Graceful shutdown: reject new triggers, stop adapter & watcher, drain in-flight tasks up to timeout."""
        self._stopping = True
        await self.hot_watcher.stop()
        await self.adapter.stop()

        pending = [t for t in self._in_flight if not t.done()]
        drained = len(pending)
        if pending:
            done, still_pending = await asyncio.wait(pending, timeout=timeout_seconds)
            for task in still_pending:
                task.cancel()
            if still_pending:
                await asyncio.gather(*still_pending, return_exceptions=True)
            drained = len(done)

        self.audit.write_event("shutdown", {"drained_tasks": drained})
        return drained

    async def handle_reaction_event(self, message_id: str, chat_id: str, emoji_type: str) -> None:
        if self._stopping:
            return
        _ = (chat_id, emoji_type)
        await self.hot_watcher.check_message_now(message_id)

    async def handle_incoming_message(self, msg: IncomingMessage) -> None:
        """Route an incoming message through Trigger 1 (@/DM), Trigger 2 (3-in-a-row echo), and Trigger 3 (hot watcher)."""
        if self._stopping:
            return

        # Seed context cache with every message we observe
        self.context_builder.seed_cache(msg)

        # Trigger 1: @mention or DM
        mention_decision = self.mention_trigger.evaluate(msg)
        if mention_decision.should_trigger:
            self._track_task(self._execute_pick_reply(msg, trigger_type=mention_decision.trigger_type))
            return

        # Trigger 3: Register human group messages for high-reaction watching (never bots)
        self.hot_watcher.register_message(msg)

        # Trigger 2: Group 3-in-a-row echo (bypasses LLM/corpus/stickers; blocks <at ...>)
        echo_decision = self.echo_trigger.observe(msg)
        if echo_decision.should_echo:
            self._track_task(self._execute_echo(msg, echo_decision.echo_text))

    async def _on_hot_reaction_triggered(self, msg: IncomingMessage, reaction_count: int) -> None:
        if self._stopping:
            return
        logger.info("Hot reaction trigger fired for msg=%s (count=%d)", msg.message_id, reaction_count)
        self._track_task(self._execute_pick_reply(msg, trigger_type="hot_reaction"))

    async def _execute_echo(self, msg: IncomingMessage, echo_text: str) -> None:
        try:
            await self.sender.send_echo(msg, echo_text)
            self.audit.log_echo_sent(
                chat_id=msg.chat_id,
                trigger_message_id=msg.message_id,
                text=echo_text,
            )
        except Exception:
            logger.exception("Failed sending echo in chat=%s", msg.chat_id)

    async def _execute_pick_reply(self, msg: IncomingMessage, *, trigger_type: str) -> None:
        ctx = await self.context_builder.build(msg)
        avoid = self.dedup.compute_avoid(msg.chat_id, trigger_text=ctx.effective_target_text)
        prompt = self.prompt_builder.build(
            conversation_context=ctx.text,
            avoid_lines=avoid.prompt_lines,
        )
        trace, reservation = await self.chain.select_and_reserve(
            chat_id=msg.chat_id,
            trigger_type=trigger_type,
            prompt=prompt,
            effective_target_text=ctx.effective_target_text,
            trigger_text=ctx.effective_target_text,
            images=ctx.images,
        )
        if reservation is None or not trace.selected_items:
            return

        sent_items = []
        try:
            sent_pairs = await self.sender.send_burst(msg, trace.selected_items)
            sent_items = [pair[0] for pair in sent_pairs]
            await self.dedup.commit_reservation(reservation, sent_items=sent_items)
            self.audit.log_reply_sent(
                chat_id=msg.chat_id,
                trigger_message_id=msg.message_id,
                trace=trace,
                sent_items=sent_items,
            )
        except Exception:
            if sent_items:
                await self.dedup.commit_reservation(reservation, sent_items=sent_items)
            else:
                await self.dedup.release_reservation(reservation)
            logger.exception("Failed sending pick-only reply in chat=%s", msg.chat_id)

    async def simulate_turn(
        self,
        message_text: str,
        *,
        chat_id: str = "sim-chat-1",
        sender_id: str = "sim-user-1",
        parent_msg: IncomingMessage | None = None,
        record_dedup: bool = True,
    ) -> SimulationResult:
        """Run one full local sandbox selection turn without connecting to any external IM."""
        if parent_msg is not None:
            self.context_builder.seed_cache(parent_msg)
            if isinstance(self.adapter, InMemoryAdapter):
                self.adapter.messages_by_id[parent_msg.message_id] = parent_msg

        msg = IncomingMessage(
            message_id=f"sim-in-{int(time.time() * 1000)}",
            chat_id=chat_id,
            chat_type="group",
            sender_id=sender_id,
            sender_type="user",
            is_self=False,
            msg_type="text",
            text=message_text,
            is_mention_bot=True,
            parent_id=parent_msg.message_id if parent_msg else None,
            created_at=time.time(),
        )
        ctx = await self.context_builder.build(msg)
        avoid = self.dedup.compute_avoid(chat_id, trigger_text=ctx.effective_target_text)
        prompt = self.prompt_builder.build(
            conversation_context=ctx.text,
            avoid_lines=avoid.prompt_lines,
        )
        trace, reservation = await self.chain.select_and_reserve(
            chat_id=chat_id,
            trigger_type="simulate",
            prompt=prompt,
            effective_target_text=ctx.effective_target_text,
            trigger_text=ctx.effective_target_text,
            images=ctx.images,
        )
        if reservation is not None:
            if record_dedup and trace.selected_items:
                # Also verify through adapter provenance guard!
                await self.sender.send_burst(msg, trace.selected_items)
                await self.dedup.commit_reservation(reservation, sent_items=trace.selected_items)
            else:
                await self.dedup.release_reservation(reservation)

        return SimulationResult(context=ctx, prompt=prompt, trace=trace)
