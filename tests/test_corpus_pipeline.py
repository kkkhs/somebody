"""Tests for the 5-step corpus pipeline: multi-format import, full re-clean, dedup, and SHA256 lock."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from somebody.corpus.lock import CorpusLockError, verify_corpus_lock
from somebody.corpus.pipeline import build_corpus


def test_five_step_cleaning_and_full_reclean_across_builds(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    sources = data_dir / "sources.yaml"
    sources.write_text(
        """
author_ids: ["author-target"]
chat_ids: ["chat-1"]
exclude_message_ids: ["msg-bad-id"]
blocked_words: ["敏感测试词"]
blocked_regexes: ["^禁言.*"]
min_length: 2
max_length: 40
""".strip()
        + "\n",
        encoding="utf-8",
    )

    batch1 = tmp_path / "batch1.jsonl"
    rows1 = [
        # Valid with HTML tags, unresolved @_user_1, plain @someone, and zero-width chars -> cleaned & kept
        {"message_id": "m1", "author_id": "author-target", "chat_id": "chat-1", "text": "<p>@_user_1 @张三 先喝口\u200b冰美式冷静一下</p>"},
        # Duplicate text -> count becomes 2
        {"message_id": "m2", "author_id": "author-target", "chat_id": "chat-1", "text": "先喝口冰美式冷静一下"},
        # Different author -> strictly excluded from saving
        {"message_id": "m3", "author_id": "author-other", "chat_id": "chat-1", "text": "别人的发言绝不能混进来"},
        # Contains URL -> entire line dropped
        {"message_id": "m4", "author_id": "author-target", "chat_id": "chat-1", "text": "快看这个链接 https://example.com/a"},
        # Parse failure placeholder -> dropped
        {"message_id": "m5", "author_id": "author-target", "chat_id": "chat-1", "text": "[解析失败]"},
        # Excluded message ID -> dropped
        {"message_id": "msg-bad-id", "author_id": "author-target", "chat_id": "chat-1", "text": "这条在黑名单ID里"},
        # Blocked word -> dropped
        {"message_id": "m7", "author_id": "author-target", "chat_id": "chat-1", "text": "包含敏感测试词的一句话"},
        # Blocked regex -> dropped
        {"message_id": "m8", "author_id": "author-target", "chat_id": "chat-1", "text": "禁言这个词组"},
        # Too long (>40) -> dropped
        {"message_id": "m9", "author_id": "author-target", "chat_id": "chat-1", "text": "非常长" * 20},
        # Clean second unique sentence (will be removed on full re-clean in build 2)
        {"message_id": "m10", "author_id": "author-target", "chat_id": "chat-1", "text": "后来被新增屏蔽词干掉的旧句子"},
    ]
    batch1.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows1) + "\n", encoding="utf-8")

    res1 = build_corpus(data_dir=data_dir, input_path=batch1, fmt="jsonl")
    assert res1.manifest.version == 1
    assert res1.unique_count == 2
    assert res1.verified.get(1) is not None
    assert res1.verified.get(1).text == "先喝口冰美式冷静一下"
    assert res1.verified.get(1).count == 2
    assert "别人的发言绝不能混进来" not in res1.verified.text_set

    # Now update sources.yaml with a new blocked word and build again with a new sentence:
    # Full re-clean MUST retroactively clean historical records from batch1!
    sources.write_text(
        """
