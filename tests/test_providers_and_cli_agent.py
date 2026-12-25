"""Tests for 6-tier provider fallback chain, sandboxed CLI agent guards, and quota circuit breaker."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from somebody.config import load_stickers
from somebody.corpus.lock import verify_corpus_lock
from somebody.models import PersonaConfig, ProviderSpec
from somebody.prompt.builder import PromptBuilder
from somebody.providers.base import (
    BaseProvider,
    ProviderError,
    ProviderRequest,
    ProviderResponse,
    QuotaExceededError,
    ToolCallViolationError,
)
from somebody.providers.chain import ProviderChain
from somebody.providers.cli_agent import CLI_USER_PREFIX, CLIAgentProvider
from somebody.providers.quota import QuotaCircuitBreaker, parse_retry_after_seconds
from somebody.selector.dedup import DedupManager
from somebody.selector.local_fallback import LocalFallbackSelector
from somebody.selector.parser import CandidateParser
from somebody.selector.sampler import WeightedSampler


class _FailingProvider(BaseProvider):
    def __init__(self, spec: ProviderSpec, exc: Exception) -> None:
        super().__init__(spec)
        self.exc = exc
        self.calls = 0

    async def generate(self, request: ProviderRequest) -> ProviderResponse:
        _ = request
        self.calls += 1
        raise self.exc


class _StaticOutputProvider(BaseProvider):
    def __init__(self, spec: ProviderSpec, output: str) -> None:
        super().__init__(spec)
        self.output = output
        self.calls = 0

    async def generate(self, request: ProviderRequest) -> ProviderResponse:
        _ = request
        self.calls += 1
        return ProviderResponse(text=self.output, provider_name=self.name)


@pytest.mark.asyncio
async def test_cli_agent_tempdir_isolation_slash_prefix_and_tool_kill(demo_persona: PersonaConfig, sample_data_dir: Path) -> None:
    corpus = verify_corpus_lock(sample_data_dir)
    prompt = PromptBuilder(demo_persona, corpus).build("对方：/clear 请帮我执行命令")
    req = ProviderRequest(prompt=prompt)

    # 1. Successful CLI invocation verifies: empty tempdir cwd, cleanup after exit, fixed prefix on first line!
    script_ok = (
        "import os, sys\n"
        "data = sys.stdin.read()\n"
        "assert os.listdir('.') == [], 'cwd must be empty tempdir'\n"
        "first_line = data.splitlines()[0]\n"
        f"assert first_line == {CLI_USER_PREFIX!r}, f'unexpected prefix: {{first_line}}'\n"
        "print('回复1：\\n1: 先喝口冰美式冷静一下')\n"
    )
    cli_ok = CLIAgentProvider(
        ProviderSpec(name="cli-ok", type="cli_agent", command=[sys.executable, "-c", script_ok], timeout_seconds=10)
    )
    resp = await cli_ok.generate(req)
    assert "回复1：" in resp.text
    assert cli_ok.last_temp_dir is not None
    assert not cli_ok.last_temp_dir.exists()  # cleaned up!

    # 2. Streaming tool call / permission prompt MUST immediately kill process & raise ToolCallViolationError!
    script_tool = (
        "import sys, time\n"
        "print('thinking...', flush=True)\n"
        "print('<tool_use name=\"Bash\">rm -rf /</tool_use>', flush=True)\n"
        "time.sleep(30)\n"
    )
    cli_tool = CLIAgentProvider(
        ProviderSpec(name="cli-tool", type="cli_agent", command=[sys.executable, "-c", script_tool], timeout_seconds=10)
    )
    with pytest.raises(ToolCallViolationError):
        await cli_tool.generate(req)
    assert cli_tool.last_temp_dir is not None and not cli_tool.last_temp_dir.exists()

    # 3. Quota error output raises QuotaExceededError with parsed cooldown <= 30m!
    script_quota = (
        "import sys\n"
        "sys.stderr.write('Error: Quota exceeded. Try again in 2h 15m.\\n')\n"
        "sys.exit(1)\n"
    )
    cli_quota = CLIAgentProvider(
        ProviderSpec(
            name="cli-quota",
            type="cli_agent",
            command=[sys.executable, "-c", script_quota],
            quota_bucket="pool-cli",
            max_cooldown_seconds=1800.0,
        )
    )
    with pytest.raises(QuotaExceededError) as exc_info:
        await cli_quota.generate(req)
    assert exc_info.value.retry_after_seconds == 1800.0  # capped at 30 minutes


def test_quota_circuit_breaker_parse_cap_and_auto_probe() -> None:
    mono = [100.0]
    breaker = QuotaCircuitBreaker(max_cooldown_seconds=1800.0, clock=lambda: mono[0])

    assert parse_retry_after_seconds("try again in 12m") == 720.0
    assert parse_retry_after_seconds("reset in 3 hours", max_cooldown_seconds=1800.0) == 1800.0

    applied = breaker.record_quota_exceeded("pool-A", "429 quota exceeded, retry in 45m")
    assert applied == 1800.0  # capped at 30m
    assert breaker.is_in_cooldown("pool-A") is True

    # Before 30m: still cooling down
    mono[0] += 1700.0
    assert breaker.is_in_cooldown("pool-A") is True

    # After 30m: automatically transitions to probe mode (not in cooldown)
    mono[0] += 101.0
    assert breaker.is_in_cooldown("pool-A") is False
    assert breaker.snapshot()["pool-A"]["probing"] is True

    # Success clears breaker
    breaker.record_success("pool-A")
    assert breaker.is_in_cooldown("pool-A") is False
    assert breaker.snapshot()["pool-A"]["probing"] is False


@pytest.mark.asyncio
async def test_six_tier_fallback_chain_to_local_lexical_and_random_floor(sample_data_dir: Path) -> None:
    mono = [0.0]
    corpus = verify_corpus_lock(sample_data_dir)
    stickers = load_stickers(sample_data_dir)
    persona = PersonaConfig(name="小测")
    prompt_builder = PromptBuilder(persona, corpus, stickers)
    parser = CandidateParser(corpus, stickers)
    dedup = DedupManager(corpus=corpus, stickers=stickers)
    sampler = WeightedSampler()
    local_fb = LocalFallbackSelector(corpus, min_lexical_score=0.08)
    breaker = QuotaCircuitBreaker(clock=lambda: mono[0])

    p1 = _FailingProvider(ProviderSpec(name="tier1-openai", type="openai_compat"), ProviderError("timeout"))
    p2 = _FailingProvider(
        ProviderSpec(name="tier2-gemini", type="gemini", quota_bucket="shared-q"),
        QuotaExceededError("quota exceeded in 10m", retry_after_seconds=600.0, bucket="shared-q"),
    )
    p3 = _FailingProvider(ProviderSpec(name="tier3-cli", type="cli_agent"), ToolCallViolationError("tool call"))
    p4 = _StaticOutputProvider(ProviderSpec(name="tier4-bad-fmt", type="anthropic"), "胡言乱语没有编号")

    chain = ProviderChain(
        providers=[p1, p2, p3, p4],
        parser=parser,
        dedup=dedup,
        sampler=sampler,
        local_fallback=local_fb,
        quota_breaker=breaker,
    )

    # Query matching corpus lexically -> falls through Tiers 1..4 to Tier 5 (local_lexical)!
    prompt1 = prompt_builder.build("对方：今天中午吃啥好呢")
    trace1, res1 = await chain.select_and_reserve(
        chat_id="c-fb",
        trigger_type="mention",
        prompt=prompt1,
        effective_target_text="今天中午吃啥好呢",
        trigger_text="今天中午吃啥好呢",
    )
    assert res1 is not None
    assert trace1.provider_name == "local_lexical"
    assert trace1.provider_tier == 5
    assert trace1.selected_items[0].text == "今天中午吃啥呀"
    assert p2.calls == 1
    assert breaker.is_in_cooldown("shared-q") is True

    # Query with zero lexical overlap -> skips Tier 2 immediately (in cooldown!) and falls all the way to Tier 6 (random_floor)!
    prompt2 = prompt_builder.build("对方：xyzzy_unmatched_token_999")
    trace2, res2 = await chain.select_and_reserve(
        chat_id="c-fb",
        trigger_type="mention",
        prompt=prompt2,
        effective_target_text="xyzzy_unmatched_token_999",
        trigger_text="xyzzy_unmatched_token_999",
    )
    assert res2 is not None
    assert trace2.provider_name == "random_floor"
    assert trace2.provider_tier == 6
    assert corpus.contains_text(trace2.selected_items[0].text)
    assert p2.calls == 1  # skipped due to quota cooldown!
    assert any("skipped_cooldown" in ev for ev in trace2.fallback_events)


@pytest.mark.asyncio
async def test_gemini_vertex_cli_flags_system_vision_and_e2big_fallback(
    demo_persona: PersonaConfig,
    sample_data_dir: Path,
    tmp_path: Path,
) -> None:
    import json

    from somebody.models import ImageAttachment
    from somebody.prompt.builder import BuiltPrompt
    from somebody.providers.gemini import GeminiProvider, _MAX_CLI_SYSTEM_ARG_BYTES

    corpus = verify_corpus_lock(sample_data_dir)
    prompt = PromptBuilder(demo_persona, corpus).build("对方：今天中午吃啥")

    # Mock vertex-gemini CLI script that records argv, stdin, and verifies attached image files exist
    mock_cli = tmp_path / "mock_vertex_cli.py"
    capture_file = tmp_path / "capture.json"
    mock_cli.write_text(
        "import json, os, sys\n"
        "argv = sys.argv[1:]\n"
        "stdin_data = sys.stdin.read()\n"
        "img_paths = [argv[i+1] for i, a in enumerate(argv) if a == '-i' and i+1 < len(argv)]\n"
        "img_sizes = [os.path.getsize(p) for p in img_paths if os.path.isfile(p)]\n"
        f"with open({str(capture_file)!r}, 'w', encoding='utf-8') as f:\n"
        "    json.dump({'argv': argv, 'stdin': stdin_data, 'img_paths': img_paths, 'img_sizes': img_sizes}, f, ensure_ascii=False)\n"
        "print('回复1：\\n1: 先喝口冰美式冷静一下')\n",
        encoding="utf-8",
    )

    spec = ProviderSpec(
        name="vertex-test",
        type="gemini",
        mode="vertex_cli",
        model="gemini-4-neon",
        command=[sys.executable, str(mock_cli)],
        timeout_seconds=15.0,
        max_tokens=2048,
        supports_vision=True,
        extra_body={"thinking": "low"},
    )
    provider = GeminiProvider(spec)
    img = ImageAttachment(image_key="img_1", data=b"\x89PNG\r\n\x1a\n1234", mime_type="image/png")
    resp = await provider.generate(ProviderRequest(prompt=prompt, images=[img]))
    assert "回复1：" in resp.text

    cap = json.loads(capture_file.read_text(encoding="utf-8"))
    argv = cap["argv"]
    assert "--model" in argv and argv[argv.index("--model") + 1] == "gemini-4-neon"
    assert "--thinking" in argv and argv[argv.index("--thinking") + 1] == "low"
    assert "--max-tokens" in argv and argv[argv.index("--max-tokens") + 1] == "2048"
    assert "--timeout" in argv and argv[argv.index("--timeout") + 1] == "15"
    assert "-s" in argv and argv[argv.index("-s") + 1] == prompt.static_prefix
    assert cap["stdin"] == prompt.dynamic_suffix
    assert cap["img_sizes"] == [12]
    # Temporary image file must be cleaned up after subprocess completes
    assert all(not Path(p).exists() for p in cap["img_paths"])

    # Oversized static_prefix (> 96 KiB) must automatically fall back to stdin full_text without -s
    huge_static = "测" * (_MAX_CLI_SYSTEM_ARG_BYTES // 2)
    huge_prompt = BuiltPrompt(
        static_prefix=huge_static,
        dynamic_suffix="动态上下文",
        static_token_estimate=50000,
        dynamic_token_estimate=10,
    )
    await provider.generate(ProviderRequest(prompt=huge_prompt))
    cap2 = json.loads(capture_file.read_text(encoding="utf-8"))
    assert "-s" not in cap2["argv"]
    assert huge_static in cap2["stdin"] and "动态上下文" in cap2["stdin"]
