"""Tests for candidate parsing, ID+text double-check, fuzzy exact adoption, text rescue, and truncation."""

from __future__ import annotations

from pathlib import Path

from somebody.config import load_stickers
from somebody.corpus.lock import verify_corpus_lock
from somebody.selector.parser import CandidateParser


def test_double_check_exact_fuzzy_rescue_truncation_and_stickers(sample_data_dir: Path) -> None:
    corpus = verify_corpus_lock(sample_data_dir)
    stickers = load_stickers(sample_data_dir)
    parser = CandidateParser(corpus=corpus, stickers=stickers, max_burst=3)

    u1 = corpus.by_text["先喝口冰美式冷静一下"]
    u2 = corpus.by_text["我本地明明是好的"]
    u3 = corpus.by_text["今天中午吃啥呀"]
    u4 = corpus.by_text["稳了，这把基本拿下"]

    raw_model_output = f"""
回复1：
{u1.id}: 先喝口冰美式冷静一下！
{u2.id}: 我本地明明是好地
E1: 橘猫喝冰美式

回复2：
999: {u3.text}
{u4.id}: 稳了，这把基本

回复3：
{u1.id}: {u1.text}
777: 这是模型自己胡编出来的一句新话
{u2.id}: {u2.text}
""".strip()

    candidates = parser.parse(raw_model_output)
    assert len(candidates) == 3

    # Rank 1: minor punctuation & 1-char typo ('好地' -> '好的') MUST adopt EXACT corpus text, plus valid sticker E1
    c1 = candidates[0]
    assert c1.rank == 1
    assert c1.truncated is False
    assert [it.text for it in c1.items if it.kind == "text"] == [u1.text, u2.text]
    assert [it.id for it in c1.items if it.kind == "sticker"] == ["E1"]

    # Rank 2: mismatched ID 999 rescued by text -> correct ID & exact corpus text; prefix-truncated u4 adopted exact!
    c2 = candidates[1]
    assert c2.rank == 2
    assert c2.items[0].id == str(u3.id)
    assert c2.items[0].text == u3.text
    assert c2.items[0].rescued_by_text is True
    assert c2.items[1].id == str(u4.id)
    assert c2.items[1].text == u4.text

    # Rank 3: fabricated line 777 MUST be dropped AND truncate candidate BEFORE line 777 (dropping trailing u2 too!)
    c3 = candidates[2]
    assert c3.rank == 3
    assert c3.truncated is True
    assert len(c3.items) == 1
    assert c3.items[0].text == u1.text
    assert len(c3.dropped_lines) == 1
    assert "胡编出来" in c3.dropped_lines[0]


def test_unknown_sticker_truncates_candidate(sample_data_dir: Path) -> None:
    corpus = verify_corpus_lock(sample_data_dir)
    stickers = load_stickers(sample_data_dir)
    parser = CandidateParser(corpus=corpus, stickers=stickers, max_burst=3)
    u1 = corpus.by_text["先喝口冰美式冷静一下"]
    u2 = corpus.by_text["我本地明明是好的"]

    raw = f"""
回复1：
{u1.id}: {u1.text}
E99: 虚构的不在白名单的表情
{u2.id}: {u2.text}
""".strip()
    cands = parser.parse(raw)
    assert len(cands) == 1
    assert cands[0].truncated is True
    assert len(cands[0].items) == 1
    assert cands[0].items[0].text == u1.text
