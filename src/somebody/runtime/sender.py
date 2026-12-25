"""Human-paced burst sender with per-chat serial lock, topic thread preservation, and provenance check."""

from __future__ import annotations

import asyncio
import random
from typing import Awaitable, Callable

from somebody.adapters.base import IMAdapter
from somebody.models import IncomingMessage, ReplyItem, TypingDelayConfig
from somebody.selector.dedup import DedupManager


class HumanPacedSender:
    """Delivers 1..N burst messages + optional sticker with natural typing cadence and serial per-chat locking."""

    def __init__(
        self,
        adapter: IMAdapter,
        dedup: DedupManager,
        typing_config: TypingDelayConfig | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: random.Random | None = None,
    ) -> None:
        self.adapter = adapter
        self.dedup = dedup
        self.typing_config = typing_config or TypingDelayConfig()
        self._sleep = sleep_fn
        self._rng = rng or random.Random()

    def compute_typing_delay(self, text: str) -> float:
        cfg = self.typing_config
        raw = len(text) * cfg.per_char_seconds
        clamped = max(cfg.min_seconds, min(cfg.max_seconds, raw))
        jitter = self._rng.uniform(0.9, 1.1)
        return max(cfg.min_seconds, min(cfg.max_seconds, clamped * jitter))

    def compute_sticker_pause(self) -> float:
        cfg = self.typing_config
        return self._rng.uniform(cfg.sticker_pause_min_seconds, cfg.sticker_pause_max_seconds)

    async def send_burst(
        self,
        trigger_msg: IncomingMessage,
        items: list[ReplyItem],
    ) -> list[tuple[ReplyItem, str]]:
        """Send burst items serially per chat.

        - Item 1 quotes/replies to trigger_msg.
        - If trigger_msg is inside a topic thread (thread_id or root_id), ALL follow-ups remain in that thread.
        - Item 2+ waits a char-length-scaled typing delay; stickers wait a natural pause.
        - Final pre-send provenance validation is enforced inside IMAdapter on every item.
        """
        if not items:
            return []

        in_topic = bool(trigger_msg.thread_id or trigger_msg.root_id)
        sent_results: list[tuple[ReplyItem, str]] = []

        async with self.dedup.get_chat_send_lock(trigger_msg.chat_id):
            for idx, item in enumerate(items):
                if idx > 0:
                    if item.kind == "sticker":
                        await self._sleep(self.compute_sticker_pause())
                    else:
                        await self._sleep(self.compute_typing_delay(item.text))

                if idx == 0:
                    reply_to = trigger_msg.message_id
                    reply_in_thread = in_topic
                elif in_topic:
                    # Keep every follow-up inside the exact same Feishu topic thread
                    reply_to = trigger_msg.message_id
                    reply_in_thread = True
                else:
                    reply_to = None
                    reply_in_thread = False

                if item.kind == "text":
                    msg_id = await self.adapter.send_text(
                        trigger_msg.chat_id,
                        item.text,
                        reply_to_message_id=reply_to,
                        reply_in_thread=reply_in_thread,
                        is_echo=False,
                    )
                else:
                    msg_id = await self.adapter.send_sticker(
                        trigger_msg.chat_id,
                        item.id,
                        reply_to_message_id=reply_to,
                        reply_in_thread=reply_in_thread,
                    )
                sent_results.append((item, msg_id))

        return sent_results

    async def send_echo(self, trigger_msg: IncomingMessage, echo_text: str) -> str:
        """Send a plain non-quoted echo message under the per-chat serial send lock."""
        async with self.dedup.get_chat_send_lock(trigger_msg.chat_id):
            return await self.adapter.send_text(
                trigger_msg.chat_id,
                echo_text,
                reply_to_message_id=None,
                reply_in_thread=False,
                is_echo=True,
            )
