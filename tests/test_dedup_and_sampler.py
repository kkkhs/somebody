"""Tests for 4-category per-chat deduplication, concurrency locks, prefix rescue, and 6:3:1 weighting."""

from __future__ import annotations

import asyncio
import random
from pathlib import Path

import pytest

from somebody.config import load_stickers
from somebody.corpus.lock import verify_corpus_lock
from somebody.models import DedupConfig, ReplyCandidate, ReplyItem
from somebody.selector.dedup import DedupManager
from somebody.selector.sampler import WeightedSampler


def test_four_category_dedup_and_prefix_rescue(sample_data_dir: Path) -> None:
    now = [1_000_000.0]
    corpus = verify_corpus_lock(sample_data_dir)
    stickers = load_stickers(sample_data_dir)
    dedup = DedupManager(
        config=DedupConfig(
            text_recent_messages=30,
            text_recent_days=7.0,
            sticker_recent_messages=15,
            sticker_recent_days=2.0,
        ),
        corpus=corpus,
        stickers=stickers,
        clock=lambda: now[0],
    )

    u1 = corpus.by_text["先喝口冰美式冷静一下"]
    u2 = corpus.by_text["我本地明明是好的"]
    u3 = corpus.by_text["今天中午吃啥呀"]
    u4 = corpus.by_text["稳了，这把基本拿下"]

    # Category 1: trigger sentence exact match is avoided in this chat
    avoid1 = dedup.compute_avoid("chat-A", trigger_text=u1.text)
    assert u1.text in avoid1.avoid_texts

    # Record a burst of [u2, E1] in chat-A
    dedup.record_sent_direct(
        "chat-A",
        [
            ReplyItem(kind="text", id=str(u2.id), text=u2.text),
            ReplyItem(kind="sticker", id="E1", text=stickers[0].description, sticker=stickers[0]),
        ],
        timestamp=now[0],
    )

    # Chat-B MUST remain isolated from Chat-A!
    avoid_b = dedup.compute_avoid("chat-B")
    assert u2.text not in avoid_b.avoid_texts
    assert "E1" not in avoid_b.avoid_stickers

    # Category 2 & 3: Chat-A avoids u2 and E1
    avoid_a = dedup.compute_avoid("chat-A")
    assert u2.text in avoid_a.avoid_texts
    assert "E1" in avoid_a.avoid_stickers

    # Advance 3 days (>2d sticker window, <7d text window) and push 16 fresh messages so E1 exits 15-msg window
    now[0] += 3 * 86400.0
    for i in range(16):
        dedup.record_sent_direct(
            "chat-A",
            [ReplyItem(kind="text", id=f"pad-{i}", text=f"临时填充消息{i}")],
            timestamp=now[0],
        )
    avoid_after_3d = dedup.compute_avoid("chat-A")
    assert "E1" not in avoid_after_3d.avoid_stickers  # >15 msgs AND >2 days
    assert u2.text in avoid_after_3d.avoid_texts  # still within 30 msgs AND 7 days

    # Prefix rescue: when ALL candidates collide, rescue the unpolluted leading prefix of rank 1!
    c1 = ReplyCandidate(
        rank=1,
        items=[
            ReplyItem(kind="text", id=str(u3.id), text=u3.text),
            ReplyItem(kind="text", id=str(u2.id), text=u2.text),  # polluted!
        ],
    )
    c2 = ReplyCandidate(
        rank=2,
        items=[ReplyItem(kind="text", id=str(u2.id), text=u2.text)],  # polluted at item 0
    )
    surviving, reasons, used_prefix = dedup.filter_candidates("chat-A", [c1, c2])
    assert used_prefix is True
    assert len(surviving) == 1
    assert [it.text for it in surviving[0].items] == [u3.text]
    assert any("rescued clean prefix" in r for r in reasons)
    _ = u4


@pytest.mark.asyncio
async def test_concurrent_reservation_prevents_duplicate_pick_in_same_chat(sample_data_dir: Path) -> None:
    corpus = verify_corpus_lock(sample_data_dir)
    dedup = DedupManager(corpus=corpus)

    u1 = corpus.by_text["先喝口冰美式冷静一下"]
    u2 = corpus.by_text["我本地明明是好的"]

    cands = [
        ReplyCandidate(rank=1, items=[ReplyItem(kind="text", id=str(u1.id), text=u1.text)]),
        ReplyCandidate(rank=2, items=[ReplyItem(kind="text", id=str(u2.id), text=u2.text)]),
    ]

    # Always pick first surviving candidate
    first_picker = lambda cs: cs[0]

    res_a, res_b = await asyncio.gather(
        dedup.reserve_selection("chat-X", cands, first_picker),
        dedup.reserve_selection("chat-X", cands, first_picker),
    )
    chosen_a, reservation_a, _, _ = res_a
    chosen_b, reservation_b, _, _ = res_b

    assert chosen_a is not None and chosen_b is not None
    assert reservation_a is not None and reservation_b is not None
    # Concurrent callers MUST NOT receive the same utterance!
    assert {chosen_a.items[0].text, chosen_b.items[0].text} == {u1.text, u2.text}


def test_weighted_sampler_6_3_1_distribution() -> None:
    rng = random.Random(20261225)
    sampler = WeightedSampler(weights=[6.0, 3.0, 1.0], rng=rng)
    cands = [
        ReplyCandidate(rank=1, items=[ReplyItem(kind="text", id="1", text="A")]),
        ReplyCandidate(rank=2, items=[ReplyItem(kind="text", id="2", text="B")]),
        ReplyCandidate(rank=3, items=[ReplyItem(kind="text", id="3", text="C")]),
    ]
    counts = {1: 0, 2: 0, 3: 0}
    trials = 10_000
    for _ in range(trials):
        picked = sampler.sample(cands)
        counts[picked.rank] += 1

    assert abs(counts[1] / trials - 0.60) < 0.02
    assert abs(counts[2] / trials - 0.30) < 0.02
    assert abs(counts[3] / trials - 0.10) < 0.02
