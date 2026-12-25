"""Trigger 1: @Mention or DM trigger with fail-closed chat whitelist and bot/type filtering."""

from __future__ import annotations

from dataclasses import dataclass

from somebody.models import IncomingMessage, MentionTriggerConfig


@dataclass(frozen=True, slots=True)
class MentionDecision:
    should_trigger: bool
    trigger_type: str  # "mention" | "dm" | "none"
    reason: str = ""


class MentionTrigger:
    """Evaluates whether an incoming message should trigger a pick-only reply via @mention or DM."""

    def __init__(self, config: MentionTriggerConfig) -> None:
        self.config = config
        self._allowed_chats: frozenset[str] = frozenset(config.allowed_chat_ids)
        self._ignored_types: frozenset[str] = frozenset(t.lower() for t in config.ignored_msg_types)

    def evaluate(self, msg: IncomingMessage) -> MentionDecision:
        if not self.config.enabled:
            return MentionDecision(False, "none", "mention_trigger_disabled")

        # Never respond to self or ANY other bot/app
        if msg.is_self or msg.sender_type != "user":
            return MentionDecision(False, "none", "sender_is_bot_or_self")

        # Ignore unsupported message types (file, audio, card/interactive, etc.)
        if msg.msg_type.lower() in self._ignored_types:
            return MentionDecision(False, "none", f"ignored_msg_type:{msg.msg_type}")

        if msg.chat_type == "p2p":
            if not self.config.allow_dm:
                return MentionDecision(False, "none", "dm_disabled")
            return MentionDecision(True, "dm", "dm_allowed")

        # Fail-closed group chat allowlist: empty allowlist blocks ALL group chats
        if not self._allowed_chats or msg.chat_id not in self._allowed_chats:
            return MentionDecision(False, "none", "chat_not_in_allowlist")

        if not msg.is_mention_bot:
            return MentionDecision(False, "none", "not_mentioned")

        return MentionDecision(True, "mention", "group_mention_allowed")
