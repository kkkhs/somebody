"""Strict SHA256 corpus lock verification and immutable verified corpus view."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Mapping

from somebody.models import CorpusLock, CorpusManifest, Utterance


class CorpusLockError(RuntimeError):
    """Fail-closed exception raised whenever corpus integrity checks fail."""


def sha256_file(path: Path) -> str:
    """Compute hex SHA256 digest of a file."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class VerifiedCorpus:
    """Read-only verified corpus backed by corpus.lock.json."""

    def __init__(
        self,
        utterances: list[Utterance],
        manifest: CorpusManifest,
        lock: CorpusLock,
    ) -> None:
        self._utterances: tuple[Utterance, ...] = tuple(utterances)
        self._by_id: dict[int, Utterance] = {u.id: u for u in utterances}
        self._by_text: dict[str, Utterance] = {u.text: u for u in utterances}
        self._text_set: frozenset[str] = frozenset(self._by_text.keys())
        self.manifest = manifest
        self.lock = lock

    @property
    def utterances(self) -> tuple[Utterance, ...]:
        return self._utterances

    @property
    def by_id(self) -> Mapping[int, Utterance]:
        return self._by_id

    @property
    def by_text(self) -> Mapping[str, Utterance]:
        return self._by_text

    @property
    def text_set(self) -> frozenset[str]:
        return self._text_set

    def __len__(self) -> int:
        return len(self._utterances)

    def get(self, utterance_id: int) -> Utterance | None:
        return self._by_id.get(utterance_id)

    def contains_text(self, text: str) -> bool:
        return text in self._text_set

    def assert_exact_text(self, text: str) -> None:
        """Final pre-send guard: assert text exists verbatim in the locked corpus."""
        if text not in self._text_set:
            raise CorpusLockError(
                f"Pre-send provenance check FAILED: text is not in locked corpus (len={len(text)})"
            )


def write_manifest(path: Path, manifest: CorpusManifest) -> None:
    payload = asdict(manifest)
    payload["author_ids"] = list(manifest.author_ids)
    payload["chat_ids"] = list(manifest.chat_ids)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_lock(path: Path, lock: CorpusLock) -> None:
    payload = asdict(lock)
    payload["author_ids"] = list(lock.author_ids)
    payload["chat_ids"] = list(lock.chat_ids)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def create_corpus_lock(corpus_path: Path, manifest_path: Path, manifest: CorpusManifest) -> CorpusLock:
    """Generate a CorpusLock binding corpus.jsonl and manifest.json digests and metadata."""
    return CorpusLock(
        version=manifest.version,
        locked_at=datetime.now(UTC).isoformat(),
        record_count=manifest.record_count,
        author_ids=tuple(sorted(set(manifest.author_ids))),
        chat_ids=tuple(sorted(set(manifest.chat_ids))),
        corpus_sha256=sha256_file(corpus_path),
        manifest_sha256=sha256_file(manifest_path),
    )


def verify_corpus_lock(data_dir: Path) -> VerifiedCorpus:
    """Strictly verify corpus.jsonl, manifest.json, and corpus.lock.json. Fail-closed on any mismatch."""
    corpus_path = data_dir / "corpus.jsonl"
    manifest_path = data_dir / "manifest.json"
    lock_path = data_dir / "corpus.lock.json"

    for p in (corpus_path, manifest_path, lock_path):
        if not p.is_file():
            raise CorpusLockError(f"Missing required corpus artifact: {p}")

    try:
        manifest_raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        lock_raw = json.loads(lock_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CorpusLockError(f"Malformed JSON in manifest or lock file: {exc}") from exc

    try:
        manifest = CorpusManifest(
            version=int(manifest_raw["version"]),
            generated_at=str(manifest_raw["generated_at"]),
            record_count=int(manifest_raw["record_count"]),
            author_ids=tuple(sorted(str(x) for x in manifest_raw.get("author_ids", []))),
            chat_ids=tuple(sorted(str(x) for x in manifest_raw.get("chat_ids", []))),
            clean_rules_version=str(manifest_raw["clean_rules_version"]),
            corpus_sha256=str(manifest_raw["corpus_sha256"]),
        )
        lock = CorpusLock(
            version=int(lock_raw["version"]),
            locked_at=str(lock_raw["locked_at"]),
            record_count=int(lock_raw["record_count"]),
            author_ids=tuple(sorted(str(x) for x in lock_raw.get("author_ids", []))),
            chat_ids=tuple(sorted(str(x) for x in lock_raw.get("chat_ids", []))),
            corpus_sha256=str(lock_raw["corpus_sha256"]),
            manifest_sha256=str(lock_raw["manifest_sha256"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise CorpusLockError(f"Incomplete manifest.json or corpus.lock.json schema: {exc}") from exc

    actual_corpus_sha = sha256_file(corpus_path)
    actual_manifest_sha = sha256_file(manifest_path)

    if actual_corpus_sha != lock.corpus_sha256:
        raise CorpusLockError(
            f"corpus.jsonl SHA256 mismatch: expected {lock.corpus_sha256}, got {actual_corpus_sha}"
        )
    if manifest.corpus_sha256 != actual_corpus_sha:
        raise CorpusLockError(
            f"manifest.json corpus_sha256 mismatch: expected {manifest.corpus_sha256}, got {actual_corpus_sha}"
        )
    if actual_manifest_sha != lock.manifest_sha256:
        raise CorpusLockError(
            f"manifest.json SHA256 mismatch: expected {lock.manifest_sha256}, got {actual_manifest_sha}"
        )

    if manifest.version != lock.version:
        raise CorpusLockError(f"Version mismatch: manifest={manifest.version}, lock={lock.version}")
    if manifest.author_ids != lock.author_ids:
        raise CorpusLockError(f"author_ids mismatch: manifest={manifest.author_ids}, lock={lock.author_ids}")
    if manifest.chat_ids != lock.chat_ids:
        raise CorpusLockError(f"chat_ids mismatch: manifest={manifest.chat_ids}, lock={lock.chat_ids}")

    utterances: list[Utterance] = []
    seen_texts: set[str] = set()
    for idx, line in enumerate(corpus_path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            raise CorpusLockError(f"Unexpected blank line at corpus.jsonl:{idx}")
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise CorpusLockError(f"Malformed JSONL at corpus.jsonl:{idx}: {exc}") from exc
        if not isinstance(obj, dict) or "id" not in obj or "text" not in obj:
            raise CorpusLockError(f"Invalid corpus record at corpus.jsonl:{idx}")
        uid = int(obj["id"])
        text = str(obj["text"])
        count = int(obj.get("count", 1))
        if uid != idx:
            raise CorpusLockError(f"Non-compact utterance ID at line {idx}: expected {idx}, got {uid}")
        if not text:
            raise CorpusLockError(f"Empty utterance text at ID {uid}")
        if text in seen_texts:
            raise CorpusLockError(f"Duplicate utterance text at ID {uid}")
        if count < 1:
            raise CorpusLockError(f"Invalid utterance count at ID {uid}: {count}")
        seen_texts.add(text)
        utterances.append(Utterance(id=uid, text=text, count=count))

    if len(utterances) == 0:
        raise CorpusLockError("Verified corpus cannot be empty")
    if len(utterances) != manifest.record_count or len(utterances) != lock.record_count:
        raise CorpusLockError(
            f"Record count mismatch: actual={len(utterances)}, manifest={manifest.record_count}, lock={lock.record_count}"
        )

    return VerifiedCorpus(utterances=utterances, manifest=manifest, lock=lock)
