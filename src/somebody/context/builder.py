"""Conversation context builder with reply-chain traversal, speaker labeling, and image handling."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from somebody.models import ContextConfig, ImageAttachment, IncomingMessage

_AT_TAG_RE = re.compile(r"<at\b[^>]*>.*?</at>", re.IGNORECASE | re.DOTALL)
_AT_PLACEHOLDER_RE = re.compile(r"@_user_\d+")
_MULTI_WS_RE = re.compile(r"[ \t]+")


@dataclass(slots=True)
class FormattedContext:
    """Prepared multi-turn context ready to inject into the dynamic prompt suffix."""

    text: str
    trigger_clean_text: str
    effective_target_text: str
    chain_messages: list[IncomingMessage] = field(default_factory=list)
    images: list[ImageAttachment] = field(default_factory=list)
    is_empty_mention_quote: bool = False


class _MessageCache:
    """In-memory TTL cache for fetched parent messages."""

    def __init__(self, ttl_seconds: float = 300.0, max_size: int = 512) -> None:
        self._ttl = ttl_seconds
        self._max_size = max_size
        self._store: dict[str, tuple[float, IncomingMessage | None]] = {}

    def get(self, message_id: str) -> tuple[bool, IncomingMessage | None]:
        entry = self._store.get(message_id)
        if entry is None:
            return False, None
        expires_at, msg = entry
        if time.monotonic() > expires_at:
            self._store.pop(message_id, None)
            return False, None
        return True, msg

    def set(self, message_id: str, msg: IncomingMessage | None) -> None:
        if len(self._store) >= self._max_size:
            oldest_key = next(iter(self._store))
            self._store.pop(oldest_key, None)
        self._store[message_id] = (time.monotonic() + self._ttl, msg)


def strip_mentions_from_text(text: str, mentions: list[dict[str, object]] | None = None) -> str:
    """Strip @mention tags and placeholders from incoming text to inspect the real body."""
    cleaned = _AT_TAG_RE.sub(" ", text or "")
    cleaned = _AT_PLACEHOLDER_RE.sub(" ", cleaned)
    if mentions:
        for m in mentions:
            key = str(m.get("key") or "")
            name = str(m.get("name") or "")
            if key:
                cleaned = cleaned.replace(key, " ")
            if name:
                cleaned = cleaned.replace(f"@{name}", " ")
    return _MULTI_WS_RE.sub(" ", cleaned).strip()


def extract_image_keys(msg: IncomingMessage) -> list[str]:
    """Extract image keys from IncomingMessage.image_keys and raw_content."""
    keys: list[str] = list(msg.image_keys)
    if msg.raw_content:
        try:
            parsed = json.loads(msg.raw_content)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            direct_key = parsed.get("image_key")
            if isinstance(direct_key, str) and direct_key and direct_key not in keys:
                keys.append(direct_key)
            # Rich-text post blocks
            post_obj = parsed
            if "content" not in post_obj:
                for val in post_obj.values():
                    if isinstance(val, dict) and "content" in val:
                        post_obj = val
                        break
            rows = post_obj.get("content")
            if isinstance(rows, list):
                for row in rows:
                    if not isinstance(row, list):
                        continue
                    for elem in row:
                        if isinstance(elem, dict) and elem.get("tag") == "img":
                            ik = elem.get("image_key")
                            if isinstance(ik, str) and ik and ik not in keys:
                                keys.append(ik)
    return keys


class ContextBuilder:
    """Builds multi-turn dialogue context along parent_id reply chains."""

    def __init__(
        self,
        bot_name: str,
        config: ContextConfig | None = None,
        fetch_message: Callable[[str], Awaitable[IncomingMessage | None]] | None = None,
        download_image: Callable[[str, str], Awaitable[tuple[bytes, str] | None]] | None = None,
    ) -> None:
        self.bot_name = bot_name
        self.config = config or ContextConfig()
        self._fetch_message = fetch_message
        self._download_image = download_image
        self._cache = _MessageCache(ttl_seconds=self.config.cache_ttl_seconds)

    def seed_cache(self, msg: IncomingMessage) -> None:
        """Cache a live incoming message so later replies referencing it avoid extra API calls."""
        if msg.message_id:
            self._cache.set(msg.message_id, msg)

    async def _get_parent(self, message_id: str) -> IncomingMessage | None:
        hit, cached = self._cache.get(message_id)
        if hit:
            return cached
        if self._fetch_message is None:
            return None
        try:
            fetched = await self._fetch_message(message_id)
        except Exception:
            fetched = None
        self._cache.set(message_id, fetched)
        return fetched

    async def _trace_chain(self, trigger_msg: IncomingMessage) -> list[IncomingMessage]:
        """Walk parent_id links upward with depth limit and cycle guard, returning oldest -> newest."""
        chain_rev: list[IncomingMessage] = [trigger_msg]
        visited: set[str] = {trigger_msg.message_id} if trigger_msg.message_id else set()
        curr_parent = trigger_msg.parent_id

        depth = 0
        while curr_parent and depth < self.config.max_reply_depth:
            if curr_parent in visited:
                break
            visited.add(curr_parent)
            parent_msg = await self._get_parent(curr_parent)
            if parent_msg is None:
                break
            chain_rev.append(parent_msg)
            curr_parent = parent_msg.parent_id
            depth += 1

        chain_rev.reverse()
        return chain_rev

    def _assign_speaker_labels(self, messages: list[IncomingMessage]) -> dict[str, str]:
        """Assign speaker labels: single human -> 对方, multi-human -> 群友A/B..., self -> 你（name）, other bots -> 别的机器人."""
        human_order: list[str] = []
        for msg in messages:
            if msg.is_self:
                continue
            if msg.sender_type in ("bot", "app"):
                continue
            if msg.sender_id and msg.sender_id not in human_order:
                human_order.append(msg.sender_id)

        labels: dict[str, str] = {}
        if len(human_order) == 1:
            labels[human_order[0]] = "对方"
        else:
            for idx, sid in enumerate(human_order):
                suffix = chr(ord("A") + idx) if idx < 26 else f"{idx + 1}"
                labels[sid] = f"群友{suffix}"
        return labels

    def _label_for(self, msg: IncomingMessage, human_labels: dict[str, str]) -> str:
        if msg.is_self:
            return f"你（{self.bot_name}）"
        if msg.sender_type in ("bot", "app"):
            return "别的机器人"
        return human_labels.get(msg.sender_id, "对方")

    async def build(self, trigger_msg: IncomingMessage) -> FormattedContext:
        """Build formatted chronological dialogue context + downloaded multimodal image attachments."""
        self.seed_cache(trigger_msg)
        chain = await self._trace_chain(trigger_msg)
        human_labels = self._assign_speaker_labels(chain)

        images: list[ImageAttachment] = []
        downloaded_count = 0
        lines: list[str] = []
        cleaned_texts: list[str] = []

        for idx, msg in enumerate(chain):
            is_last = idx == len(chain) - 1
            body = strip_mentions_from_text(msg.text, msg.mentions)
            img_keys = extract_image_keys(msg)
            placeholders: list[str] = []

            for key in img_keys:
                if downloaded_count >= self.config.max_images or self._download_image is None:
                    placeholders.append("【图片（无法查看）】")
                    images.append(ImageAttachment(image_key=key, data=None, failed=True))
                    continue
                try:
                    result = await self._download_image(msg.message_id, key)
                except Exception:
                    result = None
                if result is None or not result[0]:
                    placeholders.append("【图片（无法查看）】")
                    images.append(ImageAttachment(image_key=key, data=None, failed=True))
                else:
                    data, mime = result
                    downloaded_count += 1
                    placeholders.append(f"【图片{downloaded_count}】")
                    images.append(ImageAttachment(image_key=key, data=data, mime_type=mime, failed=False))

            parts = [p for p in (body, " ".join(placeholders)) if p]
            combined = " ".join(parts).strip()
            cleaned_texts.append(combined)

            speaker = self._label_for(msg, human_labels)
            if is_last and not combined and len(chain) >= 2:
                # Empty @-only quote: highlight that the quoted parent message is what needs a reply.
                lines.append(f"{speaker}：（仅 @ 了你，引用了上一条消息）")
            else:
                display = combined if combined else "（空消息）"
                lines.append(f"{speaker}：{display}")

        trigger_clean = cleaned_texts[-1] if cleaned_texts else ""
        is_empty_mention_quote = (not trigger_clean) and len(chain) >= 2
        if is_empty_mention_quote:
            effective_target = cleaned_texts[-2]
            lines.append("【当前需要接的话】：上面被引用的那条消息（对方仅 @ 了你未打字）。")
        else:
            effective_target = trigger_clean

        return FormattedContext(
            text="\n".join(lines),
            trigger_clean_text=trigger_clean,
            effective_target_text=effective_target,
            chain_messages=chain,
            images=[img for img in images if not img.failed and img.data is not None],
            is_empty_mention_quote=is_empty_mention_quote,
        )
