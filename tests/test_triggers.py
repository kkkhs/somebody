"""Tests for all three triggers: @mention/DM, 3-in-a-row echo (+ <at> block), and high-reaction watcher."""

from __future__ import annotations

import pytest

from somebody.models import (
    EchoTriggerConfig,
    HotReactionTriggerConfig,
    IncomingMessage,
    MentionTriggerConfig,
)
from somebody.triggers.echo import EchoTrigger
from somebody.triggers.hot_reaction import HotReactionWatcher
from somebody.triggers.mention import MentionTrigger


def _msg(
    mid: str,
    text: str,
    *,
    chat_id: str = "chat-1",
    chat_type: str = "group",
    sender_id: str = "user-1",
    sender_type: str = "user",
    is_self: bool = False,
    msg_type: str = "text",
    is_mention_bot: bool = False,
) -> IncomingMessage:
    return IncomingMessage(
        message_id=mid,
        chat_id=chat_id,
        chat_type=chat_type,  # type: ignore[arg-type]
        sender_id=sender_id,
        sender_type=sender_type,  # type: ignore[arg-type]
        is_self=is_self,
        msg_type=msg_type,
        text=text,
        is_mention_bot=is_mention_bot,
    )


def test_trigger1_mention_and_dm_fail_closed_whitelist() -> None:
    # Empty allowlist blocks all groups (fail-closed)
    t_empty = MentionTrigger(MentionTriggerConfig(allowed_chat_ids=[], allow_dm=False))
    assert not t_empty.evaluate(_msg("1", "hi", is_mention_bot=True)).should_trigger
    assert not t_empty.evaluate(_msg("2", "hi", chat_type="p2p")).should_trigger

    t = MentionTrigger(MentionTriggerConfig(allowed_chat_ids=["chat-1"], allow_dm=True))
    # Allowed group + @mention -> triggers
    d = t.evaluate(_msg("3", "在吗", chat_id="chat-1", is_mention_bot=True))
    assert d.should_trigger and d.trigger_type == "mention"
    # Allowed group without @mention -> does not trigger
    assert not t.evaluate(_msg("4", "闲聊", chat_id="chat-1", is_mention_bot=False)).should_trigger
    # Unlisted group -> rejected
    assert not t.evaluate(_msg("5", "在吗", chat_id="chat-999", is_mention_bot=True)).should_trigger
    # DM allowed -> triggers
    d_dm = t.evaluate(_msg("6", "私聊问个事", chat_type="p2p"))
    assert d_dm.should_trigger and d_dm.trigger_type == "dm"
    # Ignore bots, self, files, audio, interactive cards
    assert not t.evaluate(_msg("7", "hi", sender_type="bot", is_mention_bot=True)).should_trigger
    assert not t.evaluate(_msg("8", "hi", is_self=True, is_mention_bot=True)).should_trigger
    assert not t.evaluate(_msg("9", "", msg_type="file", is_mention_bot=True)).should_trigger
    assert not t.evaluate(_msg("10", "", msg_type="audio", is_mention_bot=True)).should_trigger
    assert not t.evaluate(_msg("11", "", msg_type="interactive", is_mention_bot=True)).should_trigger


def test_trigger2_three_in_a_row_echo_and_at_injection_block() -> None:
    echo = EchoTrigger(EchoTriggerConfig(window_size=5, threshold=3), allowed_chat_ids=["chat-1"])

    # Normal 3-in-5 echo wave triggers once, 4th repeat in same wave does NOT re-trigger
    assert not echo.observe(_msg("m1", "+1")).should_echo
    assert not echo.observe(_msg("m2", "插一句")).should_echo
    assert not echo.observe(_msg("m3", "+1")).should_echo
    d3 = echo.observe(_msg("m4", "+1"))
    assert d3.should_echo and d3.echo_text == "+1"
    assert not echo.observe(_msg("m5", "+1")).should_echo  # same wave dedup!

    # Rotate out the wave with 5 unrelated messages -> new wave CAN trigger again
    for i in range(5):
        assert not echo.observe(_msg(f"pad{i}", f"新话题{i}")).should_echo
    assert not echo.observe(_msg("n1", "+1")).should_echo
    assert not echo.observe(_msg("n2", "+1")).should_echo
    assert echo.observe(_msg("n3", "+1")).should_echo

    # Bots never feed the echo window
    assert not echo.observe(_msg("b1", "好耶", sender_type="bot")).should_echo
    assert not echo.observe(_msg("b2", "好耶", sender_type="bot")).should_echo
    assert not echo.observe(_msg("b3", "好耶", sender_type="bot")).should_echo

    # HARD SECURITY RULE: text containing Feishu <at ...> tag syntax MUST NEVER echo!
    for i in range(4):
        dec = echo.observe(_msg(f"at{i}", '<at user_id="all">所有人</at> 复读我试试'))
        assert not dec.should_echo
        assert dec.reason == "blocked_feishu_at_syntax"


@pytest.mark.asyncio
async def test_trigger3_hot_reaction_polling_10m_zero_stop_and_instant_event() -> None:
    now = [1000.0]
    counts: dict[str, int] = {"h1": 0, "h2": 2, "h3": 0}
    fired: list[tuple[str, int]] = []

    async def _count(mid: str) -> int:
        return counts.get(mid, 0)

    async def _on_hot(msg: IncomingMessage, c: int) -> None:
        fired.append((msg.message_id, c))

    watcher = HotReactionWatcher(
        config=HotReactionTriggerConfig(
            threshold=10,
            poll_interval_seconds=30.0,
            zero_stop_minutes=10.0,
            max_watch_minutes=60.0,
        ),
        allowed_chat_ids=["chat-1"],
        count_reactions=_count,
        on_hot_triggered=_on_hot,
        clock=lambda: now[0],
    )

    # Bots & self are NEVER watched
    assert watcher.register_message(_msg("bot-msg", "hi", sender_type="bot")) is False
    assert watcher.register_message(_msg("self-msg", "hi", is_self=True)) is False

    # Register 3 human messages
    assert watcher.register_message(_msg("h1", "冷门消息")) is True
    assert watcher.register_message(_msg("h2", "慢慢变热的消息")) is True
    assert watcher.register_message(_msg("h3", "瞬间爆火的消息")) is True

    # Instant reaction event triggers h3 immediately when count hits 10
    counts["h3"] = 10
    assert await watcher.check_message_now("h3") is True
    assert fired == [("h3", 10)]
    assert "h3" not in watcher.watched_message_ids
    # Second event for h3 does NOT trigger again
    assert await watcher.check_message_now("h3") is False

    # Advance 10 minutes: h1 still has 0 reactions -> auto-stopped! h2 has 2 -> keeps watching!
    now[0] += 600.0
    await watcher.poll_once()
    assert "h1" not in watcher.watched_message_ids
    assert "h2" in watcher.watched_message_ids

    # At 35 minutes: h2 reaches 11 reactions on polling tick -> triggers!
    now[0] += 25 * 60.0
    counts["h2"] = 11
    triggered = await watcher.poll_once()
    assert triggered == 1
    assert fired == [("h3", 10), ("h2", 11)]
    assert "h2" not in watcher.watched_message_ids

    # Max 60-minute watch cap expires stale messages
    counts["h4"] = 3
    watcher.register_message(_msg("h4", "温和消息"))
    now[0] += 61 * 60.0
    await watcher.poll_once()
    assert "h4" not in watcher.watched_message_ids
