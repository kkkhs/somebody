"""Trigger 3: High-reaction proactive reply watcher with 30s polling, 10m zero-stop, and instant event check."""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass
from typing import Awaitable, Callable

from somebody.models import HotReactionTriggerConfig, IncomingMessage


@dataclass(slots=True)
class WatchedMessage:
    message: IncomingMessage
    started_at: float
    last_polled_at: float = 0.0
    last_count: int = 0
    triggered: bool = False


class HotReactionWatcher:
    """Watches human group messages for emoji reaction spikes via background polling + instant event checks.

    - Polls reaction counts every 30s (configurable) to work around dropped Feishu reaction push events.
    - Stops watching after 10m (configurable) if reaction count is still 0.
    - Stops watching after 60m (configurable) regardless.
    - Immediately checks reaction count when an emoji reaction event arrives.
    - Triggers a pick-only reply quoting the message once count >= threshold (default 10), at most once.
    - NEVER watches messages from self or any other bot/app.
    """

    def __init__(
        self,
        config: HotReactionTriggerConfig,
        allowed_chat_ids: list[str],
        count_reactions: Callable[[str], Awaitable[int]],
        on_hot_triggered: Callable[[IncomingMessage, int], Awaitable[None]],
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.config = config
        self._allowed_chats: frozenset[str] = frozenset(allowed_chat_ids)
        self._count_reactions = count_reactions
        self._on_hot_triggered = on_hot_triggered
        self._clock = clock
        self._sleep = sleep_fn
        self._watched: dict[str, WatchedMessage] = {}
        self._triggered_ids: set[str] = set()
        self._stopping = False
        self._poll_task: asyncio.Task[None] | None = None

    @property
    def watched_message_ids(self) -> set[str]:
        return set(self._watched.keys())

    def start(self) -> None:
        if not self.config.enabled:
            return
        self._stopping = False
        if self._poll_task is None or self._poll_task.done():
            self._poll_task = asyncio.create_task(self._poll_loop(), name="hot-reaction-poller")

    async def stop(self) -> None:
        self._stopping = True
        if self._poll_task is not None and not self._poll_task.done():
            self._poll_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._poll_task
        self._poll_task = None

    def register_message(self, msg: IncomingMessage) -> bool:
        """Start watching a human group message in an allowed chat. Returns True if registered."""
        if not self.config.enabled or self._stopping:
            return False
        if msg.chat_type != "group":
            return False
        if not self._allowed_chats or msg.chat_id not in self._allowed_chats:
            return False
        # Strict rule: NEVER watch self or any other bot
        if msg.is_self or msg.sender_type != "user":
            return False
        if not msg.message_id or msg.message_id in self._triggered_ids or msg.message_id in self._watched:
            return False

        now = self._clock()
        self._watched[msg.message_id] = WatchedMessage(
            message=msg,
            started_at=now,
            last_polled_at=now,
        )
        return True

    async def check_message_now(self, message_id: str) -> bool:
        """Immediately inspect reaction count for a watched message (called on reaction events or poll tick)."""
        entry = self._watched.get(message_id)
        if entry is None or entry.triggered or message_id in self._triggered_ids:
            return False

        now = self._clock()
        elapsed = now - entry.started_at
        max_watch_sec = self.config.max_watch_minutes * 60.0
        zero_stop_sec = self.config.zero_stop_minutes * 60.0

        if elapsed >= max_watch_sec:
            self._watched.pop(message_id, None)
            return False

        try:
            count = await self._count_reactions(message_id)
        except Exception:
            return False

        entry.last_polled_at = now
        entry.last_count = count

        if count >= self.config.threshold:
            entry.triggered = True
            self._triggered_ids.add(message_id)
            self._watched.pop(message_id, None)
            await self._on_hot_triggered(entry.message, count)
            return True

        # Auto-stop if 10 minutes have elapsed and reaction count is still 0
        if count == 0 and elapsed >= zero_stop_sec:
            self._watched.pop(message_id, None)
            return False

        return False

    async def poll_once(self) -> int:
        """Run one full polling sweep across all watched messages. Returns count of triggered messages."""
        triggered = 0
        now = self._clock()
        for msg_id in list(self._watched.keys()):
            entry = self._watched.get(msg_id)
            if entry is None:
                continue
            elapsed = now - entry.started_at
            if elapsed >= self.config.max_watch_minutes * 60.0:
                self._watched.pop(msg_id, None)
                continue
            fired = await self.check_message_now(msg_id)
            if fired:
                triggered += 1
        return triggered

    async def _poll_loop(self) -> None:
        while not self._stopping:
            await self._sleep(self.config.poll_interval_seconds)
            await asyncio.sleep(0)
            if self._stopping:
                break
            await self.poll_once()
