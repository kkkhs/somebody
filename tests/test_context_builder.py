"""Tests for ContextBuilder: parent_id chain, cache, speaker/other-bot labels, empty @ quote, multimodal images."""

from __future__ import annotations

import pytest

from somebody.context.builder import ContextBuilder
from somebody.models import ContextConfig, IncomingMessage


@pytest.mark.asyncio
async def test_reply_chain_speaker_labels_other_bot_and_cache() -> None:
    fetch_calls: list[str] = []
    history = {
        "m1": IncomingMessage(
            message_id="m1",
            chat_id="c1",
            chat_type="group",
            sender_id="u-alice",
            sender_type="user",
            text="谁把测试环境库清了？",
        ),
        "m2": IncomingMessage(
            message_id="m2",
            chat_id="c1",
            chat_type="group",
            sender_id="other-bot-99",
            sender_type="bot",
            is_self=False,
            text="告警通知：DB 连接数归零",
            parent_id="m1",
        ),
        "m3": IncomingMessage(
            message_id="m3",
            chat_id="c1",
            chat_type="group",
            sender_id="self-bot",
            sender_type="bot",
            is_self=True,
            text="不是我干的",
            parent_id="m2",
        ),
    }

    async def _fetch(mid: str) -> IncomingMessage | None:
        fetch_calls.append(mid)
        return history.get(mid)

    builder = ContextBuilder(bot_name="阿码", config=ContextConfig(max_reply_depth=10), fetch_message=_fetch)
    trigger = IncomingMessage(
        message_id="m4",
        chat_id="c1",
        chat_type="group",
        sender_id="u-bob",
        sender_type="user",
        text="@_user_1 那到底是谁干的？",
        mentions=[{"key": "@_user_1", "name": "阿码"}],
        is_mention_bot=True,
        parent_id="m3",
    )

    ctx = await builder.build(trigger)
    lines = ctx.text.splitlines()
    # Chronological order: m1 -> m2 -> m3 -> m4
    assert lines[0] == "群友A：谁把测试环境库清了？"
    assert lines[1] == "别的机器人：告警通知：DB 连接数归零"
    assert lines[2] == "你（阿码）：不是我干的"
    assert lines[3] == "群友B：那到底是谁干的？"
    assert fetch_calls == ["m3", "m2", "m1"]

    # Second build hits in-memory TTL cache -> zero new fetch calls!
    await builder.build(trigger)
    assert fetch_calls == ["m3", "m2", "m1"]


@pytest.mark.asyncio
async def test_single_human_empty_mention_quote_and_image_placeholders() -> None:
    parent = IncomingMessage(
        message_id="p1",
        chat_id="c1",
        chat_type="group",
        sender_id="u-solo",
        sender_type="user",
        text="你看这张图离谱不",
        image_keys=["img_ok_1", "img_fail_2", "img_ok_3", "img_overflow_4"],
    )

    async def _fetch(mid: str) -> IncomingMessage | None:
        return parent if mid == "p1" else None

    async def _download(mid: str, key: str) -> tuple[bytes, str] | None:
        _ = mid
        if key == "img_fail_2":
            return None
        return (b"\x89PNG\r\n\x1a\nfake", "image/png")

    builder = ContextBuilder(
        bot_name="阿码",
        config=ContextConfig(max_images=2),
        fetch_message=_fetch,
        download_image=_download,
    )
    # Trigger message only @mentions the bot with empty body, quoting p1
    trigger = IncomingMessage(
        message_id="t1",
        chat_id="c1",
        chat_type="group",
        sender_id="u-solo",
        sender_type="user",
        text="@_user_1",
        mentions=[{"key": "@_user_1", "name": "阿码"}],
        is_mention_bot=True,
        parent_id="p1",
    )

    ctx = await builder.build(trigger)
    assert ctx.is_empty_mention_quote is True
    # Single human speaker labeled 对方
    assert "对方：你看这张图离谱不 【图片1】 【图片（无法查看）】 【图片2】 【图片（无法查看）】" in ctx.text
    assert "仅 @ 了你" in ctx.text
    assert "【当前需要接的话】" in ctx.text
    assert len(ctx.images) == 2
    assert "你看这张图离谱不" in ctx.effective_target_text
