# somebody — Pick-Only, Never Write

[English](README.md) | [简体中文](README.zh-CN.md)

**`somebody`** is an open-source, clean-room Python framework for building a **"Pick-Only, Never Write" (只挑不写)** group-chat clone bot for Feishu/Lark (with an extensible `IMAdapter` interface for WeCom, DingTalk, Telegram, Discord, etc.).

Instead of letting an LLM hallucinate out-of-character prose, `somebody` feeds your entire deduplicated, compactly numbered historical utterance corpus and sticker whitelist straight into the model, asks for 3 ranked candidates, **double-checks every line against a SHA256-locked corpus**, enforces 4-category per-chat deduplication and weighted sampling, and delivers 1–3 human-paced burst messages with a final pre-send provenance assertion.

> **中文简介**：`somebody` 是一个完全开源的「**只挑不写（Pick-Only, Never Write）**」群聊分身机器人框架。代码与数据目录彻底隔离，内置 5 步离线语料清洗与 SHA256 语料锁、全量短编号紧凑 Prompt、双核对救回与截断、4 类按群避重与并发占位/串行发送锁、6:3:1 加权抽样、真人节奏 1～3 条连发 + 表情包联动、飞书长连接双线程隔离、三大触发机制与 6 级可插拔兜底链路。完整中文文档请见 [README.zh-CN.md](README.zh-CN.md)。

---

## Core Architecture

```
Incoming IM Event (Feishu WS Receiver Thread -> ms ACK -> Async Worker Loop)
   │
   ├── Trigger 1: @Mention / DM (fail-closed allowlist, ignores bots & files/audio/cards)
   ├── Trigger 2: 3-in-a-Row Group Echo (window=5, threshold=3, wave dedup, hard `<at>` block)
   └── Trigger 3: High-Reaction Proactive Reply (30s poll, 10m zero-stop, 60m max, instant reaction hook)
          │
          ▼
   ContextBuilder (parent_id reply chain + TTL cache + speaker labels + multimodal image placeholders)
          │
          ▼
   PromptBuilder (Static Prefix [3 Core Rules + Persona + Full Compact Corpus + Stickers]
                  + Dynamic Suffix [Avoid List <=400 + Multi-Turn Context])
          │
          ▼
   6-Tier Fallback Chain (OpenAI-Compat -> Gemini -> Anthropic -> Sandboxed CLI Agent -> Local Lexical -> Random Floor)
          │
          ▼
   CandidateParser (ID+Text Double-Check -> Exact Corpus Adoption / Text Rescue / Bad-Line Truncation)
          │
          ▼
   DedupManager (4 Categories + Global Async Reservation Lock + Prefix Rescue) + WeightedSampler (6:3:1)
          │
          ▼
   HumanPacedSender (Per-Chat Serial Lock + Typing Delay + Topic Thread Preservation)
          │
          ▼
   IMAdapter Final Pre-Send Corpus Lock & Sticker Whitelist Guard -> Send + Audit JSONL
```

## Key Features

- **Strict Code/Data Isolation & Demo Safety Lock**: Zero hardcoded persona/corpus/group data inside `src/somebody/`. Every persona lives in its own data directory (`persona.yaml`, `corpus.jsonl`, `manifest.json`, `corpus.lock.json`, `stickers.yaml`, `sources.yaml`). Demo data carries `is_demo: true` and refuses live `somebody serve` unless `--allow-demo-live` is explicitly passed.
- **5-Step Offline Corpus Pipeline (`somebody corpus build`)**: Multi-format import (`txt`, `jsonl`, `csv`, `sqlite`, `feishu-json`) with strict target-author filtering, **full re-cleaning of all historical + new records on every build**, compact `1..N` deduplication with occurrence counts, versioned `manifest.json`, and fail-closed SHA256 `corpus.lock.json`.
- **Cache-Friendly Full-Corpus Prompt**: No brittle lexical pre-filtering. Static prefix contains the **Three Core Rules** (Respond to the Action / Never Paraphrase / Read-Through Filter for Generic Filler), persona style, full `id: text` corpus, and full `E_id: description` sticker list; dynamic suffix holds per-turn avoid items (up to 400) and chronological dialogue context.
- **Double-Check Verification & Provenance Lock**: Every candidate line is verified against the locked corpus (exact verbatim adoption even if the LLM made minor punctuation/1–2 char typos, text-based ID rescue on misquoted IDs, strict candidate truncation on unmatchable lines) plus a final pre-send assertion at the `IMAdapter` boundary.
- **4-Category Per-Chat Deduplication & Concurrency Locks**: Avoids (1) the trigger sentence verbatim, (2) recent 30 sent messages or 7 days of text, (3) recent 15 sent messages or 2 days of stickers, and (4) concurrent in-flight reservations via a global async reservation lock + per-chat serial send lock. Recovers state from `audit.jsonl` on restart.
- **6-Tier Pluggable Fallback & Sandboxed CLI Agent**: Ordered model providers (`openai_compat`, `gemini` REST/CLI, `anthropic` with prompt caching, `cli_agent`) followed by Tier 5 local CJK unigram/bigram lexical match and Tier 6 random clean utterance floor. `cli_agent` runs each request in a fresh empty temp directory, guards against `/` slash commands with a fixed prefix, immediately kills the subprocess on tool/permission stream output, and uses a per-bucket quota circuit breaker (capped at 30 min cooldown with auto-probe recovery).
- **Production Operations**: Single-instance `flock`, `SIGTERM`/`SIGINT` graceful in-flight draining (default `570s`), `scripts/safe_restart.sh`, `scripts/privacy_check.py`, `deploy/somebody.service`, `Dockerfile`, and `docker-compose.yml`.

