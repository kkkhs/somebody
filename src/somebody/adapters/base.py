"""Extensible IM Adapter base abstraction with mandatory final pre-send provenance checks."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from somebody.corpus.lock import CorpusLockError, VerifiedCorpus
from somebody.models import IncomingMessage, Sticker

_FEISHU_AT_TAG_RE = re.compile(r"<\s*at\b", re.IGNORECASE)

MessageCallback = Callable[[IncomingMessage], Awaitable[None]]
ReactionCallback = Callable[[str, str, str], Awaitable[None]]  # (message_id, chat_id, emoji_type)


class ProvenanceViolationError(CorpusLockError):
    """Raised when an outbound non-echo message or sticker fails final pre-send provenance validation."""


def contains_feishu_at_syntax(text: str) -> bool:
    """Return True if text contains Feishu <at ...> tag syntax that could trigger accidental mentions."""
    return bool(_FEISHU_AT_TAG_RE.search(text or ""))


class IMAdapter(ABC):
    """Abstract base class for IM platforms (Feishu/Lark, WeCom, DingTalk, Telegram, Discord, etc.)."""

    def __init__(self) -> None:
        self._corpus: VerifiedCorpus | None = None
        self._stickers_by_id: dict[str, Sticker] = {}

    def bind_provenance(self, corpus: VerifiedCorpus, stickers: list[Sticker] | None = None) -> None:
        """Bind locked corpus and sticker whitelist for mandatory pre-send verification."""
        self._corpus = corpus
        self._stickers_by_id = {s.id.upper(): s for s in (stickers or [])}

    def assert_text_send_allowed(self, text: str, *, is_echo: bool = False) -> None:
        """Final pre-send provenance guard executed at the IM adapter boundary."""
        if is_echo:
            if contains_feishu_at_syntax(text):
                raise ProvenanceViolationError(
                    "Refused to send echo text containing Feishu <at ...> mention tag syntax"
                )
            return

        if self._corpus is None:
            raise ProvenanceViolationError("IMAdapter has no verified corpus bound; refusing non-echo send")
        try:
            self._corpus.assert_exact_text(text)
        except CorpusLockError as exc:
            raise ProvenanceViolationError(str(exc)) from exc

    def assert_sticker_send_allowed(self, sticker_id: str, *, require_image_key: bool = True) -> Sticker:
        """Final pre-send whitelist verification for stickers."""
        sid = sticker_id.upper()
        sticker = self._stickers_by_id.get(sid)
        if sticker is None:
            raise ProvenanceViolationError(f"Sticker '{sticker_id}' is not in verified stickers.yaml whitelist")
        if require_image_key and not sticker.has_live_key:
            raise ProvenanceViolationError(
                f"Sticker '{sticker.id}' has empty image_key/file_key and cannot be sent live"
            )
        return sticker

    @abstractmethod
    async def start(
        self,
        on_message: MessageCallback,
        on_reaction: ReactionCallback | None = None,
    ) -> None:
        """Connect to the IM transport and start dispatching events."""

    @abstractmethod
    async def stop(self) -> None:
        """Stop receiving new events and close transport resources."""

    @abstractmethod
    async def send_text(
        self,
        chat_id: str,
        text: str,
        *,
        reply_to_message_id: str | None = None,
        reply_in_thread: bool = False,
        is_echo: bool = False,
    ) -> str:
        """Send a text message and return outbound message_id."""

    @abstractmethod
    async def send_sticker(
        self,
        chat_id: str,
        sticker_id: str,
        *,
        reply_to_message_id: str | None = None,
        reply_in_thread: bool = False,
    ) -> str:
        """Send a whitelisted sticker/image and return outbound message_id."""

    @abstractmethod
    async def get_message(self, message_id: str) -> IncomingMessage | None:
        """Fetch a historical message by ID (for reply-chain context traversal)."""

    @abstractmethod
    async def count_reactions(self, message_id: str) -> int:
        """Return total emoji reaction count on a message (used by high-reaction watcher)."""

    @abstractmethod
    async def download_image(self, message_id: str, image_key: str) -> tuple[bytes, str] | None:
        """Download an image attachment and return (raw_bytes, mime_type), or None on failure."""


@dataclass(slots=True)
class RecordedOutbound:
    kind: str  # "text" | "sticker"
    chat_id: str
    content: str
    sticker_id: str | None = None
    reply_to_message_id: str | None = None
    reply_in_thread: bool = False
    is_echo: bool = False
    message_id: str = ""


class InMemoryAdapter(IMAdapter):
    """In-memory IM adapter for local sandbox simulation, CLI chat, and automated testing."""

    def __init__(self, *, require_sticker_image_key: bool = False) -> None:
        super().__init__()
        self.require_sticker_image_key = require_sticker_image_key
        self.sent: list[RecordedOutbound] = []
        self.messages_by_id: dict[str, IncomingMessage] = {}
        self.reaction_counts: dict[str, int] = {}
        self.images: dict[tuple[str, str], tuple[bytes, str]] = {}
        self.started = False
        self.stopped = False
        self._msg_seq = 0
        self._on_message: MessageCallback | None = None
        self._on_reaction: ReactionCallback | None = None

    async def start(
        self,
        on_message: MessageCallback,
        on_reaction: ReactionCallback | None = None,
    ) -> None:
        self._on_message = on_message
        self._on_reaction = on_reaction
        self.started = True
        self.stopped = False

    async def stop(self) -> None:
        self.stopped = True

    async def emit_message(self, msg: IncomingMessage) -> None:
        self.messages_by_id[msg.message_id] = msg
        if self._on_message is not None:
            await self._on_message(msg)

    async def emit_reaction(self, message_id: str, chat_id: str, emoji_type: str = "THUMBSUP") -> None:
        if self._on_reaction is not None:
            await self._on_reaction(message_id, chat_id, emoji_type)

    async def send_text(
        self,
        chat_id: str,
        text: str,
        *,
        reply_to_message_id: str | None = None,
        reply_in_thread: bool = False,
        is_echo: bool = False,
    ) -> str:
        self.assert_text_send_allowed(text, is_echo=is_echo)
        self._msg_seq += 1
        out_id = f"sim-msg-{self._msg_seq}"
        self.sent.append(
            RecordedOutbound(
                kind="text",
                chat_id=chat_id,
                content=text,
                reply_to_message_id=reply_to_message_id,
                reply_in_thread=reply_in_thread,
                is_echo=is_echo,
                message_id=out_id,
            )
        )
        return out_id

    async def send_sticker(
        self,
        chat_id: str,
        sticker_id: str,
        *,
        reply_to_message_id: str | None = None,
        reply_in_thread: bool = False,
    ) -> str:
        sticker = self.assert_sticker_send_allowed(
            sticker_id, require_image_key=self.require_sticker_image_key
        )
        self._msg_seq += 1
        out_id = f"sim-stk-{self._msg_seq}"
        self.sent.append(
            RecordedOutbound(
                kind="sticker",
                chat_id=chat_id,
                content=sticker.description,
                sticker_id=sticker.id,
                reply_to_message_id=reply_to_message_id,
                reply_in_thread=reply_in_thread,
                message_id=out_id,
            )
        )
        return out_id

    async def get_message(self, message_id: str) -> IncomingMessage | None:
        return self.messages_by_id.get(message_id)

    async def count_reactions(self, message_id: str) -> int:
        return int(self.reaction_counts.get(message_id, 0))

    async def download_image(self, message_id: str, image_key: str) -> tuple[bytes, str] | None:
        return self.images.get((message_id, image_key))
