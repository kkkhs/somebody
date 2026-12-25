"""Model-free fallback tiers: Tier 5 local lexical overlap matcher & Tier 6 random corpus floor."""

from __future__ import annotations

import random
import re
import unicodedata

from somebody.corpus.lock import VerifiedCorpus
from somebody.models import ReplyCandidate, ReplyItem

_ASCII_WORD_RE = re.compile(r"[a-z0-9]+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


def extract_lexical_features(text: str) -> tuple[set[str], set[str]]:
    """Extract (unigrams/words, CJK bigrams) for lexical overlap scoring."""
    norm = unicodedata.normalize("NFKC", text or "").lower()
    unigrams: set[str] = set(_ASCII_WORD_RE.findall(norm))
    bigrams: set[str] = set()

    for run in _CJK_RUN_RE.findall(norm):
        for ch in run:
            unigrams.add(ch)
        for i in range(len(run) - 1):
            bigrams.add(run[i : i + 2])
    return unigrams, bigrams


def lexical_overlap_score(query: str, candidate: str) -> float:
    """Compute weighted Dice overlap over CJK bigrams (weight 0.65) and unigrams/words (weight 0.35)."""
    q_uni, q_bi = extract_lexical_features(query)
    c_uni, c_bi = extract_lexical_features(candidate)
    if not q_uni or not c_uni:
        return 0.0

    uni_score = (2.0 * len(q_uni & c_uni)) / (len(q_uni) + len(c_uni))
    if q_bi and c_bi:
        bi_score = (2.0 * len(q_bi & c_bi)) / (len(q_bi) + len(c_bi))
        return 0.35 * uni_score + 0.65 * bi_score
    return uni_score


class LocalFallbackSelector:
    """Implements Tier 5 (local lexical overlap) and Tier 6 (random clean utterance guarantee)."""

    def __init__(
        self,
        corpus: VerifiedCorpus,
        min_lexical_score: float = 0.08,
        rng: random.Random | None = None,
    ) -> None:
        self.corpus = corpus
        self.min_lexical_score = min_lexical_score
        self._rng = rng or random.Random()

    def lexical_match(
        self,
        query_text: str,
        avoid_texts: set[str],
    ) -> tuple[ReplyCandidate | None, float]:
        """Tier 5: pick highest lexical overlap utterance strictly excluding avoid_texts."""
        if not (query_text or "").strip():
            return None, 0.0

        scored: list[tuple[float, int, str]] = []
        for u in self.corpus.utterances:
            if u.text in avoid_texts:
                continue
            score = lexical_overlap_score(query_text, u.text)
            if score >= self.min_lexical_score:
                scored.append((score, u.id, u.text))

        if not scored:
            return None, 0.0

        scored.sort(key=lambda item: (-item[0], item[1]))
        top_score = scored[0][0]
        # Break near-ties randomly among top 3 close matches for natural variety
        near_top = [s for s in scored[:5] if top_score - s[0] <= 0.03]
        chosen_score, chosen_id, chosen_text = self._rng.choice(near_top)
        cand = ReplyCandidate(
            rank=1,
            items=[ReplyItem(kind="text", id=str(chosen_id), text=chosen_text)],
        )
        return cand, chosen_score

    def random_floor(
        self,
        avoid_texts: set[str],
        trigger_text: str = "",
    ) -> ReplyCandidate:
        """Tier 6: pick a random clean verbatim utterance, guaranteeing a valid response."""
        pool = [u for u in self.corpus.utterances if u.text not in avoid_texts]
        if not pool and trigger_text:
            pool = [u for u in self.corpus.utterances if u.text != trigger_text.strip()]
        if not pool:
            pool = list(self.corpus.utterances)

        chosen = self._rng.choice(pool)
        return ReplyCandidate(
            rank=1,
            items=[ReplyItem(kind="text", id=str(chosen.id), text=chosen.text)],
        )