---

## Quick Start (5 Minutes)

Requires **Python >= 3.11** and [`uv`](https://docs.astral.sh/uv/).

```bash
# 1. Install dependencies
uv sync

# 2. Verify the built-in fictional demo dataset (offline, no Feishu credentials needed)
uv run somebody check --data-dir examples/demo-data

# 3. Run the local sandbox simulation with the built-in mock LLM
uv run somebody simulate --data-dir examples/demo-data --mock-llm

# 4. Try a single custom message
uv run somebody chat "今天中午吃啥呀？" --data-dir examples/demo-data --mock-llm

# 5. Run the full test suite & privacy scan
uv run pytest
uv run python scripts/privacy_check.py
```

---

## Bring Your Own Persona & Data

```bash
# 1. Scaffold a clean data directory
uv run somebody init ./data

# 2. Import your messages (supports txt, jsonl, csv, sqlite, feishu-json)
uv run somebody corpus build \
  --data-dir ./data \
  --input ./my_messages.jsonl \
  --format auto \
  --author-id my_author_id

# 3. Verify corpus.lock.json integrity
uv run somebody corpus verify --data-dir ./data

# 4. (Optional) Scan local sticker images into stickers.yaml
uv run somebody sticker label --data-dir ./data --images-dir ./my_stickers --stub-only

# 5. Copy and edit .env & providers.yaml, then run pre-flight check
cp .env.example .env
cp providers.example.yaml providers.yaml
uv run somebody check --data-dir ./data --providers ./providers.yaml

# 6. Start the live Feishu WebSocket service
uv run somebody serve --data-dir ./data --providers ./providers.yaml
```

---

## CLI Reference

| Command | Purpose |
| --- | --- |
| `somebody init <dir>` | Scaffold `persona.yaml`, `stickers.yaml`, `sources.yaml`, `providers.example.yaml`, `.env.example` |
| `somebody corpus build --data-dir <dir> --input <path>` | Run the 5-step import -> full re-clean -> compact dedup -> manifest -> SHA256 lock pipeline |
| `somebody corpus verify --data-dir <dir>` | Strictly verify `corpus.lock.json`, `manifest.json`, and `corpus.jsonl` offline |
| `somebody sticker label --data-dir <dir> --images-dir <dir>` | Label local sticker images via vision provider or `--stub-only` |
| `somebody check --data-dir <dir>` | Full pre-restart check (config, corpus lock, stickers, engine load) without connecting to IM |
| `somebody simulate --data-dir <dir> [--mock-llm]` | Local sandbox showing token estimates, 3 candidates + double-check, dedup filter, final burst |
| `somebody chat "<msg>" --data-dir <dir>` | Single-turn local sandbox test |
| `somebody serve --data-dir <dir>` | Live Feishu WebSocket bot with `flock` and graceful `SIGTERM`/`SIGINT` drain |
| `somebody stats --audit-log <path>` | Trigger distribution, latency p50/p90, provider hit & fallback rate, filter rate, rank distribution |

---

## Extending to Other IM Platforms

Implement [`IMAdapter`](src/somebody/adapters/base.py) (`start`, `stop`, `send_text`, `send_sticker`, `get_message`, `count_reactions`, `download_image`) and call `self.assert_text_send_allowed(...)` and `self.assert_sticker_send_allowed(...)` in your outbound methods. Everything else — triggers, context builder, prompt caching, 6-tier fallback, double-check, dedup, and human-paced burst delivery — works automatically.

## Deployment

- **Safe Restart**: `./scripts/safe_restart.sh ./data ./providers.yaml`
- **systemd**: Copy `deploy/somebody.service` to `/etc/systemd/system/somebody.service` (`TimeoutStopSec=600` matches the 570s drain timeout).
- **Docker**: `docker compose up -d --build` (mounts `./data:ro`, `./providers.yaml:ro`, `./runtime`).

## License

MIT License — see [LICENSE](LICENSE).
