"""4-category per-chat deduplication, concurrent reservation lock, serial send lock, and audit replay."""

from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from somebody.corpus.lock import VerifiedCorpus
from somebody.models import DedupConfig, ReplyCandidate, ReplyItem, Sticker


@dataclass(frozen=True, slots=True)
class SentRecord:
    timestamp: float
    kind: str  # "text" | "sticker"
    item_id: str
    text: str


@dataclass(slots=True)
class Reservation:
    reservation_id: str
    chat_id: str
    items: list[ReplyItem]
    created_at: float


@dataclass(slots=True)
class ChatHistoryState:
    sent: deque[SentRecord] = field(default_factory=deque)
    pending: dict[str, list[ReplyItem]] = field(default_factory=dict)


@dataclass(slots=True)
class AvoidSnapshot:
    avoid_texts: set[str]
    avoid_stickers: set[str]
    prompt_lines: list[str]


class DedupManager:
    """Enforces 4-category per-chat deduplication + atomic concurrent reservation + per-chat serial send lock."""

    def __init__(
        self,
        config: DedupConfig | None = None,
        corpus: VerifiedCorpus | None = None,
        stickers: list[Sticker] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config or DedupConfig()
        self.corpus = corpus
        self.stickers_by_id = {s.id.upper(): s for s in (stickers or [])}
        self._clock = clock
        self._chats: dict[str, ChatHistoryState] = {}
        self._reserve_lock = asyncio.Lock()
        self._chat_send_locks: dict[str, asyncio.Lock] = {}
        self._res_seq = 0

    def _state(self, chat_id: str) -> ChatHistoryState:
        state = self._chats.get(chat_id)
        if state is None:
            state = ChatHistoryState()
            self._chats[chat_id] = state
        return state

    def get_chat_send_lock(self, chat_id: str) -> asyncio.Lock:
        """Return the per-chat serial send lock preventing interleaved burst replies."""
        lock = self._chat_send_locks.get(chat_id)
        if lock is None:
            lock = asyncio.Lock()
            self._chat_send_locks[chat_id] = lock
        return lock

    def compute_avoid(self, chat_id: str, trigger_text: str = "") -> AvoidSnapshot:
        """Compute active avoid sets across all 4 categories for a chat."""
        now = self._clock()
        state = self._state(chat_id)

        avoid_texts: set[str] = set()
        avoid_stickers: set[str] = set()
        prompt_lines: list[str] = []
        seen_prompt: set[str] = set()

        def _add_prompt_line(line: str) -> None:
            if line and line not in seen_prompt and len(prompt_lines) < self.config.avoid_prompt_max_lines:
                seen_prompt.add(line)
                prompt_lines.append(line)

        # Category 1: Exact utterance the other party just said (if present in corpus)
        stripped_trigger = (trigger_text or "").strip()
        if stripped_trigger:
            if self.corpus is None or self.corpus.contains_text(stripped_trigger):
                avoid_texts.add(stripped_trigger)
                if self.corpus is not None:
                    u = self.corpus.by_text.get(stripped_trigger)
                    if u is not None:
                        _add_prompt_line(f"{u.id}: {u.text}")
                else:
                    _add_prompt_line(stripped_trigger)

        # Category 4: In-flight concurrent reservations in this chat
        for items in state.pending.values():
            for item in items:
                if item.kind == "text":
                    avoid_texts.add(item.text)
                    _add_prompt_line(f"{item.id}: {item.text}")
                elif item.kind == "sticker":
                    sid = item.id.upper()
                    avoid_stickers.add(sid)
                    _add_prompt_line(f"{sid}: {item.text}")

        # Categories 2 & 3: Recent sent items (each burst text item & each sticker counts as 1 message)
        text_cutoff = now - self.config.text_recent_days * 86400.0
        sticker_cutoff = now - self.config.sticker_recent_days * 86400.0
        recent_list = list(state.sent)
        total = len(recent_list)

        # Iterate from newest to oldest so most recent items fill prompt_lines first
        for offset_from_end, rec in enumerate(reversed(recent_list)):
            rank_from_latest = offset_from_end + 1  # 1-based: 1 = most recent sent message
            if rec.kind == "text":
                if rank_from_latest <= self.config.text_recent_messages or rec.timestamp >= text_cutoff:
                    avoid_texts.add(rec.text)
                    _add_prompt_line(f"{rec.item_id}: {rec.text}")
            elif rec.kind == "sticker":
                if rank_from_latest <= self.config.sticker_recent_messages or rec.timestamp >= sticker_cutoff:
                    sid = rec.item_id.upper()
                    avoid_stickers.add(sid)
                    desc = rec.text or (self.stickers_by_id[sid].description if sid in self.stickers_by_id else "")
                    _add_prompt_line(f"{sid}: {desc}")

        # Prune very old records beyond both count & time windows
        max_keep_count = max(self.config.text_recent_messages, self.config.sticker_recent_messages, 100)
        oldest_cutoff = min(text_cutoff, sticker_cutoff)
        while len(state.sent) > max_keep_count and state.sent[0].timestamp < oldest_cutoff:
            state.sent.popleft()

        _ = total
        return AvoidSnapshot(
            avoid_texts=avoid_texts,
            avoid_stickers=avoid_stickers,
            prompt_lines=prompt_lines,
        )

    def _item_collides(self, item: ReplyItem, avoid: AvoidSnapshot) -> str | None:
        if item.kind == "text" and item.text in avoid.avoid_texts:
            return f"text:{item.id}"
        if item.kind == "sticker" and item.id.upper() in avoid.avoid_stickers:
            return f"sticker:{item.id.upper()}"
        return None

    def filter_candidates(
        self,
        chat_id: str,
        candidates: list[ReplyCandidate],
        trigger_text: str = "",
    ) -> tuple[list[ReplyCandidate], list[str], bool]:
        """Filter candidates against avoid sets.

        - If any item in a candidate hits an avoid rule, the entire candidate is filtered out.
        - If ALL candidates are filtered out, attempt unpolluted prefix rescue from candidates in rank order.
        Returns (surviving_candidates, filter_reasons, used_prefix_rescue).
        """
        avoid = self.compute_avoid(chat_id, trigger_text=trigger_text)
        surviving: list[ReplyCandidate] = []
        reasons: list[str] = []

        for cand in candidates:
            hit = None
            for item in cand.items:
                hit = self._item_collides(item, avoid)
                if hit is not None:
                    break
            if hit is None:
                surviving.append(cand)
            else:
                reasons.append(f"rank={cand.rank} blocked by {hit}")

        if surviving:
            return surviving, reasons, False

        # All candidates filtered: attempt unpolluted prefix rescue
        for cand in candidates:
            clean_prefix: list[ReplyItem] = []
            for item in cand.items:
                if self._item_collides(item, avoid) is not None:
                    break
                clean_prefix.append(item)
            if clean_prefix:
                rescued = ReplyCandidate(
                    rank=cand.rank,
                    items=clean_prefix,
                    truncated=True,
                    dropped_lines=list(cand.dropped_lines),
                )
                reasons.append(f"rank={cand.rank} rescued clean prefix ({len(clean_prefix)} items)")
                return [rescued], reasons, True

        return [], reasons, False

    async def reserve_selection(
        self,
        chat_id: str,
        candidates: list[ReplyCandidate],
        picker: Callable[[list[ReplyCandidate]], ReplyCandidate],
        trigger_text: str = "",
    ) -> tuple[ReplyCandidate | None, Reservation | None, list[str], bool]:
        """Atomically re-verify candidates under the global reservation lock, sample one, and reserve it."""
        async with self._reserve_lock:
            surviving, reasons, used_prefix = self.filter_candidates(
                chat_id=chat_id,
                candidates=candidates,
                trigger_text=trigger_text,
            )
            if not surviving:
                return None, None, reasons, used_prefix

            chosen = picker(surviving)
            self._res_seq += 1
            res_id = f"res-{self._res_seq}"
            state = self._state(chat_id)
            state.pending[res_id] = list(chosen.items)
            reservation = Reservation(
                reservation_id=res_id,
                chat_id=chat_id,
                items=list(chosen.items),
                created_at=self._clock(),
            )
            return chosen, reservation, reasons, used_prefix

    async def commit_reservation(self, reservation: Reservation, sent_items: list[ReplyItem] | None = None) -> None:
        """Commit actually sent items into history and release the pending reservation."""
        async with self._reserve_lock:
            state = self._state(reservation.chat_id)
            state.pending.pop(reservation.reservation_id, None)
            now = self._clock()
            to_record = reservation.items if sent_items is None else sent_items
            for item in to_record:
                state.sent.append(
                    SentRecord(
                        timestamp=now,
                        kind=item.kind,
                        item_id=item.id,
                        text=item.text,
                    )
                )

    async def release_reservation(self, reservation: Reservation) -> None:
        """Release a pending reservation without recording sent items (e.g., send aborted)."""
        async with self._reserve_lock:
            state = self._state(reservation.chat_id)
            state.pending.pop(reservation.reservation_id, None)

    def record_sent_direct(self, chat_id: str, items: list[ReplyItem], timestamp: float | None = None) -> None:
        """Synchronously record sent items (used during audit replay or offline simulation)."""
        ts = self._clock() if timestamp is None else timestamp
        state = self._state(chat_id)
        for item in items:
            state.sent.append(
                SentRecord(
                    timestamp=ts,
                    kind=item.kind,
                    item_id=item.id,
                    text=item.text,
                )
            )

    def replay_from_audit(self, audit_path: Path) -> int:
        """Replay historical sent text/sticker items from audit.jsonl on startup."""
        if not audit_path.is_file():
            return 0
        replayed = 0
        for line in audit_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            try:
                rec = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if rec.get("event") != "reply_sent":
                continue
            chat_id = str(rec.get("chat_id") or "")
            if not chat_id:
                continue
            ts = float(rec.get("timestamp", 0.0) or 0.0)
            raw_items = rec.get("sent_items") or []
            items: list[ReplyItem] = []
            for raw in raw_items:
                if not isinstance(raw, dict):
                    continue
                kind = str(raw.get("kind", ""))
                item_id = str(raw.get("id", ""))
                text = str(raw.get("text", ""))
                if kind == "text" and text:
                    items.append(ReplyItem(kind="text", id=item_id, text=text))
                elif kind == "sticker" and item_id:
                    items.append(ReplyItem(kind="sticker", id=item_id.upper(), text=text))
            if items:
                self.record_sent_direct(chat_id, items, timestamp=ts)
                replayed += len(items)
        return replayed
