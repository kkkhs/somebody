"""Trigger 2: Group 3-in-a-row echo detector with burst dedup and hard <at> injection block."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from somebody.adapters.base import contains_feishu_at_syntax
from somebody.models import EchoTriggerConfig, IncomingMessage


@dataclass(slots=True)
class _ChatEchoState:
    window: deque[str] = field(default_factory=deque)
    active_echoed: set[str] = field(default_factory=set)


@dataclass(frozen=True, slots=True)
class EchoDecision:
    should_echo: bool
    echo_text: str = ""
    reason: str = ""


class EchoTrigger:
    """Detects 3 identical human messages in the recent 5-message window per group and echoes verbatim.

    - Bypasses LLM, corpus, and sticker whitelist.
    - Deduplicates active echo waves so a 4th/5th repeat does not trigger twice.
    - Hard security rule: NEVER echoes text containing Feishu `<at ...>` tag syntax.
    """

    def __init__(self, config: EchoTriggerConfig, allowed_chat_ids: list[str]) -> None:
        self.config = config
        self._allowed_chats: frozenset[str] = frozenset(allowed_chat_ids)
        self._chats: dict[str, _ChatEchoState] = {}

    def _state(self, chat_id: str) -> _ChatEchoState:
        st = self._chats.get(chat_id)
        if st is None:
            st = _ChatEchoState(window=deque(maxlen=self.config.window_size))
            self._chats[chat_id] = st
        return st

    def observe(self, msg: IncomingMessage) -> EchoDecision:
        if not self.config.enabled:
            return EchoDecision(False, reason="echo_disabled")

        if msg.chat_type != "group":
            return EchoDecision(False, reason="not_group")

        if not self._allowed_chats or msg.chat_id not in self._allowed_chats:
            return EchoDecision(False, reason="chat_not_in_allowlist")

        # Only human messages enter the echo window
        if msg.is_self or msg.sender_type != "user":
            return EchoDecision(False, reason="sender_is_bot_or_self")

        if msg.msg_type.lower() != "text":
            return EchoDecision(False, reason="non_text_message")

        text = (msg.text or "").strip()
        if not text:
            return EchoDecision(False, reason="empty_text")

        # Hard security special-case: strictly forbid echoing any text containing <at ...> tag syntax
        if contains_feishu_at_syntax(text):
            return EchoDecision(False, reason="blocked_feishu_at_syntax")

        st = self._state(msg.chat_id)
        st.window.append(text)

        # Expire active echo locks once the echoed phrase has completely rotated out of the window
        for tracked in list(st.active_echoed):
            if tracked not in st.window:
                st.active_echoed.remove(tracked)

        occurrences = sum(1 for item in st.window if item == text)
        if occurrences >= self.config.threshold:
            if text in st.active_echoed:
                return EchoDecision(False, reason="wave_already_echoed")
            st.active_echoed.add(text)
            return EchoDecision(True, echo_text=text, reason="three_in_window_matched")

        return EchoDecision(False, reason=f"count={occurrences}/{self.config.threshold}")
