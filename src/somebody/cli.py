"""Command-line interface for somebody."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
from pathlib import Path
from typing import Sequence

from somebody import __version__
from somebody.adapters.base import InMemoryAdapter
from somebody.adapters.feishu import FeishuAdapter
from somebody.config import load_dotenv_file, load_persona_config, load_providers_config, load_stickers
from somebody.corpus.importers import SUPPORTED_FORMATS
from somebody.corpus.lock import CorpusLockError, verify_corpus_lock
from somebody.corpus.pipeline import build_corpus
from somebody.runtime.audit import compute_audit_stats
from somebody.runtime.engine import DemoLiveRefusedError, SimulationResult, SomebodyEngine
from somebody.runtime.lockfile import LockAlreadyHeldError, SingleInstanceLock
from somebody.stickers import label_stickers

_SCAFFOLD_PERSONA_YAML = """# Persona & behavior configuration for your somebody clone
name: "MyClone"
description: "A friendly group-chat clone that only speaks verbatim lines from its own verified corpus."
style: "Concise, witty, grounded in everyday chat."
is_demo: false

# Custom selection guidance injected into the static prompt prefix
selection_rules:
  - "优先挑选与当前话题动作直接呼应的短句，避免答非所问。"
  - "对方吐槽或求助时，优先给有共鸣或有节奏感的接话。"
  - "尽量避免连续使用同一类情绪词或万能敷衍句。"

# Weighted random draw across surviving candidates [rank1, rank2, rank3]
candidate_weights: [6, 3, 1]

# Max consecutive text lines per burst reply (1-3)
max_burst: 3

typing_delay:
  min_seconds: 0.6
  max_seconds: 2.8
  per_char_seconds: 0.08
  sticker_pause_min_seconds: 0.4
  sticker_pause_max_seconds: 1.2

triggers:
  mention:
    enabled: true
    # Fail-closed allowlist: add group chat IDs here or via SOMEBODY_ALLOWED_CHAT_IDS
    allowed_chat_ids: []
    allow_dm: false
    ignored_msg_types: ["file", "audio", "interactive", "media", "share_chat", "share_user", "sticker", "system"]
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

dedup:
  text_recent_messages: 30
  text_recent_days: 7
  sticker_recent_messages: 15
  sticker_recent_days: 2
  avoid_prompt_max_lines: 400

context:
  max_reply_depth: 12
  cache_ttl_seconds: 300
  max_images: 3
  image_download_timeout_seconds: 10
"""

_SCAFFOLD_STICKERS_YAML = """# Whitelisted stickers (id: E1..En). Upload images to Feishu to obtain image_key before live serving.
stickers:
  - id: E1
    image_key: ""
    description: "微笑点赞表示赞同"
"""

_SCAFFOLD_SOURCES_YAML = """# Optional offline collection and exclusion rules applied on every full corpus rebuild.
author_ids: []
chat_ids: []
exclude_message_ids: []
blocked_words: []
blocked_regexes: []
min_length: 1
max_length: 200
"""

_SCAFFOLD_PROVIDERS_YAML = """providers:
  - name: primary-openai
    type: openai_compat
    enabled: true
    base_url: "${OPENAI_BASE_URL:-https://api.openai.com/v1}"
    api_key: "${OPENAI_API_KEY}"
    model: "gpt-4.1"
    timeout_seconds: 35
    supports_vision: true
    temperature: 0.7
    max_tokens: 512

  - name: backup-gemini
    type: gemini
    enabled: false
    mode: api
    api_key: "${GEMINI_API_KEY}"
    model: "gemini-2.5-pro"
    timeout_seconds: 35
    supports_vision: true

  - name: backup-anthropic
    type: anthropic
    enabled: false
    api_key: "${ANTHROPIC_API_KEY}"
    model: "claude-sonnet-4-20250514"
    timeout_seconds: 35
    supports_vision: true
    enable_prompt_cache: true

  - name: backup-cli-agent
    type: cli_agent
    enabled: false
    command: ["claude", "-p", "--output-format", "text"]
    quota_bucket: "cli-default"
    timeout_seconds: 45
    max_cooldown_seconds: 1800
    supports_vision: false

