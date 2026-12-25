"""End-to-end CLI tests covering init, corpus build/verify, sticker label, check, simulate, chat, and stats."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from somebody.cli import main as cli_main


def test_cli_full_lifecycle(tmp_path: Path, demo_data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # 1. init
    bot_dir = tmp_path / "my-bot"
    assert cli_main(["init", str(bot_dir)]) == 0
    for fname in ("persona.yaml", "stickers.yaml", "sources.yaml", "providers.example.yaml", ".env.example"):
        assert (bot_dir / fname).is_file()

    # 2. corpus build & verify
    raw = tmp_path / "lines.txt"
    raw.write_text("先喝口冰美式冷静一下\n我本地明明是好的\n今天中午吃啥\n稳了，基本拿下\n", encoding="utf-8")
    assert cli_main(["corpus", "build", "--data-dir", str(bot_dir), "--input", str(raw)]) == 0
    assert cli_main(["corpus", "verify", "--data-dir", str(bot_dir)]) == 0

    # 3. sticker label --stub-only
    img_dir = tmp_path / "imgs"
    img_dir.mkdir()
    (img_dir / "cat_coffee.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (img_dir / "dog_ok.webp").write_bytes(b"RIFFxxxxWEBP")
    assert (
        cli_main(
            [
                "sticker",
                "label",
                "--data-dir",
                str(bot_dir),
                "--images-dir",
                str(img_dir),
                "--stub-only",
            ]
        )
        == 0
    )
    stickers_text = (bot_dir / "stickers.yaml").read_text(encoding="utf-8")
    assert "E2" in stickers_text and "cat_coffee" in stickers_text

    # 4. check on demo-data and newly initialized bot (including --providers-file alias)
    assert cli_main(["check", "--data-dir", str(demo_data_dir)]) == 0
    assert cli_main(["check", "--data-dir", str(bot_dir), "--providers-file", str(bot_dir / "providers.example.yaml")]) == 0

    # 5. simulate & chat
    assert cli_main(["simulate", "--data-dir", str(demo_data_dir), "--mock-llm"]) == 0
    out_sim = capsys.readouterr().out
    assert "[Prompt Tokens]" in out_sim
    assert "[Double-Checked Candidates]" in out_sim
    assert "[Selected Burst]" in out_sim

    assert cli_main(["chat", "今天中午吃啥", "--data-dir", str(demo_data_dir), "--mock-llm"]) == 0
    out_chat = capsys.readouterr().out
    assert "[Selected Burst]" in out_chat

    # 6. stats on synthetic audit log
    audit = tmp_path / "audit.jsonl"
    audit.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "timestamp": 1700000001.0,
                        "event": "reply_sent",
                        "chat_id": "c1",
                        "trigger_type": "mention",
                        "provider_name": "primary-openai",
                        "provider_tier": 1,
                        "latency_ms": 420.0,
                        "parsed_candidates": 3,
                        "surviving_candidates": 2,
                        "filtered_candidates": 1,
                        "selected_rank": 1,
                        "sent_items": [{"kind": "text", "id": "1", "text": "先喝口冰美式冷静一下"}],
                    },
                    ensure_ascii=False,
                ),
                json.dumps(
                    {
                        "timestamp": 1700000005.0,
                        "event": "reply_sent",
                        "chat_id": "c1",
                        "trigger_type": "hot_reaction",
                        "provider_name": "local_lexical",
                        "provider_tier": 5,
                        "latency_ms": 15.0,
                        "parsed_candidates": 1,
                        "surviving_candidates": 1,
                        "filtered_candidates": 0,
                        "selected_rank": 1,
                        "sent_items": [{"kind": "text", "id": "2", "text": "我本地明明是好的"}],
                    },
                    ensure_ascii=False,
                ),
                json.dumps(
                    {
                        "timestamp": 1700000009.0,
                        "event": "echo_sent",
                        "chat_id": "c1",
                        "trigger_type": "echo",
                        "echo_text": "+1",
                    },
                    ensure_ascii=False,
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    assert cli_main(["stats", "--audit-log", str(audit), "--json"]) == 0
    stats_json = json.loads(capsys.readouterr().out)
    assert stats_json["reply_events"] == 2
    assert stats_json["echo_events"] == 1
    assert stats_json["trigger_distribution"] == {"mention": 1, "hot_reaction": 1, "echo": 1}
    assert stats_json["fallback_rate"] == 0.5
    assert stats_json["candidate_filter_rate"] == 0.25
