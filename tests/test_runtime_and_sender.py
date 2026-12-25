"""Tests for pre-send provenance enforcement, human-paced burst sender, graceful drain, audit replay, flock, and Feishu thread dispatch."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from somebody.adapters.base import InMemoryAdapter, ProvenanceViolationError
from somebody.adapters.feishu import FeishuAdapter
from somebody.config import load_stickers
from somebody.corpus.lock import verify_corpus_lock
from somebody.models import IncomingMessage, ReplyItem, TypingDelayConfig
from somebody.runtime.audit import AuditLogger, compute_audit_stats
from somebody.runtime.engine import SomebodyEngine
from somebody.runtime.lockfile import LockAlreadyHeldError, SingleInstanceLock
from somebody.runtime.sender import HumanPacedSender
from somebody.selector.dedup import DedupManager


@pytest.mark.asyncio
async def test_adapter_final_pre_send_provenance_lock(sample_data_dir: Path) -> None:
    corpus = verify_corpus_lock(sample_data_dir)
    stickers = load_stickers(sample_data_dir)
    adapter = InMemoryAdapter(require_sticker_image_key=True)
    adapter.bind_provenance(corpus, stickers)

    # Valid corpus utterance succeeds
    await adapter.send_text("c1", "先喝口冰美式冷静一下", is_echo=False)
    # Fabricated utterance MUST fail closed!
    with pytest.raises(ProvenanceViolationError):
        await adapter.send_text("c1", "这是一句不在语料库里的编造句子", is_echo=False)

    # Echo allows arbitrary safe text, but MUST block Feishu <at ...> tags!
    await adapter.send_text("c1", "任意群友三连词", is_echo=True)
    with pytest.raises(ProvenanceViolationError):
        await adapter.send_text("c1", '<at user_id="all">所有人</at>', is_echo=True)

    # Sticker with valid image_key succeeds; unknown sticker or empty image_key fails!
    await adapter.send_sticker("c1", "E1")
    with pytest.raises(ProvenanceViolationError):
        await adapter.send_sticker("c1", "E99")
    with pytest.raises(ProvenanceViolationError):
        await adapter.send_sticker("c1", "E3")  # empty image_key


@pytest.mark.asyncio
async def test_human_paced_sender_topic_preservation_and_serial_chat_lock(sample_data_dir: Path) -> None:
    corpus = verify_corpus_lock(sample_data_dir)
    stickers = load_stickers(sample_data_dir)
    adapter = InMemoryAdapter(require_sticker_image_key=True)
    adapter.bind_provenance(corpus, stickers)
    dedup = DedupManager(corpus=corpus, stickers=stickers)
    recorded_sleeps: list[float] = []

    async def _fake_sleep(secs: float) -> None:
        recorded_sleeps.append(secs)
        await asyncio.sleep(0.01)

    sender = HumanPacedSender(
        adapter=adapter,
        dedup=dedup,
        typing_config=TypingDelayConfig(min_seconds=0.5, max_seconds=2.0, per_char_seconds=0.1),
        sleep_fn=_fake_sleep,
    )

    u1 = corpus.by_text["先喝口冰美式冷静一下"]
    u2 = corpus.by_text["我本地明明是好的"]
    u3 = corpus.by_text["今天中午吃啥呀"]
    u4 = corpus.by_text["稳了，这把基本拿下"]

    topic_trigger = IncomingMessage(
        message_id="topic-root-1",
        chat_id="c1",
        chat_type="group",
        sender_id="u1",
        sender_type="user",
        text="话题内提问",
        thread_id="omt_topic_1",
    )
    burst_a = [
        ReplyItem(kind="text", id=str(u1.id), text=u1.text),
        ReplyItem(kind="text", id=str(u2.id), text=u2.text),
        ReplyItem(kind="sticker", id="E1", text=stickers[0].description, sticker=stickers[0]),
    ]
    burst_b = [
        ReplyItem(kind="text", id=str(u3.id), text=u3.text),
        ReplyItem(kind="text", id=str(u4.id), text=u4.text),
    ]

    # Launch two bursts concurrently in the SAME chat: per-chat serial lock MUST prevent interleaving!
    await asyncio.gather(
        sender.send_burst(topic_trigger, burst_a),
        sender.send_burst(topic_trigger, burst_b),
    )

    assert len(adapter.sent) == 5
    # All messages stay inside the topic thread
    assert all(m.reply_in_thread is True and m.reply_to_message_id == "topic-root-1" for m in adapter.sent)
    # Non-interleaved: either [u1, u2, E1, u3, u4] or [u3, u4, u1, u2, E1]
    contents = [m.content if m.kind == "text" else m.sticker_id for m in adapter.sent]
    assert contents in (
        [u1.text, u2.text, "E1", u3.text, u4.text],
        [u3.text, u4.text, u1.text, u2.text, "E1"],
    )
    assert len(recorded_sleeps) == 3  # 2 follow-ups in burst_a + 1 follow-up in burst_b


@pytest.mark.asyncio
async def test_graceful_shutdown_drains_in_flight_and_audit_replay_recovers_dedup(
    sample_data_dir: Path,
    tmp_path: Path,
) -> None:
    audit_path = tmp_path / "audit.jsonl"
    gate = asyncio.Event()
    started = asyncio.Event()

    class _GatedAdapter(InMemoryAdapter):
        async def send_text(self, chat_id: str, text: str, **kwargs) -> str:
            started.set()
            await gate.wait()
            return await super().send_text(chat_id, text, **kwargs)

    async def _fast_sleep(_: float) -> None:
        return None

    adapter = _GatedAdapter(require_sticker_image_key=False)
    engine = SomebodyEngine.from_data_dir(
        sample_data_dir,
        adapter=adapter,
        audit_path=audit_path,
        mock_llm=True,
        sleep_fn=_fast_sleep,
    )
    await engine.start(is_live_im=False)

    # Dispatch a mention trigger whose send_text pauses at gate
    msg = IncomingMessage(
        message_id="in-1",
        chat_id="chat-allowed-1",
        chat_type="group",
        sender_id="u1",
        sender_type="user",
        text="先喝口冰美式冷静一下",
        is_mention_bot=True,
    )
    await engine.handle_incoming_message(msg)
    await asyncio.wait_for(started.wait(), timeout=2.0)

    # Initiate graceful shutdown while reply is in-flight
    shutdown_task = asyncio.create_task(engine.shutdown(timeout_seconds=5.0))
    await asyncio.sleep(0.02)
    assert not shutdown_task.done()  # still draining!

    # New trigger arriving during shutdown MUST be ignored
    await engine.handle_incoming_message(
        IncomingMessage(
            message_id="in-ignored",
            chat_id="chat-allowed-1",
            chat_type="group",
            sender_id="u2",
            sender_type="user",
            text="关机后消息",
            is_mention_bot=True,
        )
    )

    # Let the in-flight burst complete -> shutdown finishes cleanly
    gate.set()
    drained = await shutdown_task
    assert drained == 1
    assert audit_path.is_file()

    # Restart a fresh engine pointing to the same audit.jsonl -> dedup state MUST replay!
    restarted = SomebodyEngine.from_data_dir(
        sample_data_dir,
        adapter=InMemoryAdapter(),
        audit_path=audit_path,
        mock_llm=True,
    )
    avoid = restarted.dedup.compute_avoid("chat-allowed-1")
    sent_texts = {m.content for m in adapter.sent if m.kind == "text"}
    sent_stickers = {m.sticker_id for m in adapter.sent if m.kind == "sticker" and m.sticker_id}
    assert sent_texts and sent_texts.issubset(avoid.avoid_texts)
    assert sent_stickers.issubset(avoid.avoid_stickers)

    # Verify stats aggregation
    stats = compute_audit_stats(audit_path)
    assert stats.reply_events == 1
    assert stats.trigger_distribution.get("mention") == 1


def test_single_instance_flock_blocks_duplicate(tmp_path: Path) -> None:
    lock_file = tmp_path / "bot.lock"
    lock1 = SingleInstanceLock(lock_file)
    lock2 = SingleInstanceLock(lock_file)
    with lock1:
        with pytest.raises(LockAlreadyHeldError):
            lock2.acquire()
    # After release, acquiring succeeds
    with lock2:
        assert lock_file.read_text(encoding="utf-8").strip().isdigit()


@pytest.mark.asyncio
async def test_feishu_adapter_dual_thread_isolation_instant_dispatch() -> None:
    adapter = FeishuAdapter(
        app_id="cli_placeholder_test",
        app_secret="secret_placeholder_test",
        bot_open_id="ou_bot_placeholder",
        bot_name="阿码",
    )
    received: list[IncomingMessage] = []
    done = asyncio.Event()

    async def _on_msg(m: IncomingMessage) -> None:
        received.append(m)
        done.set()

    adapter._worker_loop = asyncio.get_running_loop()
    adapter._on_message = _on_msg

    # Simulate receiver thread invoking _handle_ws_message_event synchronously
    fake_event = SimpleNamespace(
        event=SimpleNamespace(
            message=SimpleNamespace(
                message_id="m_ws_1",
                chat_id="chat_ws_1",
                chat_type="group",
                message_type="text",
                content='{"text":"@_user_1 测试双线程"}',
                mentions=[SimpleNamespace(key="@_user_1", name="阿码", id=SimpleNamespace(open_id="ou_bot_placeholder", user_id=""))],
                parent_id=None,
                root_id=None,
                thread_id=None,
                create_time="1700000000000",
            ),
            sender=SimpleNamespace(
                sender_type="user",
                sender_id=SimpleNamespace(open_id="ou_human_placeholder"),
            ),
        )
    )
    t = threading.Thread(target=adapter._handle_ws_message_event, args=(fake_event,))
    t.start()
    t.join(timeout=2.0)
    await asyncio.wait_for(done.wait(), timeout=2.0)

    assert len(received) == 1
    assert received[0].is_mention_bot is True
    assert received[0].text == "@_user_1 测试双线程"
    _ = AuditLogger


@pytest.mark.asyncio
async def test_feishu_adapter_send_sticker_supports_image_and_sticker_file_key(sample_data_dir: Path) -> None:
    import json

    from somebody.models import Sticker

    corpus = verify_corpus_lock(sample_data_dir)
    stickers = [
        Sticker(id="E1", image_key="img_v3_demo_001", description="上传图片表情"),
        Sticker(id="E2", file_key="v3_demo_sticker_file_001", description="飞书原生表情file_key"),
        Sticker(id="E3", image_key="v2_demo_auto_sticker_002", description="非img前缀自动判定sticker"),
        Sticker(id="E4", image_key="img_forced_sticker", msg_type="sticker", description="显式指定sticker"),
        Sticker(id="E5", image_key="", file_key="", description="空key应被拒绝"),
    ]
    adapter = FeishuAdapter(
        app_id="cli_placeholder_test",
        app_secret="secret_placeholder_test",
        domain="https://open.feishu.cn/",
        bot_open_id="ou_bot_placeholder",
        bot_name="阿码",
    )
    assert adapter._domain_url == "https://open.feishu.cn"
    adapter.bind_provenance(corpus, stickers)

    sent_calls: list[tuple[str, str, dict[str, str]]] = []

    def _fake_send(
        chat_id: str,
        msg_type: str,
        content_json: str,
        reply_to_message_id: str | None,
        reply_in_thread: bool,
    ) -> str:
        _ = (reply_to_message_id, reply_in_thread)
        sent_calls.append((chat_id, msg_type, json.loads(content_json)))
        return f"out-{len(sent_calls)}"

    adapter._send_message_sync = _fake_send  # type: ignore[method-assign]

    await adapter.send_sticker("c1", "E1")
    await adapter.send_sticker("c1", "E2")
    await adapter.send_sticker("c1", "E3")
    await adapter.send_sticker("c1", "E4")
    with pytest.raises(ProvenanceViolationError):
        await adapter.send_sticker("c1", "E5")

    assert sent_calls == [
        ("c1", "image", {"image_key": "img_v3_demo_001"}),
        ("c1", "sticker", {"file_key": "v3_demo_sticker_file_001"}),
        ("c1", "sticker", {"file_key": "v2_demo_auto_sticker_002"}),
        ("c1", "sticker", {"file_key": "img_forced_sticker"}),
    ]
