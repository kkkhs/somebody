"""Tests for full compact prompt assembly, prefix-cache invariance, and token estimation."""

from __future__ import annotations

from somebody.corpus.lock import VerifiedCorpus
from somebody.models import PersonaConfig, Sticker
from somebody.prompt.builder import PromptBuilder


def test_prompt_static_prefix_contains_full_corpus_and_three_core_rules(
    demo_persona: PersonaConfig,
    demo_corpus: VerifiedCorpus,
    demo_stickers: list[Sticker],
) -> None:
    builder = PromptBuilder(persona=demo_persona, corpus=demo_corpus, stickers=demo_stickers)

    p1 = builder.build(conversation_context="对方：中午吃啥？", avoid_lines=["1: 先喝口冰美式冷静一下"])
    p2 = builder.build(conversation_context="群友A：发版报警了\n群友B：快回滚", avoid_lines=[])

    # Static prefix is byte-for-byte identical across turns for KV prefix caching
    assert p1.static_prefix == p2.static_prefix
    assert p1.static_token_estimate == p2.static_token_estimate > 500
    assert p1.total_token_estimate == p1.static_token_estimate + p1.dynamic_token_estimate

    # Three Core Rules embedded in static prefix
    assert "回应动作" in p1.static_prefix
    assert "禁止复述" in p1.static_prefix
    assert "连读自检淘汰万能句" in p1.static_prefix

    # Full corpus stuffed directly (no lexical pre-filtering)
    for u in demo_corpus.utterances:
        assert f"{u.id}: {u.text}" in p1.static_prefix

    # Full sticker whitelist included
    for s in demo_stickers:
        assert f"{s.id}: {s.description}" in p1.static_prefix

    # Dynamic suffix holds per-turn avoid list and dialogue context
    assert "1: 先喝口冰美式冷静一下" in p1.dynamic_suffix
    assert "对方：中午吃啥？" in p1.dynamic_suffix
    assert "群友A：发版报警了" in p2.dynamic_suffix


def test_prompt_caps_avoid_lines_at_400(
    demo_persona: PersonaConfig,
    demo_corpus: VerifiedCorpus,
) -> None:
    builder = PromptBuilder(persona=demo_persona, corpus=demo_corpus)
    huge_avoid = [f"{i}: 示例句{i}" for i in range(1, 550)]
    built = builder.build("对方：在吗", avoid_lines=huge_avoid)
    assert "共 400 条" in built.dynamic_suffix
    assert "400: 示例句400" in built.dynamic_suffix
    assert "401: 示例句401" not in built.dynamic_suffix
