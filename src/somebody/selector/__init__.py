"""Selection pipeline: double-check parser, 4-category dedup, weighted sampler, local fallbacks."""

from somebody.selector.dedup import AvoidSnapshot, DedupManager, Reservation
from somebody.selector.local_fallback import LocalFallbackSelector, lexical_overlap_score
from somebody.selector.parser import CandidateParser, normalize_for_compare, texts_substantially_match
from somebody.selector.sampler import WeightedSampler

__all__ = [
    "AvoidSnapshot",
    "CandidateParser",
    "DedupManager",
    "LocalFallbackSelector",
    "Reservation",
    "WeightedSampler",
    "lexical_overlap_score",
    "normalize_for_compare",
    "texts_substantially_match",
]
