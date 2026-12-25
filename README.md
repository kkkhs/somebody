<div align="center">

# somebody

A corpus-grounded group chat bot framework that replies using lines from your own message history.

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-22C55E)](LICENSE)
[![CI](https://img.shields.io/badge/CI-GitHub%20Actions-2088FF)](.github/workflows/ci.yml)

**English** | [简体中文](README.zh-CN.md)

</div>

---

## Overview

`somebody` builds a local, SHA256-locked corpus from your own chat exports and runs a group chat bot that selects replies directly from those verified lines. It includes a Feishu / Lark WebSocket adapter, configurable triggers and per-chat deduplication, an ordered model provider chain with offline fallback, and an abstract [`IMAdapter`](src/somebody/adapters/base.py) interface for other messaging platforms.

![Architecture Overview](docs/assets/architecture.svg)

## Features

- **Verified corpus replies**: Candidate responses are checked against your local corpus by ID and exact text, with a final provenance assertion inside `IMAdapter` before any non-echo message is sent.
- **Data and code isolation**: Persona config, filters, stickers, and corpus files live inside `--data-dir`; demo datasets marked `is_demo: true` refuse live IM connections unless `--allow-demo-live` is set.
- **Configurable triggers and guardrails**: Supports `@mention` / DM (with a fail-closed group allowlist), repeated-message echo (blocking `<at ...>` tags), reaction-threshold replies, per-chat deduplication, and paced multi-message output.
- **Multi-format corpus pipeline**: Imports `txt`, `jsonl`, `csv`, read-only `sqlite`, and `feishu-json` (with optional `--text-field`), applies cleaning and exclusion rules from `sources.yaml`, and writes `corpus.lock.json`.
- **Pluggable model providers**: Supports `openai_compat`, `gemini`, `anthropic`, and `cli_agent` in an ordered chain with quota cooldown, plus built-in offline lexical and random fallback.
- **Feishu / Lark WebSocket & extensible adapters**: Uses the official WebSocket long-connection SDK (no public webhook required) and exposes [`IMAdapter`](src/somebody/adapters/base.py) for custom integrations.

## How It Works

![Message Processing Pipeline](docs/assets/pipeline.svg)

1. **Isolated data directory**: All user-specific state (`persona.yaml`, `sources.yaml`, `stickers.yaml`, `corpus.jsonl`, `manifest.json`, `corpus.lock.json`) stays in `--data-dir` and is verified against its SHA256 lock on startup.
2. **Pre-send verification**: Model outputs are parsed and matched against the locked corpus and sticker whitelist, filtered by per-chat deduplication rules, and checked again by `IMAdapter` before delivery.
3. **Offline fallback**: If all configured model providers time out, error, or enter quota cooldown, selection falls back to local lexical overlap matching and then to an unblocked corpus line.

## Quick Start

Requires **Python 3.11+** and [`uv`](https://docs.astral.sh/uv/).

### Local Demo Sandbox

Test the included fictional dataset in `examples/demo-data` without Feishu credentials or model API keys:

```bash
uv sync
uv run somebody check --data-dir examples/demo-data
uv run somebody simulate --data-dir examples/demo-data --mock-llm
```

You can also run a single prompt or interactive session:

```bash
uv run somebody chat "今天中午吃啥呀？" --data-dir examples/demo-data --mock-llm
uv run somebody simulate --data-dir examples/demo-data --mock-llm --interactive
```

[`examples/demo-data/persona.yaml`](examples/demo-data/persona.yaml) sets `is_demo: true`, so `somebody serve` refuses to connect it to live Feishu / Lark unless `--allow-demo-live` is passed.

### Using Your Own Corpus

1. **Initialize a data directory** (creates `persona.yaml`, `stickers.yaml`, `sources.yaml`, `providers.example.yaml`, `.env.example`):

   ```bash
   uv run somebody init ./data
   ```

2. **Import your message history and verify the corpus lock**:

   ```bash
   uv run somebody corpus build \
     --data-dir ./data \
     --input ./messages.jsonl \
     --format auto \
     --author-id your_author_id
   uv run somebody corpus verify --data-dir ./data
   ```

   Supported `--format` values: `auto`, `txt`, `jsonl`, `csv`, `sqlite` (read-only), and `feishu-json`. Pass `--text-field <name>` when `jsonl`, `csv`, or `sqlite` uses a custom column or field name. After updating filters in `sources.yaml`, re-run `somebody corpus build --data-dir ./data` without `--input` to rebuild from stored raw history (or pass `--replace-history` to discard prior raw records).

3. **(Optional) Label local sticker images** (`.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`) into `data/stickers.yaml`:

   ```bash
   uv run somebody sticker label --data-dir ./data --images-dir ./stickers --stub-only
   # Or auto-label with a vision-enabled provider:
   uv run somebody sticker label --data-dir ./data --images-dir ./stickers --providers ./providers.yaml
   ```

   Populate Feishu `image_key` (`img_` prefix) or native sticker `file_key` in `stickers.yaml` (`msg_type: auto` handles both).

4. **Configure credentials, validate, and run**:

   ```bash
   cp .env.example .env
   cp providers.example.yaml providers.yaml
   uv run somebody check --data-dir ./data --providers ./providers.yaml
   uv run somebody serve --data-dir ./data --providers ./providers.yaml
   ```

## Feishu / Lark Setup

Create a **Self-Built App** in the [Feishu Open Platform](https://open.feishu.cn/) or [Lark Developer Console](https://open.larksuite.com/), enable the **Bot** capability, and select **Long Connection (WebSocket)** under **Events & Callbacks**. Enable the scopes and events you need:

| Feature | Type | Event / Permission Scope | Notes |
| --- | --- | --- | --- |
| Receive messages | Event (WS) | `im.message.receive_v1` | Required for group and DM delivery |
| Group `@mention` | Permission | `im:message.group_at_msg:readonly` | Receive group messages mentioning the bot |
| Direct messages | Permission | `im:message.p2p_msg:readonly` | Needed only when `allow_dm: true` |
| Echo & reaction triggers | Permission | `im:message.group_msg` | Required to receive non-mention group messages |
| Reaction count polling | Permission | `im:message.reaction:read` | Reads reaction totals via `message_reaction.list` |
| Immediate reaction hook | Event (WS) | `im.message.reaction.created_v1` | Optional; triggers an immediate count check |
| Reply-chain context | Permission | `im:message:readonly` | Fetches ancestor messages along `parent_id` |
| Image context | Permission | `im:resource` | Downloads images referenced in chat messages |
| Send replies | Permission | `im:message:send_as_bot` | Required to send text, images, and stickers |

- Echo and reaction triggers require `im:message.group_msg`; without it, the bot only receives `@mention` events.
- Permission and event changes on Feishu / Lark take effect only after publishing a new app version.
- The group allowlist defaults to empty (deny all). Configure `SOMEBODY_ALLOWED_CHAT_IDS` in `.env` (or `triggers.mention.allowed_chat_ids` in `persona.yaml`), and set `FEISHU_BOT_OPEN_ID` for exact self-filtering and `@mention` detection.

## Model Providers

Providers run in the order listed in `providers.yaml`. Full templates are available in [`providers.example.yaml`](providers.example.yaml) and environment variables in [`.env.example`](.env.example).

| Type | Modes / Endpoints | Vision | Notes |
| --- | --- | --- | --- |
| `openai_compat` | OpenAI, DeepSeek, OpenRouter, vLLM, Ollama | Configurable | Set `base_url`, `api_key`, `model`, and `supports_vision` |
| `gemini` | `mode: api` or `mode: vertex_cli` | Yes | REST API or local `vertex-gemini` wrapper (stdin fallback over 96 KiB) |
| `anthropic` | Anthropic Messages API | Yes | Supports `enable_prompt_cache: true` on the static corpus system block |
| `cli_agent` | Local CLI subprocess (e.g. `claude -p`) | Default `false` | Runs in an isolated temp directory with quota cooldown and tool-output kill guard |
| `fallback` | Built-in offline fallback | No | Local CJK lexical overlap matcher followed by an unblocked corpus entry |

Minimal `providers.yaml` example:

```yaml
providers:
  - name: primary-openai
    type: openai_compat
    enabled: true
    base_url: "${OPENAI_BASE_URL:-https://api.openai.com/v1}"
    api_key: "${OPENAI_API_KEY}"
    model: "gpt-4.1"
    supports_vision: true
    timeout_seconds: 35

  - name: backup-anthropic
    type: anthropic
    enabled: false
    api_key: "${ANTHROPIC_API_KEY}"
    model: "claude-sonnet-4-20250514"
    supports_vision: true
    enable_prompt_cache: true
    timeout_seconds: 35

fallback:
  enable_local_lexical: true
  local_min_score: 0.08
  enable_random_floor: true
```

## CLI & Deployment

### CLI Reference

Verified against [`src/somebody/cli.py`](src/somebody/cli.py) (`--providers` also accepts `--providers-file`; run `somebody --version` to print the installed version):

| Command | Description |
| --- | --- |
| `somebody init <dir> [--force]` | Create starter config templates in `<dir>` |
| `somebody corpus build --data-dir <dir> [--input <path>] [--format auto\|txt\|jsonl\|csv\|sqlite\|feishu-json] [--text-field <name>] [--author-id <id>] [--sources-file <path>] [--replace-history]` | Import, clean, deduplicate, and lock the corpus |
| `somebody corpus verify --data-dir <dir>` | Verify `corpus.lock.json`, `manifest.json`, and `corpus.jsonl` offline |
| `somebody sticker label --data-dir <dir> --images-dir <dir> [--providers <path>] [--provider <name>] [--stub-only]` | Scan images and update `stickers.yaml` |
| `somebody check --data-dir <dir> [--providers <path>] [--audit-log <path>]` | Run offline config, lock, and engine checks |
| `somebody simulate --data-dir <dir> [--providers <path>] [--mock-llm] [--chat-id <id>] [--message <msg>] [--interactive]` | Run local simulation scenarios or an interactive REPL |
| `somebody chat "<msg>" --data-dir <dir> [--providers <path>] [--mock-llm] [--chat-id <id>]` | Run a single-turn local test |
| `somebody serve --data-dir <dir> [--providers <path>] [--audit-log <path>] [--lock-file <path>] [--shutdown-timeout <sec>] [--allow-demo-live]` | Run the live Feishu / Lark WebSocket service |
| `somebody stats --audit-log <path> [--recent <N>] [--json]` | Summarize metrics from `audit.jsonl` |

### Key `persona.yaml` Defaults

| Setting | Default | Description |
| --- | --- | --- |
| `max_burst` / `candidate_weights` | `3` / `[6, 3, 1]` | Max text lines per reply and weighted sampling across candidate ranks |
| `triggers.mention` | `allowed_chat_ids: []`, `allow_dm: false` | Group allowlist and DM toggle (`SOMEBODY_ALLOWED_CHAT_IDS` / `SOMEBODY_ALLOW_DM`) |
| `triggers.echo` | `window_size: 5`, `threshold: 3` | Window size and identical-message count for group echo |
| `triggers.hot_reaction` | `threshold: 10`, `poll_interval_seconds: 30`, `zero_stop_minutes: 10`, `max_watch_minutes: 60` | Reaction count threshold and watch window |
| `dedup` | `text_recent_messages: 30`, `text_recent_days: 7`, `sticker_recent_messages: 15`, `sticker_recent_days: 2` | Per-chat text and sticker cooldown windows |
| `context` / `typing_delay` | `max_reply_depth: 12`, `max_images: 3`, `0.6s–2.8s` | Reply-chain depth, image limit, and inter-message delay |

### Deployment & Custom Adapters

- **Docker Compose**: Run `docker compose up -d --build` using [`Dockerfile`](Dockerfile) and [`docker-compose.yml`](docker-compose.yml) (mounts `./data` and `./providers.yaml` read-only with `stop_grace_period: 10m`).
- **systemd**: Copy [`deploy/somebody.service`](deploy/somebody.service) to `/etc/systemd/system/somebody.service`, adjust paths, and enable with `systemctl enable --now somebody.service` (`KillSignal=SIGTERM`, `TimeoutStopSec=600`).
- **Safe restart**: `./scripts/safe_restart.sh ./data ./providers.yaml` runs `uv run pytest` and `uv run somebody check` before restarting via systemd or `SIGTERM`.
- **Custom IM adapters**: Subclass [`IMAdapter`](src/somebody/adapters/base.py) (`start`, `stop`, `send_text`, `send_sticker`, `get_message`, `count_reactions`, `download_image`) and call `assert_text_send_allowed` / `assert_sticker_send_allowed` inside outbound methods.

## Data & Notes

- **Outbound data**: When an external cloud API or CLI provider is enabled, each reply turn sends your corpus, sticker descriptions, active conversation context (including reply-chain ancestors), and downloaded images to the provider configured in `providers.yaml`. Use `sources.yaml` (`author_ids`, `blocked_words`, `blocked_regexes`, `exclude_message_ids`) to filter sensitive messages before building the corpus, or point `openai_compat` at a local server (such as vLLM or Ollama).
- **Single-instance runtime**: `somebody serve` uses a local `flock` lockfile (`./runtime/somebody.lock`) and in-memory reservation and reaction-watch state (replaying prior sends from `audit.jsonl` on restart). Multi-replica deployment is not supported.
- **Repository privacy check**: Run `uv run python scripts/privacy_check.py` (also executed in [CI](.github/workflows/ci.yml)) to scan for secrets, intranet URLs, non-example emails, and real Feishu IDs.
- **License**: Released under the [MIT License](LICENSE).
