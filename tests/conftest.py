"""Shared pytest fixtures for somebody test suite."""

from __future__ import annotations

from pathlib import Path

import pytest

from somebody.config import load_persona_config, load_stickers
from somebody.corpus.lock import VerifiedCorpus, verify_corpus_lock
from somebody.corpus.pipeline import build_corpus
from somebody.models import PersonaConfig, Sticker

REPO_ROOT = Path(__file__).resolve().parent.parent
DEMO_DATA_DIR = REPO_ROOT / "examples" / "demo-data"


@pytest.fixture()
def demo_data_dir() -> Path:
    return DEMO_DATA_DIR


@pytest.fixture()
def demo_corpus() -> VerifiedCorpus:
    return verify_corpus_lock(DEMO_DATA_DIR)


@pytest.fixture()
def demo_persona() -> PersonaConfig:
    return load_persona_config(DEMO_DATA_DIR, apply_env_overrides=False)


@pytest.fixture()
def demo_stickers() -> list[Sticker]:
    return load_stickers(DEMO_DATA_DIR)


@pytest.fixture()
def sample_data_dir(tmp_path: Path) -> Path:
    """Create a fresh temporary non-demo data directory with a built & locked corpus."""
    d = tmp_path / "bot-data"
    d.mkdir()
    (d / "persona.yaml").write_text(
        """
name: "小测"
description: "测试用分身"
style: "简短幽默"
is_demo: false
selection_rules:
  - "优先呼应对方动作"
candidate_weights: [6, 3, 1]
max_burst: 3
triggers:
  mention:
    enabled: true
    allowed_chat_ids: ["chat-allowed-1"]
    allow_dm: false
  echo:
    enabled: true
    window_size: 5
    threshold: 3
  hot_reaction:
    enabled: true
    threshold: 10
    poll_interval_seconds: 30
    zero_stop_minutes: 10
    max_watch_minutes: 60
""".strip()
        + "\n",
        encoding="utf-8",
    )
    (d / "stickers.yaml").write_text(
        """
stickers:
  - id: E1
    image_key: "img_demo_key_001"
    description: "橘猫喝冰美式"
  - id: E2
    image_key: "img_demo_key_002"
    description: "柴犬竖起大拇指"
  - id: E3
    image_key: ""
    description: "尚未上传的无key表情"
""".strip()
        + "\n",
        encoding="utf-8",
    )
    raw = tmp_path / "seed.txt"
    raw.write_text(
        "\n".join(
            [
                "先喝口冰美式冷静一下",
                "我本地明明是好的",
                "今天中午吃啥呀",
                "稳了，这把基本拿下",
                "别慌，先把日志截全再说",
                "听起来像缓存没清干净",
                "到点了先撤，明天再说",
                "这个需求明天再聊吧",
                "先喝口冰美式冷静一下",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    build_corpus(data_dir=d, input_path=raw, fmt="txt")
    return d