fallback:
  enable_local_lexical: true
  local_min_score: 0.08
  enable_random_floor: true
"""

_SCAFFOLD_ENV_EXAMPLE = """FEISHU_APP_ID=cli_your_app_id_here
FEISHU_APP_SECRET=your_app_secret_here
FEISHU_DOMAIN=feishu
SOMEBODY_ALLOWED_CHAT_IDS=
SOMEBODY_ALLOW_DM=false
OPENAI_API_KEY=
OPENAI_BASE_URL=https://api.openai.com/v1
GEMINI_API_KEY=
ANTHROPIC_API_KEY=
"""

_DEFAULT_SIMULATE_SCENARIOS = [
    "线上刚发完版，突然开始疯狂报警了怎么办？",
    "今天中午吃啥呀，完全没有想法",
    "这个需求产品说很简单，就改个颜色顺便重构一下底层",
]


def _print_simulation_result(user_msg: str, res: SimulationResult) -> None:
    t = res.trace
    print("=" * 68)
    print(f"[Input] {user_msg}")
    print(
        f"[Prompt Tokens] total≈{t.prompt_token_estimate} "
        f"(static_prefix≈{t.static_prefix_token_estimate}, dynamic_suffix≈{t.dynamic_suffix_token_estimate})"
    )
    print(f"[Provider] tier={t.provider_tier} name={t.provider_name} latency={t.latency_ms:.1f}ms")
    if t.fallback_events:
        print(f"[Fallback Events] {', '.join(t.fallback_events)}")
    print(f"[Double-Checked Candidates] ({len(t.parsed_candidates)} parsed)")
    for cand in t.parsed_candidates:
        parts = [
            f"{it.id}:{'[RESCUED]' if it.rescued_by_text else ''}{it.text}"
            if it.kind == "text"
            else f"{it.id}(sticker):{it.text}"
            for it in cand.items
        ]
        trunc = " [TRUNCATED]" if cand.truncated else ""
        print(f"  - rank {cand.rank}{trunc}: " + " | ".join(parts))
        if cand.dropped_lines:
            print(f"      dropped: {cand.dropped_lines}")
    if t.filtered_reasons:
        print(f"[Dedup Filter] {'; '.join(t.filtered_reasons)}")
    if t.used_prefix_rescue:
        print("[Dedup] Used unpolluted prefix rescue!")
    print(f"[Selected Burst] ({len(t.selected_items)} items)")
    for it in t.selected_items:
        tag = "TEXT" if it.kind == "text" else "STICKER"
        print(f"  -> [{tag} {it.id}] {it.text}")


def _cmd_init(args: argparse.Namespace) -> int:
    target = Path(args.dir).resolve()
    target.mkdir(parents=True, exist_ok=True)
    files = {
        "persona.yaml": _SCAFFOLD_PERSONA_YAML,
        "stickers.yaml": _SCAFFOLD_STICKERS_YAML,
        "sources.yaml": _SCAFFOLD_SOURCES_YAML,
        "providers.example.yaml": _SCAFFOLD_PROVIDERS_YAML,
        ".env.example": _SCAFFOLD_ENV_EXAMPLE,
    }
    created: list[str] = []
    skipped: list[str] = []
    for name, content in files.items():
        path = target / name
        if path.exists() and not args.force:
            skipped.append(name)
            continue
        path.write_text(content, encoding="utf-8")
        created.append(name)

    print(f"Initialized somebody data directory: {target}")
    if created:
        print(f"  Created: {', '.join(created)}")
    if skipped:
        print(f"  Skipped (already exist, pass --force to overwrite): {', '.join(skipped)}")
    print("Next steps:")
    print(f"  1. Edit {target / 'persona.yaml'} and {target / 'sources.yaml'}")
    print(f"  2. Build corpus: somebody corpus build --data-dir {target} --input <your_messages.txt>")
    print(f"  3. Sandbox test: somebody simulate --data-dir {target} --mock-llm")
    return 0


def _load_env_for_data_dir(data_dir: Path) -> None:
    """Load data-dir .env first (without overwriting process env), then cwd .env as fallback."""
    load_dotenv_file(data_dir / ".env")
    load_dotenv_file()


def _cmd_corpus_build(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir)
    input_path = Path(args.input) if args.input else None
    sources_file = Path(args.sources_file) if args.sources_file else None
    result = build_corpus(
        data_dir=data_dir,
        input_path=input_path,
        fmt=args.format,
        author_ids=args.author_id or None,
        sources_file=sources_file,
        replace_history=args.replace_history,
        text_field=args.text_field,
    )
    print(f"Corpus built and locked successfully in {result.data_dir}")
    print(f"  Version: v{result.manifest.version} (clean_rules={result.manifest.clean_rules_version})")
    print(
        f"  Raw records: imported={result.imported_count}, total_history={result.total_raw_count}, "
        f"kept={result.cleaned_kept_count}, dropped={result.cleaned_dropped_count}"
    )
    print(f"  Unique utterances: {result.unique_count} (IDs 1..{result.unique_count})")
    print(f"  corpus_sha256:   {result.lock.corpus_sha256}")
    print(f"  manifest_sha256: {result.lock.manifest_sha256}")
    return 0


def _cmd_corpus_verify(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir)
    verified = verify_corpus_lock(data_dir)
    print(f"OK: corpus.lock.json verified for {data_dir}")
    print(f"  Version: v{verified.manifest.version}")
    print(f"  Records: {len(verified)}")
    print(f"  Authors: {list(verified.manifest.author_ids)}")
    print(f"  Chats:   {list(verified.manifest.chat_ids)}")
    print(f"  SHA256:  {verified.lock.corpus_sha256}")
    return 0


def _cmd_sticker_label(args: argparse.Namespace) -> int:
    result = label_stickers(
        data_dir=Path(args.data_dir),
        images_dir=Path(args.images_dir),
        providers_file=Path(args.providers) if args.providers else None,
        provider_name=args.provider,
        stub_only=args.stub_only,
    )
    print(f"Updated {result.stickers_file}")
    print(
        f"  Total stickers: {result.total_stickers} "
        f"(added={result.added_count}, vision_labeled={result.labeled_with_vision})"
    )
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir)
    _load_env_for_data_dir(data_dir)
    providers_file = Path(args.providers) if args.providers else None
    audit_path = Path(args.audit_log) if args.audit_log else None

    persona = load_persona_config(data_dir)
    corpus = verify_corpus_lock(data_dir)
    stickers = load_stickers(data_dir)
    providers_cfg = load_providers_config(providers_file)

    # Instantiate full SomebodyEngine in offline check mode (never connects to Feishu)
    engine = SomebodyEngine(
        data_dir=data_dir,
        persona=persona,
        corpus=corpus,
        stickers=stickers,
        providers_config=providers_cfg,
        adapter=InMemoryAdapter(require_sticker_image_key=False),
        audit_path=audit_path,
        mock_llm=False,
    )
    empty_key_stickers = [s.id for s in stickers if not s.has_live_key]
    enabled_providers = [p.name for p in providers_cfg.providers if p.enabled]

    print(f"CHECK PASSED: {data_dir}")
    print(f"  Persona:           {persona.name} (is_demo={persona.is_demo})")
    print(f"  Corpus Lock:       OK (v{corpus.manifest.version}, {len(corpus)} utterances, sha256={corpus.lock.corpus_sha256[:12]}...)")
    print(f"  Static Prompt:     ~{engine.prompt_builder.static_token_estimate} tokens")
    print(f"  Stickers:          {len(stickers)} loaded ({len(empty_key_stickers)} without live key)")
    print(f"  Enabled Providers: {enabled_providers or ['(none - local/random fallback only)']}")
    print(f"  Allowed Chats:     {len(persona.triggers.mention.allowed_chat_ids)} configured (allow_dm={persona.triggers.mention.allow_dm})")
    if persona.is_demo:
        print("  Demo Safety Lock:  ACTIVE (live `somebody serve` is blocked unless --allow-demo-live is passed)")
    return 0


def _cmd_simulate(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir)
    _load_env_for_data_dir(data_dir)
    providers_file = Path(args.providers) if args.providers else None

    async def _zero_sleep(_: float) -> None:
        return None

    engine = SomebodyEngine.from_data_dir(
        data_dir,
        providers_file=providers_file,
        mock_llm=args.mock_llm,
        sleep_fn=_zero_sleep,
    )

    messages = list(args.message) if args.message else _DEFAULT_SIMULATE_SCENARIOS

    async def _run() -> None:
        if args.interactive:
            print(f"Interactive somebody sandbox ({engine.persona.name}). Type 'exit' or Ctrl+D to quit.")
            while True:
                try:
                    line = input("You> ").strip()
                except EOFError:
                    break
                if not line or line.lower() in ("exit", "quit"):
                    break
                res = await engine.simulate_turn(line, chat_id=args.chat_id)
                _print_simulation_result(line, res)
            return

        for msg in messages:
            res = await engine.simulate_turn(msg, chat_id=args.chat_id)
            _print_simulation_result(msg, res)

    asyncio.run(_run())
    return 0


def _cmd_chat(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir)
    _load_env_for_data_dir(data_dir)
    providers_file = Path(args.providers) if args.providers else None

    async def _zero_sleep(_: float) -> None:
        return None

    engine = SomebodyEngine.from_data_dir(
        data_dir,
        providers_file=providers_file,
        mock_llm=args.mock_llm,
        sleep_fn=_zero_sleep,
    )

    async def _run() -> None:
        res = await engine.simulate_turn(args.message, chat_id=args.chat_id)
        _print_simulation_result(args.message, res)

    asyncio.run(_run())
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir)
    _load_env_for_data_dir(data_dir)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

    providers_file = Path(args.providers) if args.providers else (
        Path(os.environ["SOMEBODY_PROVIDERS_FILE"])
        if os.environ.get("SOMEBODY_PROVIDERS_FILE")
        else None
    )
    audit_path = Path(args.audit_log) if args.audit_log else Path(
        os.environ.get("SOMEBODY_AUDIT_LOG", "./runtime/audit.jsonl")
    )
    lock_path = Path(args.lock_file) if args.lock_file else Path(
        os.environ.get("SOMEBODY_LOCK_FILE", "./runtime/somebody.lock")
    )
    drain_timeout = float(
        args.shutdown_timeout
        if args.shutdown_timeout is not None
        else os.environ.get("SOMEBODY_SHUTDOWN_TIMEOUT_SECONDS", "570")
    )

    # Validate persona & corpus lock BEFORE acquiring flock or connecting
    persona = load_persona_config(data_dir)
    if persona.is_demo and not args.allow_demo_live:
        raise DemoLiveRefusedError(
            f"Refusing to start live Feishu service with demo data '{data_dir}' (is_demo: true). "
            "Pass --allow-demo-live only if you intentionally want to run the demo persona live."
        )
    corpus = verify_corpus_lock(data_dir)
    stickers = load_stickers(data_dir)
    providers_cfg = load_providers_config(providers_file)

    app_id = (os.environ.get("FEISHU_APP_ID") or os.environ.get("LARK_APP_ID") or "").strip()
    app_secret = (os.environ.get("FEISHU_APP_SECRET") or os.environ.get("LARK_APP_SECRET") or "").strip()
    domain = (os.environ.get("FEISHU_DOMAIN") or os.environ.get("LARK_DOMAIN") or "feishu").strip()
    bot_open_id = (
        os.environ.get("FEISHU_BOT_OPEN_ID")
        or os.environ.get("BOT_OPEN_ID")
        or os.environ.get("LARK_BOT_OPEN_ID")
        or ""
    ).strip()
    bot_name = (os.environ.get("BOT_NAME") or persona.name).strip()
    if not app_id or not app_secret:
        raise ValueError(
            "FEISHU_APP_ID/FEISHU_APP_SECRET (or LARK_APP_ID/LARK_APP_SECRET) must be set in environment or .env"
        )

    adapter = FeishuAdapter(
        app_id=app_id,
        app_secret=app_secret,
        domain=domain,
        bot_open_id=bot_open_id,
        bot_name=bot_name,
    )
    engine = SomebodyEngine(
        data_dir=data_dir,
        persona=persona,
        corpus=corpus,
        stickers=stickers,
        providers_config=providers_cfg,
        adapter=adapter,
        audit_path=audit_path,
    )

    with SingleInstanceLock(lock_path):
        async def _serve_forever() -> None:
            stop_event = asyncio.Event()
            loop = asyncio.get_running_loop()

            def _request_stop() -> None:
                stop_event.set()

            for sig in (signal.SIGINT, signal.SIGTERM):
                try:
                    loop.add_signal_handler(sig, _request_stop)
                except NotImplementedError:
                    pass

            await engine.start(allow_demo_live=args.allow_demo_live, is_live_im=True)
            print(f"somebody serving '{persona.name}' (corpus v{corpus.manifest.version}, {len(corpus)} lines)...")
            await stop_event.wait()
            print(f"Graceful shutdown initiated (draining in-flight tasks up to {drain_timeout:.0f}s)...")
            drained = await engine.shutdown(timeout_seconds=drain_timeout)
            print(f"Shutdown complete (drained={drained}).")

        asyncio.run(_serve_forever())
    return 0


def _cmd_stats(args: argparse.Namespace) -> int:
    audit_path = Path(args.audit_log)
    stats = compute_audit_stats(audit_path, recent_limit=args.recent)
    if args.json:
        print(
            json.dumps(
                {
                    "total_events": stats.total_events,
                    "reply_events": stats.reply_events,
                    "echo_events": stats.echo_events,
                    "trigger_distribution": stats.trigger_distribution,
                    "latency_p50_ms": stats.latency_p50_ms,
                    "latency_p90_ms": stats.latency_p90_ms,
                    "provider_hits": stats.provider_hits,
                    "fallback_rate": stats.fallback_rate,
                    "candidate_filter_rate": stats.candidate_filter_rate,
                    "rank_distribution": stats.rank_distribution,
                    "recent_records": stats.recent_records,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(f"Audit Stats: {audit_path}")
    print(f"  Total Events:          {stats.total_events} (replies={stats.reply_events}, echoes={stats.echo_events})")
    print(f"  Trigger Distribution:  {stats.trigger_distribution}")
    print(f"  Latency:               p50={stats.latency_p50_ms}ms, p90={stats.latency_p90_ms}ms")
    print(f"  Provider Hits:         {stats.provider_hits}")
    print(f"  Fallback Rate:         {stats.fallback_rate * 100:.1f}%")
    print(f"  Candidate Filter Rate: {stats.candidate_filter_rate * 100:.1f}%")
    print(f"  Selected Rank Dist:    {stats.rank_distribution}")
    if stats.recent_records:
        print(f"  Recent Records (last {len(stats.recent_records)}):")
        for rec in stats.recent_records:
            ev = rec.get("event")
            chat = rec.get("chat_id", "-")
            prov = rec.get("provider_name", "-")
            lat = rec.get("latency_ms", 0)
            print(f"    - event={ev} chat={chat} provider={prov} latency={lat}ms")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="somebody",
        description="Pick-Only, Never Write — open-source group-chat clone bot framework.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    # init
    p_init = sub.add_parser("init", help="Scaffold a new clone data directory")
    p_init.add_argument("dir", help="Target directory to create")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing scaffold files")
    p_init.set_defaults(func=_cmd_init)

    # corpus
    p_corpus = sub.add_parser("corpus", help="Offline 5-step corpus build & lock verification")
    sub_corpus = p_corpus.add_subparsers(dest="corpus_cmd", required=True)

    p_cbuild = sub_corpus.add_parser("build", help="Import, full re-clean, dedup, manifest, and lock corpus")
    p_cbuild.add_argument("--data-dir", required=True, help="Target data directory")
    p_cbuild.add_argument("--input", required=False, help="Input file (txt/jsonl/csv/sqlite/feishu-json)")
    p_cbuild.add_argument("--format", default="auto", choices=SUPPORTED_FORMATS, help="Input format")
    p_cbuild.add_argument("--text-field", default=None, help="Explicit text field/column name for jsonl/csv/sqlite")
    p_cbuild.add_argument("--author-id", action="append", default=[], help="Restrict import to author ID(s)")
    p_cbuild.add_argument("--sources-file", default=None, help="Optional sources.yaml override")
    p_cbuild.add_argument("--replace-history", action="store_true", help="Discard prior raw history before import")
    p_cbuild.set_defaults(func=_cmd_corpus_build)

    p_cverify = sub_corpus.add_parser("verify", help="Verify corpus.lock.json integrity offline")
    p_cverify.add_argument("--data-dir", required=True, help="Data directory to verify")
    p_cverify.set_defaults(func=_cmd_corpus_verify)

    # sticker
    p_sticker = sub.add_parser("sticker", help="Sticker whitelist management & vision labeling")
    sub_sticker = p_sticker.add_subparsers(dest="sticker_cmd", required=True)

    p_slabel = sub_sticker.add_parser("label", help="Scan images and generate stickers.yaml entries")
    p_slabel.add_argument("--data-dir", required=True, help="Target data directory")
    p_slabel.add_argument("--images-dir", required=True, help="Local directory containing sticker images")
    p_slabel.add_argument("--providers", "--providers-file", dest="providers", default=None, help="Path to providers.yaml")
    p_slabel.add_argument("--provider", default=None, help="Specific vision provider name")
    p_slabel.add_argument("--stub-only", action="store_true", help="Write TODO stub descriptions without LLM calls")
    p_slabel.set_defaults(func=_cmd_sticker_label)

    # check
    p_check = sub.add_parser("check", help="Pre-restart validation without connecting to live IM")
    p_check.add_argument("--data-dir", required=True, help="Data directory")
    p_check.add_argument("--providers", "--providers-file", dest="providers", default=None, help="Optional providers.yaml path")
    p_check.add_argument("--audit-log", default=None, help="Optional audit.jsonl path")
    p_check.set_defaults(func=_cmd_check)

    # simulate
    p_sim = sub.add_parser("simulate", help="Run local sandbox simulation")
    p_sim.add_argument("--data-dir", required=True, help="Data directory")
    p_sim.add_argument("--providers", "--providers-file", dest="providers", default=None, help="Optional providers.yaml path")
    p_sim.add_argument("--mock-llm", action="store_true", help="Use offline deterministic mock LLM")
    p_sim.add_argument("--chat-id", default="sim-chat-1", help="Simulated chat ID")
    p_sim.add_argument("--message", action="append", default=[], help="Custom message(s) to simulate")
    p_sim.add_argument("--interactive", action="store_true", help="Interactive REPL mode")
    p_sim.set_defaults(func=_cmd_simulate)

    # chat
    p_chat = sub.add_parser("chat", help="Single-turn local sandbox test")
    p_chat.add_argument("message", help="Message to send to the clone")
    p_chat.add_argument("--data-dir", required=True, help="Data directory")
    p_chat.add_argument("--providers", "--providers-file", dest="providers", default=None, help="Optional providers.yaml path")
    p_chat.add_argument("--mock-llm", action="store_true", help="Use offline deterministic mock LLM")
    p_chat.add_argument("--chat-id", default="sim-chat-1", help="Simulated chat ID")
    p_chat.set_defaults(func=_cmd_chat)

    # serve
    p_serve = sub.add_parser("serve", help="Run live Feishu/Lark WebSocket bot service")
    p_serve.add_argument("--data-dir", required=True, help="Data directory")
    p_serve.add_argument("--providers", "--providers-file", dest="providers", default=None, help="Optional providers.yaml path")
    p_serve.add_argument("--audit-log", default=None, help="Path to JSONL audit log")
    p_serve.add_argument("--lock-file", default=None, help="Path to single-instance flock file")
    p_serve.add_argument("--shutdown-timeout", type=float, default=None, help="Graceful drain timeout (s)")
    p_serve.add_argument(
        "--allow-demo-live",
        action="store_true",
        help="Explicitly allow connecting an is_demo: true data directory to live Feishu",
    )
    p_serve.set_defaults(func=_cmd_serve)

    # stats
    p_stats = sub.add_parser("stats", help="Aggregate metrics from JSONL audit logs")
    p_stats.add_argument("--audit-log", required=True, help="Path to audit.jsonl")
    p_stats.add_argument("--recent", type=int, default=10, help="Number of recent entries to display")
    p_stats.add_argument("--json", action="store_true", help="Emit JSON output")
    p_stats.set_defaults(func=_cmd_stats)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (CorpusLockError, DemoLiveRefusedError, LockAlreadyHeldError, ValueError, FileNotFoundError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
