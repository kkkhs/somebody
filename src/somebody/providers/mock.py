"""Deterministic offline mock LLM provider for local sandbox simulation and testing."""

from __future__ import annotations

import time

from somebody.corpus.lock import VerifiedCorpus
from somebody.models import ProviderSpec, Sticker
from somebody.providers.base import BaseProvider, ProviderRequest, ProviderResponse
from somebody.selector.local_fallback import lexical_overlap_score


class MockLLMProvider(BaseProvider):
    """Produces well-formed 3-candidate pick-only responses using only VerifiedCorpus + Stickers."""

    def __init__(
        self,
        corpus: VerifiedCorpus,
        stickers: list[Sticker] | None = None,
        spec: ProviderSpec | None = None,
    ) -> None:
        super().__init__(spec or ProviderSpec(name="mock-llm", type="mock", supports_vision=True))
        self.corpus = corpus
        self.stickers = stickers or []

    async def generate(self, request: ProviderRequest) -> ProviderResponse:
        t0 = time.perf_counter()
        query = request.context_preview or request.prompt.dynamic_suffix

        # Extract avoided text IDs and sticker IDs from the dynamic suffix
        avoided_ids: set[int] = set()
        avoided_stickers: set[str] = set()
        in_avoid = False
        for line in request.prompt.dynamic_suffix.splitlines():
            if "本次要避开的话" in line:
                in_avoid = True
                continue
            if in_avoid and line.startswith("【"):
                in_avoid = False
            if in_avoid and ":" in line:
                head = line.split(":", 1)[0].strip().upper()
                if head.isdigit():
                    avoided_ids.add(int(head))
                elif head.startswith("E") and head[1:].isdigit():
                    avoided_stickers.add(head)

        scored = [
            (lexical_overlap_score(query, u.text), u)
            for u in self.corpus.utterances
            if u.id not in avoided_ids
        ]
        if len(scored) < 4:
            scored = [(lexical_overlap_score(query, u.text), u) for u in self.corpus.utterances]
        scored.sort(key=lambda pair: (-pair[0], pair[1].id))

        picks = [u for _, u in scored[:6]]
        # Pad if corpus is tiny
        while len(picks) < 4:
            picks.append(self.corpus.utterances[len(picks) % len(self.corpus)])

        lines: list[str] = ["回复1："]
        lines.append(f"{picks[0].id}: {picks[0].text}")
        if len(picks) > 1 and picks[1].id != picks[0].id:
            lines.append(f"{picks[1].id}: {picks[1].text}")
        available_stickers = [s for s in self.stickers if s.id.upper() not in avoided_stickers]
        if available_stickers:
            st = available_stickers[0]
            lines.append(f"{st.id}: {st.description}")

        lines.append("")
        lines.append("回复2：")
        lines.append(f"{picks[2].id}: {picks[2].text}")

        lines.append("")
        lines.append("回复3：")
        lines.append(f"{picks[3].id}: {picks[3].text}")

        latency_ms = (time.perf_counter() - t0) * 1000.0
        return ProviderResponse(text="\n".join(lines), provider_name=self.name, latency_ms=latency_ms)
