"""5-step offline corpus pipeline with full historical re-cleaning and SHA256 locking."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from somebody.config import load_sources_config
from somebody.corpus.cleaner import CLEAN_RULES_VERSION, clean_utterance
from somebody.corpus.importers import import_raw_utterances
from somebody.corpus.lock import (
    VerifiedCorpus,
    create_corpus_lock,
    sha256_file,
    verify_corpus_lock,
    write_lock,
    write_manifest,
)
from somebody.models import CorpusLock, CorpusManifest, RawUtterance, SourcesConfig

RAW_HISTORY_FILENAME = ".corpus_raw.jsonl"


@dataclass(slots=True)
class BuildResult:
    data_dir: Path
    imported_count: int
    total_raw_count: int
    cleaned_kept_count: int
    cleaned_dropped_count: int
    unique_count: int
    manifest: CorpusManifest
    lock: CorpusLock
    verified: VerifiedCorpus


def _load_existing_raw_history(data_dir: Path) -> list[RawUtterance]:
    raw_path = data_dir / RAW_HISTORY_FILENAME
    if raw_path.is_file():
        records: list[RawUtterance] = []
        for line in raw_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            obj = json.loads(line)
            records.append(
                RawUtterance(
                    text=str(obj["text"]),
                    author_id=obj.get("author_id"),
                    chat_id=obj.get("chat_id"),
                    message_id=obj.get("message_id"),
                    timestamp=obj.get("timestamp"),
                    weight=int(obj.get("weight", 1)),
                )
            )
        return records

    # Bootstrap history from an existing corpus.jsonl when .corpus_raw.jsonl is absent.
    corpus_path = data_dir / "corpus.jsonl"
    if corpus_path.is_file():
        records = []
        for line in corpus_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            obj = json.loads(line)
            records.append(
                RawUtterance(
                    text=str(obj["text"]),
                    weight=max(1, int(obj.get("count", 1))),
                )
            )
        return records
    return []


def _save_raw_history(data_dir: Path, records: list[RawUtterance]) -> None:
    raw_path = data_dir / RAW_HISTORY_FILENAME
    lines = [
        json.dumps(
            {
                "text": r.text,
                "author_id": r.author_id,
                "chat_id": r.chat_id,
                "message_id": r.message_id,
                "timestamp": r.timestamp,
                "weight": r.weight,
            },
            ensure_ascii=False,
        )
        for r in records
    ]
    raw_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def _read_previous_version(data_dir: Path) -> int:
    manifest_path = data_dir / "manifest.json"
    if not manifest_path.is_file():
        return 0
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        return int(data.get("version", 0))
    except Exception:
        return 0


def build_corpus(
    data_dir: Path,
    input_path: Path | None = None,
    fmt: str = "auto",
    author_ids: list[str] | None = None,
    sources_file: Path | None = None,
    replace_history: bool = False,
    text_field: str | None = None,
) -> BuildResult:
    """Execute the full 5-step corpus build pipeline.

    1) Multi-format import (only saving target authors when author filtering is set).
    2) Full re-clean of ALL historical + newly imported records.
    3) Deduplicate and assign compact integer IDs 1..N while preserving occurrence counts.
    4) Bump version and write corpus.jsonl + manifest.json.
    5) Generate and verify corpus.lock.json.
    """
    data_dir.mkdir(parents=True, exist_ok=True)
    resolved_sources_path = sources_file or (data_dir / "sources.yaml")
    sources: SourcesConfig = load_sources_config(resolved_sources_path)

    effective_authors = list(dict.fromkeys([*(sources.author_ids or []), *(author_ids or [])]))
    effective_chats = list(dict.fromkeys(sources.chat_ids or []))

    # Step 1: Load historical raw records + import new input
    history: list[RawUtterance] = [] if replace_history else _load_existing_raw_history(data_dir)
    imported: list[RawUtterance] = []
    if input_path is not None:
        imported = import_raw_utterances(
            input_path=input_path,
            fmt=fmt,
            author_ids=effective_authors or None,
            chat_ids=effective_chats or None,
            text_field=text_field,
        )

    # Merge history + newly imported, deduplicating by message_id when present
    combined: list[RawUtterance] = []
    seen_msg_ids: set[str] = set()
    for rec in [*history, *imported]:
        # Re-enforce author filter across historical records as well
        if effective_authors and rec.author_id is not None and rec.author_id not in effective_authors:
            continue
        if rec.message_id:
            if rec.message_id in seen_msg_ids:
                continue
            seen_msg_ids.add(rec.message_id)
        combined.append(rec)

    _save_raw_history(data_dir, combined)

    # Step 2: Full re-clean across ALL historical + new records
    counts: Counter[str] = Counter()
    kept_raw = 0
    dropped_raw = 0
    observed_authors: set[str] = set(effective_authors)
    observed_chats: set[str] = set(effective_chats)

    for rec in combined:
        cleaned = clean_utterance(rec, sources=sources)
        if cleaned is None:
            dropped_raw += 1
            continue
        kept_raw += 1
        counts[cleaned] += max(1, rec.weight)
        if rec.author_id:
            observed_authors.add(rec.author_id)
        if rec.chat_id:
            observed_chats.add(rec.chat_id)

    if not counts:
        raise ValueError("Corpus build produced 0 valid utterances after cleaning.")

    # Step 3: Deduplicate and assign compact integer IDs 1..N (deterministic order: count desc, then text)
    ordered_items = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    corpus_path = data_dir / "corpus.jsonl"
    corpus_lines = [
        json.dumps({"id": idx, "text": text, "count": count}, ensure_ascii=False)
        for idx, (text, count) in enumerate(ordered_items, start=1)
    ]
    corpus_path.write_text("\n".join(corpus_lines) + "\n", encoding="utf-8")

    # Step 4: Increment version and write manifest.json
    new_version = _read_previous_version(data_dir) + 1
    corpus_sha = sha256_file(corpus_path)
    manifest = CorpusManifest(
        version=new_version,
        generated_at=datetime.now(UTC).isoformat(),
        record_count=len(ordered_items),
        author_ids=tuple(sorted(observed_authors)),
        chat_ids=tuple(sorted(observed_chats)),
        clean_rules_version=CLEAN_RULES_VERSION,
        corpus_sha256=corpus_sha,
    )
    manifest_path = data_dir / "manifest.json"
    write_manifest(manifest_path, manifest)

    # Step 5: Generate corpus.lock.json and immediately verify fail-closed
    lock = create_corpus_lock(corpus_path, manifest_path, manifest)
    lock_path = data_dir / "corpus.lock.json"
    write_lock(lock_path, lock)
    verified = verify_corpus_lock(data_dir)

    return BuildResult(
        data_dir=data_dir,
        imported_count=len(imported),
        total_raw_count=len(combined),
        cleaned_kept_count=kept_raw,
        cleaned_dropped_count=dropped_raw,
        unique_count=len(ordered_items),
        manifest=manifest,
        lock=lock,
        verified=verified,
    )
