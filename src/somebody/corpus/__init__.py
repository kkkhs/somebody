"""Corpus ingestion, full re-cleaning, deduplication, and SHA256 lock verification."""

from somebody.corpus.cleaner import CLEAN_RULES_VERSION, clean_utterance
from somebody.corpus.importers import import_raw_utterances
from somebody.corpus.lock import CorpusLockError, VerifiedCorpus, verify_corpus_lock
from somebody.corpus.pipeline import BuildResult, build_corpus

__all__ = [
    "BuildResult",
    "CLEAN_RULES_VERSION",
    "CorpusLockError",
    "VerifiedCorpus",
    "build_corpus",
    "clean_utterance",
    "import_raw_utterances",
    "verify_corpus_lock",
]
