"""Weighted random sampling across surviving reply candidates."""

from __future__ import annotations

import random

from somebody.models import ReplyCandidate


class WeightedSampler:
    """Samples one surviving candidate according to rank-indexed weights (default 6:3:1)."""

    def __init__(
        self,
        weights: list[float] | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.weights = list(weights) if weights else [6.0, 3.0, 1.0]
        if any(w <= 0 for w in self.weights):
            raise ValueError("All candidate weights must be positive")
        self._rng = rng or random.Random()

    def weight_for_rank(self, rank: int) -> float:
        idx = max(0, rank - 1)
        if idx < len(self.weights):
            return self.weights[idx]
        return self.weights[-1]

    def sample(self, candidates: list[ReplyCandidate]) -> ReplyCandidate:
        if not candidates:
            raise ValueError("Cannot sample from an empty candidate list")
        if len(candidates) == 1:
            return candidates[0]
        cand_weights = [self.weight_for_rank(c.rank) for c in candidates]
        return self._rng.choices(candidates, weights=cand_weights, k=1)[0]