author_ids: ["author-target"]
chat_ids: ["chat-1"]
exclude_message_ids: ["msg-bad-id"]
blocked_words: ["敏感测试词", "干掉的旧句子"]
min_length: 2
max_length: 40
""".strip()
        + "\n",
        encoding="utf-8",
    )
    batch2 = tmp_path / "batch2.jsonl"
    batch2.write_text(
        json.dumps({"message_id": "m11", "author_id": "author-target", "chat_id": "chat-1", "text": "我本地明明是好的"}, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    res2 = build_corpus(data_dir=data_dir, input_path=batch2, fmt="jsonl")
    assert res2.manifest.version == 2
    assert "后来被新增屏蔽词干掉的旧句子" not in res2.verified.text_set
    assert "先喝口冰美式冷静一下" in res2.verified.text_set
    assert "我本地明明是好的" in res2.verified.text_set


def test_multiformat_importers_csv_sqlite_and_feishu_json(tmp_path: Path) -> None:
    data_dir = tmp_path / "multi"
    data_dir.mkdir()

    # 1. CSV import
    csv_path = tmp_path / "in.csv"
    csv_path.write_text(
        "message_id,author_id,chat_id,text\n"
        "c1,u1,g1,今天中午吃啥\n"
        "c2,u2,g1,不是目标作者\n",
        encoding="utf-8",
    )
    r_csv = build_corpus(data_dir=data_dir, input_path=csv_path, fmt="auto", author_ids=["u1"])
    assert r_csv.verified.text_set == {"今天中午吃啥"}

    # 2. SQLite import (read-only)
    db_path = tmp_path / "export.sqlite"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE messages (message_id TEXT, author_id TEXT, chat_id TEXT, text TEXT)")
    conn.execute("INSERT INTO messages VALUES ('s1', 'u1', 'g1', '稳了这把基本拿下')")
    conn.execute("INSERT INTO messages VALUES ('s2', 'u9', 'g1', '路人甲发言')")
    conn.commit()
    conn.close()
    r_sql = build_corpus(data_dir=data_dir, input_path=db_path, fmt="auto", author_ids=["u1"])
    assert "稳了这把基本拿下" in r_sql.verified.text_set
    assert "路人甲发言" not in r_sql.verified.text_set

    # 3. Feishu export JSON import (text + rich post + bot ignored)
    feishu_path = tmp_path / "feishu_export.json"
    feishu_payload = {
        "data": {
            "items": [
                {
                    "message_id": "f1",
                    "chat_id": "g1",
                    "msg_type": "text",
                    "sender": {"id": "u1", "sender_type": "user"},
                    "body": {"content": json.dumps({"text": "先重启试试"}, ensure_ascii=False)},
                },
                {
                    "message_id": "f2",
                    "chat_id": "g1",
                    "msg_type": "post",
                    "sender": {"id": "u1", "sender_type": "user"},
                    "body": {
                        "content": json.dumps(
                            {"zh_cn": {"title": "", "content": [[{"tag": "text", "text": "富文本也能洗干净"}]]}},
                            ensure_ascii=False,
                        )
                    },
                },
                {
                    "message_id": "f3",
                    "chat_id": "g1",
                    "msg_type": "text",
                    "sender": {"id": "u1", "sender_type": "app"},
                    "body": {"content": json.dumps({"text": "机器人消息必须跳过"}, ensure_ascii=False)},
                },
            ]
        }
    }
    feishu_path.write_text(json.dumps(feishu_payload, ensure_ascii=False), encoding="utf-8")
    r_fs = build_corpus(data_dir=data_dir, input_path=feishu_path, fmt="feishu-json", author_ids=["u1"])
    assert {"今天中午吃啥", "稳了这把基本拿下", "先重启试试", "富文本也能洗干净"} == r_fs.verified.text_set
    assert r_fs.manifest.version == 3


def test_corpus_lock_fail_closed_on_any_tampering(sample_data_dir: Path) -> None:
    # Baseline passes
    verified = verify_corpus_lock(sample_data_dir)
    assert len(verified) == 8

    # Case 1: Tamper with corpus.jsonl content
    corpus_file = sample_data_dir / "corpus.jsonl"
    orig_corpus = corpus_file.read_text(encoding="utf-8")
    corpus_file.write_text(orig_corpus.replace("先喝口冰美式冷静一下", "被篡改的句子"), encoding="utf-8")
    with pytest.raises(CorpusLockError, match="SHA256 mismatch"):
        verify_corpus_lock(sample_data_dir)
    corpus_file.write_text(orig_corpus, encoding="utf-8")

    # Case 2: Tamper with manifest.json author_ids
    manifest_file = sample_data_dir / "manifest.json"
    orig_manifest = manifest_file.read_text(encoding="utf-8")
    m_obj = json.loads(orig_manifest)
    m_obj["author_ids"] = ["tampered-author"]
    manifest_file.write_text(json.dumps(m_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with pytest.raises(CorpusLockError, match="manifest.json SHA256 mismatch"):
        verify_corpus_lock(sample_data_dir)
    manifest_file.write_text(orig_manifest, encoding="utf-8")

    # Case 3: Tamper with corpus.lock.json record_count
    lock_file = sample_data_dir / "corpus.lock.json"
    orig_lock = lock_file.read_text(encoding="utf-8")
    l_obj = json.loads(orig_lock)
    l_obj["record_count"] = 999
    lock_file.write_text(json.dumps(l_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with pytest.raises(CorpusLockError, match="Record count mismatch"):
        verify_corpus_lock(sample_data_dir)
    lock_file.write_text(orig_lock, encoding="utf-8")

    # Restored passes again
    assert len(verify_corpus_lock(sample_data_dir)) == 8


def test_jsonl_reply_field_and_explicit_text_field(tmp_path: Path) -> None:
    # 1. Auto-detect "reply" and "at" keys in JSONL exports
    data_dir = tmp_path / "reply_corpus"
    jsonl_path = tmp_path / "casual.jsonl"
    rows = [
        {"id": "rec-1", "at": "2026-01-01T10:00:00+08:00", "context": "上文", "reply": "先喝口冰美式冷静一下"},
        {"id": "rec-2", "at": "2026-01-01T10:01:00+08:00", "context": "上文", "reply": "我本地明明是好的"},
        {"id": "rec-3", "at": "2026-01-01T10:02:00+08:00", "context": "上文", "reply": "先喝口冰美式冷静一下"},
    ]
    jsonl_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")

    res = build_corpus(data_dir=data_dir, input_path=jsonl_path, fmt="jsonl")
    assert res.unique_count == 2
    assert res.verified.text_set == {"先喝口冰美式冷静一下", "我本地明明是好的"}
    assert res.verified.by_text["先喝口冰美式冷静一下"].count == 2

    # 2. Explicit text_field overrides default field priority
    custom_dir = tmp_path / "custom_field_corpus"
    custom_path = tmp_path / "custom.jsonl"
    custom_rows = [
        {"id": "k1", "text": "忽略这个字段", "utterance_body": "只导入指定字段"},
        {"id": "k2", "utterance_body": "第二句指定字段"},
    ]
    custom_path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in custom_rows) + "\n",
        encoding="utf-8",
    )
    res_custom = build_corpus(
        data_dir=custom_dir,
        input_path=custom_path,
        fmt="jsonl",
        text_field="utterance_body",
    )
    assert res_custom.verified.text_set == {"只导入指定字段", "第二句指定字段"}
