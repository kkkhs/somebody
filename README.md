<div align="center">

# somebody

### Pick-Only, Never Write: An open-source group-chat clone that only speaks in your real quotes.

*只挑不写：一个只说你本人原话的开源群聊分身框架*

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-22C55E)](LICENSE)
[![CI](https://img.shields.io/badge/CI-GitHub%20Actions-2088FF?logo=githubactions&logoColor=white)](.github/workflows/ci.yml)
[![Pick-Only](https://img.shields.io/badge/mode-Pick--Only%20%7C%20Never%20Write-F59E0B)](#why-pick-only)

**English** · [简体中文](README.zh-CN.md)

[5s Preview](#preview) · [Why Pick-Only](#why-pick-only) · [Architecture](#architecture) · [5-Min Sandbox](#quick-start) · [Bring Your Own Clone](#bring-your-own-clone) · [Feishu Setup](#feishu-setup) · [Model Guide](#model-selection) · [Security & Limits](#security)

</div>

---

<a id="preview"></a>
## 💬 5-Second Preview

Here is a 100% fictional group-chat moment powered by the built-in demo persona **阿码** (from [`examples/demo-data/`](examples/demo-data/)):

> **Teammate**: `@阿码` PM 刚拍板：加个小按钮，两行代码搞定，今晚顺手发版！
> *(“PM just signed off: add a tiny button, two lines of code, ship it tonight!”)*
>
> **阿码** *(quoted reply · corpus `#80`)*: 需求说很简单的时候，通常都不太简单
> *(“Whenever a spec is called ‘super simple’, it never is.”)*
>
> *(1.3s human typing pause…)*
>
> **阿码** *(corpus `#53`)*: 我已经把锅提前刷干净了
> *(“I’ve already scrubbed the blame pan clean ahead of time.”)*
>
> *(0.8s pause…)*
>
> **阿码** *(sticker `E8`)*: 🖼️ *Frozen hamster staring blankly — caption: “Don’t even mention this requirement”*

Notice the magic: **the teammate's message shares literally ZERO overlapping characters with quotes `#80` or `#53`.**

- A traditional **prompt-imitation bot** breaks character immediately (*“Haha, PMs always say that! Maybe align on scope and QA time first?”*).
- A **RAG top-K retrieval bot** misses punchlines that share no keywords or surface tokens with the incoming message.
- **`somebody` skips lexical pre-filtering and feeds your entire deduplicated, compactly numbered quote corpus directly into a long-context LLM**: it catches the subtext, picks a 2-line verbatim comeback + 1 whitelisted sticker from your real history, double-checks every line against a **SHA256 corpus lock**, and delivers them with human typing cadence.

Out of the box, it also joins two classic group-chat rituals: **3-in-a-row verbatim echo** (with hard `<at>` injection blocking) and **proactive chiming in when a human message hits 10 emoji reactions**.

---

<a id="why-pick-only"></a>
## 🎯 Why Full-Corpus + Pick-Only?

| Dimension | Prompt-Imitation Bot | RAG Top-K Bot | `somebody` (Full-Corpus + Pick-Only) |
| --- | --- | --- | --- |
| **Authenticity** | Drifts into generic “helpful AI” tone & lecturing | Stitched tone; depends heavily on chunk recall | **100% verbatim personal quotes** — punctuation, slang, and cadence intact |
| **Zero-Overlap Comebacks** | Understands subtext, but invents fake lines | **Weak spot**: misses jokes/irony with no shared words | **Global corpus scan**: catches subtext and sarcasm across your full history |
| **Hallucination / Liability** | High (can commit to deadlines or fabricate facts) | Medium (generation still paraphrases or invents) | **Hard engineering lock**: ID+text double-check + pre-send SHA256 provenance assertion |
| **Delivery Cadence** | Single wall-of-text reply | Usually single-turn text | **1–3 human-paced burst lines + sticker pairing** + topic thread preservation |
| **Anti-Repetition** | Fragile prompt hints; repeats catchphrases | Usually stateless across group turns | **4-category per-chat dedup** (trigger / 7d text / 2d stickers / in-flight) + **6:3:1 weighted draw** |
| **Long-Context Cost** | Small input | Small input (but extra vector DB ops) | Zero vector DB; static corpus prefix **maximizes prompt caching (up to ~90% savings on Claude)** |

---

<a id="architecture"></a>
## 🏗️ Architecture at a Glance

Ships with the official **Feishu / Lark WebSocket long-connection adapter** (no public domain or webhook tunnel required) and a clean [`IMAdapter`](src/somebody/adapters/base.py) abstraction for WeCom, DingTalk, Telegram, Discord, etc.

```mermaid
flowchart TD
    WS["Feishu WebSocket Dual-Thread: Receiver Thread ms ACK -> Async Worker Loop"] --> T1["Trigger 1: @Mention / DM (fail-closed allowlist, ignores bots & non-text)"]
    WS --> T2["Trigger 2: 3-in-a-Row Group Echo (window=5, threshold=3, wave dedup, hard at-tag block)"]
    WS --> T3["Trigger 3: High-Reaction Reply (30s poll, 10m zero-stop, 60m max, instant reaction hook)"]

    T1 --> CTX["ContextBuilder: parent_id Reply Chain + TTL Cache + Speaker Labels + Multimodal Images"]
    T3 --> CTX
    CTX --> PRM["PromptBuilder: Static Prefix (3 Core Rules + Persona + Full Compact Corpus + Stickers) + Dynamic Avoid & Context"]
    PRM --> CHAIN["6-Tier Pluggable Fallback: OpenAI-Compat / Gemini / Anthropic / Sandboxed CLI -> Local Lexical -> Random Floor"]
    CHAIN --> PARSE["CandidateParser: ID + Text Double-Check -> Exact Adoption / Text Rescue / Bad-Line Truncation"]
    PARSE --> DEDUP["DedupManager + WeightedSampler: 4-Category Per-Chat Dedup + Reservation Lock + Prefix Rescue + 6:3:1 Draw"]
    DEDUP --> SEND["HumanPacedSender: Per-Chat Serial Lock + Human Typing Burst (1-3) + Sticker Pause + Thread Preservation"]
    T2 -->|"bypasses LLM, safe echo only"| SEND
    SEND --> LOCK["IMAdapter Final Guard: Pre-Send SHA256 Corpus Lock & Sticker Whitelist Assertion -> Send + audit.jsonl"]
```

---

<a id="quick-start"></a>
## ⚡ 5-Minute Zero-Config Sandbox

Requires **Python >= 3.11** and [`uv`](https://docs.astral.sh/uv/). No Feishu credentials or LLM API keys needed — try the built-in fictional demo persona (**80 utterances + 8 stickers**) offline right away:

```bash
# 1. Install dependencies
uv sync

# 2. Run full offline pre-flight check (config, SHA256 corpus lock, engine load)
uv run somebody check --data-dir examples/demo-data

# 3. Run multi-scenario sandbox simulation (token estimates, double-check, dedup, burst output)
uv run somebody simulate --data-dir examples/demo-data --mock-llm

# 4. Send your own test message (or pass --interactive to `simulate` for a live REPL)
uv run somebody chat "今天中午吃啥呀？" --data-dir examples/demo-data --mock-llm
```

> [!NOTE]
> **Built-in Demo Safety Lock (`is_demo: true`)**: [`examples/demo-data/persona.yaml`](examples/demo-data/persona.yaml) sets `is_demo: true`. Running `somebody serve` against demo data fails closed and refuses to connect to live Feishu/Lark unless `--allow-demo-live` is explicitly passed.

---

<a id="bring-your-own-clone"></a>
## 🚀 Build Your Own Clone (4 Steps)

Code and personal data stay 100% isolated — every clone lives in its own `--data-dir`, with zero hardcoded persona, corpus, or chat IDs inside `src/somebody/`.

### Step 1 · Scaffold Your Data Directory

```bash
uv run somebody init ./data
```

Creates starter templates in `./data`: `persona.yaml`, `stickers.yaml`, `sources.yaml`, `providers.example.yaml`, and `.env.example` (existing files are preserved unless `--force` is passed). Edit `persona.yaml` with your clone's name, style, and selection rules.

### Step 2 · Import Your Corpus & Sign the SHA256 Lock

```bash
# Import your messages (auto-detects format; pass --author-id on multi-author exports to keep ONLY your quotes)
uv run somebody corpus build \
  --data-dir ./data \
  --input ./my_messages.jsonl \
  --format auto \
  --author-id your_author_id

# Verify corpus.lock.json & manifest.json offline
uv run somebody corpus verify --data-dir ./data
```

- **5 Supported Formats** (`--format auto` detects automatically):
  | Format | Details |
  | --- | --- |
  | `txt` | One utterance per line (attributed to `--author-id` when provided) |
  | `jsonl` | One JSON object per line; reads `text` / `reply` / `content` / `message` by default |
  | `csv` | Header CSV; reads `text` / `reply` / `content` / `message` column by default |
  | `sqlite` | Opened **read-only**; reads `messages` or `utterances` table (`text` / `reply` / `content` / `body` / `message`) |
  | `feishu-json` | Feishu JSON export (list or `items` / `data.items` / `messages`); parses `text` and rich `post`, skips bots |
- **`--text-field <name>`**: Explicitly specify the text field or column name for `jsonl`, `csv`, or `sqlite` inputs (e.g., `--text-field body_text`).
- **5-Step Full Re-Clean & SHA256 Lock**: Every `corpus build` merges stored history (`.corpus_raw.jsonl`) with new records (pass `--replace-history` to start fresh) and runs:
  1. **Target-author import** (strictly filtered by `--author-id` and `sources.yaml`);
  2. **Full re-cleaning**: strips HTML (`<p>`, `<at>`), unresolved `@_user_x` / `@username` handles, and zero-width chars; drops entire lines containing URLs, export parse-failure placeholders, `exclude_message_ids`, `blocked_words`, `blocked_regexes`, or out-of-range lengths;
  3. **Compact deduplication**: assigns deterministic integer IDs `1..N` (ordered by frequency desc, then text) preserving `count`;
  4. **Versioned manifest**: increments `version` and writes `corpus.jsonl` + `manifest.json`;
  5. **Fail-closed SHA256 lock**: writes and immediately verifies `corpus.lock.json` (hashes, counts, authors, chats).

> Updated `blocked_words` or `blocked_regexes` in `sources.yaml`? Re-run `uv run somebody corpus build --data-dir ./data` without `--input` to re-clean all historical records and re-sign the lock.

### Step 3 · (Optional) Build Your Sticker Whitelist

```bash
# Option A: Generate TODO stubs to fill in manually
uv run somebody sticker label --data-dir ./data --images-dir ./my_stickers --stub-only

# Option B: Auto-describe stickers using a vision-capable provider in providers.yaml
uv run somebody sticker label --data-dir ./data --images-dir ./my_stickers --providers ./providers.yaml
```

Scans `.png`, `.jpg`, `.jpeg`, `.gif`, and `.webp` into `E1..En` entries in `data/stickers.yaml`. Before going live, populate each sticker's Feishu key — **both image and native sticker modes are supported**:

```yaml
stickers:
  # Mode 1: Uploaded Feishu image (`img_` prefix -> sent as msg_type="image" under msg_type: auto)
  - id: E1
    image_key: "img_v3_your_uploaded_image_key"
    description: "Orange cat holding iced Americano, caption: Hold on, give me two seconds"

  # Mode 2: Native/custom Feishu sticker (`file_key` -> sent as msg_type="sticker" under msg_type: auto)
  - id: E2
    file_key: "your_feishu_sticker_file_key"
    msg_type: auto
    description: "Frozen hamster staring blankly, caption: Don't even mention this requirement"
```

### Step 4 · Pre-Flight Check, Serve & Monitor

```bash
# 1. Configure credentials and model providers
cp .env.example .env
cp providers.example.yaml providers.yaml
# Edit .env (FEISHU_APP_ID, FEISHU_APP_SECRET, SOMEBODY_ALLOWED_CHAT_IDS, model keys)
# Edit providers.yaml (enable your chosen provider tier(s))

# 2. Full offline pre-flight check (never connects to live IM)
uv run somebody check --data-dir ./data --providers ./providers.yaml

# 3. Launch live Feishu/Lark WebSocket service (single-instance flock + graceful SIGTERM/SIGINT drain)
uv run somebody serve --data-dir ./data --providers ./providers.yaml

# 4. Inspect audit telemetry (trigger mix, p50/p90 latency, provider hit & fallback rate, rank dist)
uv run somebody stats --audit-log ./runtime/audit.jsonl

# 5. Safe restart (runs pytest + somebody check before graceful restart)
./scripts/safe_restart.sh ./data ./providers.yaml
```

---

<a id="feishu-setup"></a>
## 🧩 Feishu / Lark 1-Minute Permission Checklist

In the [Feishu Open Platform](https://open.feishu.cn/) or [Lark Developer Console](https://open.larksuite.com/), create a **Self-Built App** → enable the **Bot** capability → under **Events & Callbacks**, choose **Long Connection (WebSocket)** (no public URL needed), then enable the following events and permissions:

| Capability | Kind | Feishu Event / Permission Scope | Purpose |
| --- | --- | --- | --- |
| Receive messages | Event (WS) | `im.message.receive_v1` | **Required**; delivers all group & DM events over WebSocket |
| Trigger 1: Group `@mention` | Permission | `im:message.group_at_msg:readonly` | Receive group messages that `@mention` the bot |
| Trigger 1: Direct Message | Permission | `im:message.p2p_msg:readonly` | Only needed when `allow_dm: true` (or `SOMEBODY_ALLOW_DM=true`) |
| **Trigger 2 (3-in-a-Row Echo) & Trigger 3 (Hot Reaction)** | **Permission** | **`im:message.group_msg`** | **Receive ALL group messages** (required to observe echoes & register reaction watches) |
| Trigger 3: 30s Reaction Poll | Permission | `im:message.reaction:read` | Polls `message_reaction.list` to count total reactions |
| Trigger 3: Instant Reaction Hook | Event (WS) | `im.message.reaction.created_v1` | Recommended; triggers an immediate count check when someone reacts |
| Reply-Chain Context Traversal | Permission | `im:message:readonly` | Fetches ancestor messages via `message.get` along `parent_id` |
| Multimodal Image Reading | Permission | `im:resource` | Downloads chat & quoted images via `message_resource.get` |
| Send Text & Stickers | Permission | `im:message:send_as_bot` | **Required**; sends/replies with text, images, and stickers as the bot |

> [!IMPORTANT]
> **Top 3 Gotchas for New Deployments:**
> 1. **Missing `im:message.group_msg`**: Without this scope, the bot only sees `@mentions` — **3-in-a-row echo** and **10-reaction proactive replies** will never fire.
> 2. **Unpublished App Version**: Any permission or event subscription change on Feishu/Lark Open Platform **only takes effect after you create and publish a new app version**.
> 3. **Empty Chat Allowlist (Fail-Closed)**: By default an empty allowlist blocks all group chats. Add the bot to your target group(s) and set `SOMEBODY_ALLOWED_CHAT_IDS` in `.env` (or `triggers.mention.allowed_chat_ids` in `persona.yaml`). Setting `FEISHU_BOT_OPEN_ID` is also strongly recommended for exact self-filtering and `@mention` matching.

---

<a id="model-selection"></a>
## 🤖 Model & Subscription Selection Guide

Because `somebody` sends your entire compactly numbered corpus in the static prefix (~10K–100K+ tokens for hundreds to thousands of lines), the best models combine **strong long-context recall + sharp humor/subtext understanding + optional vision**.

All four ready-to-enable templates live in [`providers.example.yaml`](providers.example.yaml) — flip `enabled: true` on any combination to form your ordered fallback chain:

| Option | Provider Config | Speed | Cost | Vision | Prefix Cache | Best For |
| --- | --- | --- | --- | --- | --- | --- |
| **1. Gemini Pro / Flash** | `type: gemini`<br>`mode: api` or `vertex_cli` | Fast–Med<br>(2–8s) | Moderate | Native | Implicit | **Best overall**: 1M+ context, strong subtext & vision; `vertex_cli` auto-falls back to stdin above 96 KiB |
| **2. Claude Sonnet** | `type: anthropic`<br>`enable_prompt_cache: true` | Fast<br>(2–6s) | **~90% input savings on cache hits** | Native | Native `ephemeral` cache | **Nuanced tone & active chats**: static corpus sits in a cached `system` block so repeated group turns stay cheap |
| **3. DeepSeek-V3 / R1** | `type: openai_compat`<br>(also OpenAI / OpenRouter / vLLM) | Fast<br>(V3 ~2–5s) | **Very low** | Text-only (safe image placeholders) | Auto prefix cache | **Sharp Chinese wit on a budget**: gracefully marks images as unreadable placeholders without hallucinating; switch `base_url` for OpenAI `gpt-4.1` or local models |
| **4. Local Subscription CLI** | `type: cli_agent`<br>(e.g. logged-in `claude -p` CLI) | Slower<br>(30–60s) | **$0 extra API bill** (shares coding quota) | `false` default | CLI-dependent | **Zero extra API spend / backup tier**: sandboxed with **fresh empty tempdir per call**, **leading text prefix blocking `/` slash commands**, **instant kill on streamed tool/permission output**, and **per-bucket quota breaker (30m cap + auto-probe)** |
| **5–6. Built-in Model-Free Floor** | `fallback:` built-in | Milliseconds | Free / Offline | No | — | If every model fails, times out, or hits quota cooldown, seamlessly drops to **Tier 5 local CJK unigram/bigram match** → **Tier 6 random unblocked corpus quote** |

Minimal two-tier example (see [`providers.example.yaml`](providers.example.yaml) for all four full templates):

```yaml
providers:
  - name: gemini-api
    type: gemini
    enabled: true
    mode: api
    api_key: "${GEMINI_API_KEY}"
    model: "gemini-2.5-pro"
    supports_vision: true
    timeout_seconds: 35

  - name: claude-cached
    type: anthropic
    enabled: true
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

---

## 📦 Advanced Reference (Expand)

<details>
<summary><b>1. Data Directory Layout (<code>--data-dir</code>)</b></summary>

| File | Purpose | Hand-Edited? |
| --- | --- | --- |
| `persona.yaml` | Persona name, style, selection rules, triggers, chat allowlist, dedup windows, typing cadence, context limits | Yes |
| `sources.yaml` | Author/chat filters, `exclude_message_ids`, `blocked_words`, `blocked_regexes`, length bounds | Yes |
| `stickers.yaml` | Whitelisted stickers (`E1..En`, supports both `image_key` and `file_key`) | Yes (or via `sticker label`) |
| `corpus.jsonl` | Deduplicated compact corpus (`{"id": 1, "text": "...", "count": 2}`) | Generated by `corpus build` |
| `manifest.json` | Version counter, clean-rules version, record count, authors/chats, `corpus_sha256` | Generated by `corpus build` |
| `corpus.lock.json` | Fail-closed startup integrity lock over `corpus.jsonl` and `manifest.json` | Generated by `corpus build` |
| `.corpus_raw.jsonl` | Historical raw import store used to re-clean everything on every rebuild | Internal |
| `.env` (optional) | Data-dir-scoped env vars (loaded before cwd `.env`; shell env vars always win) | Optional |

</details>

<details>
<summary><b>2. <code>persona.yaml</code> Key Settings & Complete CLI Reference</b></summary>

**Key `persona.yaml` defaults:**

| Key | Default | Meaning |
| --- | --- | --- |
| `is_demo` | `false` | When `true`, blocks live `somebody serve` unless `--allow-demo-live` is passed |
| `candidate_weights` | `[6, 3, 1]` | Weighted random sampling across surviving rank 1/2/3 candidates |
| `max_burst` | `3` | Max text messages per burst (1–5, plus up to 1 optional sticker) |
| `triggers.mention.allowed_chat_ids` | `[]` | Fail-closed group allowlist (overridden by `SOMEBODY_ALLOWED_CHAT_IDS`) |
| `triggers.mention.allow_dm` | `false` | Allow 1-on-1 DMs (overridden by `SOMEBODY_ALLOW_DM`) |
| `triggers.echo` | `window_size: 5, threshold: 3` | Echo once when 3 identical human texts appear in the last 5 group messages |
| `triggers.hot_reaction` | `threshold: 10, poll_interval_seconds: 30, zero_stop_minutes: 10, max_watch_minutes: 60` | Proactive reply reaction threshold & polling lifecycle |
| `dedup` | `text_recent_messages: 30, text_recent_days: 7, sticker_recent_messages: 15, sticker_recent_days: 2, avoid_prompt_max_lines: 400` | 4-category per-chat dedup windows & prompt avoid-list cap |
| `context` | `max_reply_depth: 12, cache_ttl_seconds: 300, max_images: 3` | Reply-chain depth limit, message cache TTL, max downloaded images per turn |
| `typing_delay` | `min_seconds: 0.6, max_seconds: 2.8, per_char_seconds: 0.08` | Human typing delay for message 2+ and sticker pause (`0.4s–1.2s`) |

**Complete CLI Reference (verified 1-to-1 with `src/somebody/cli.py`):**

| Command | Purpose |
| --- | --- |
| `somebody --version` | Print installed version |
| `somebody init <dir> [--force]` | Scaffold a new clone data directory |
| `somebody corpus build --data-dir <dir> [--input <path>] [--format auto\|txt\|jsonl\|csv\|sqlite\|feishu-json] [--text-field <name>] [--author-id <id>] [--sources-file <path>] [--replace-history]` | Run the 5-step import → full re-clean → compact dedup → manifest → SHA256 lock pipeline |
| `somebody corpus verify --data-dir <dir>` | Strictly verify `corpus.lock.json`, `manifest.json`, and `corpus.jsonl` offline |
| `somebody sticker label --data-dir <dir> --images-dir <dir> [--providers <path>] [--provider <name>] [--stub-only]` | Scan local sticker images and update `stickers.yaml` via vision model or `--stub-only` |
| `somebody check --data-dir <dir> [--providers <path>] [--audit-log <path>]` | Full offline pre-restart check without connecting to IM |
| `somebody simulate --data-dir <dir> [--providers <path>] [--mock-llm] [--chat-id <id>] [--message <msg>] [--interactive]` | Local sandbox simulation (batch scenarios or `--interactive` REPL) |
| `somebody chat "<msg>" --data-dir <dir> [--providers <path>] [--mock-llm] [--chat-id <id>]` | Single-turn local sandbox test |
| `somebody serve --data-dir <dir> [--providers <path>] [--audit-log <path>] [--lock-file <path>] [--shutdown-timeout <sec>] [--allow-demo-live]` | Run live Feishu/Lark WebSocket bot with `flock` & graceful drain |
| `somebody stats --audit-log <path> [--recent <N>] [--json]` | Aggregate trigger, latency, fallback, filter, and rank metrics from `audit.jsonl` |

> Every `--providers` option also accepts the `--providers-file` alias.

</details>

<details>
<summary><b>3. Production Operations (Docker / systemd / Safe Restart) & Extending IM Platforms</b></summary>

- **Safe Restart Script** (runs `uv run pytest` + `uv run somebody check` first, then restarts via systemd or `SIGTERM` graceful drain):
  ```bash
  ./scripts/safe_restart.sh ./data ./providers.yaml
  ```
- **Docker Compose** ([`Dockerfile`](Dockerfile) & [`docker-compose.yml`](docker-compose.yml); mounts `./data` and `./providers.yaml` read-only with `stop_grace_period: 10m` covering the default `570s` drain):
  ```bash
  docker compose up -d --build
  ```
- **systemd Service** ([`deploy/somebody.service`](deploy/somebody.service), `KillSignal=SIGTERM`, `TimeoutStopSec=600`):
  ```bash
  sudo cp deploy/somebody.service /etc/systemd/system/somebody.service
  sudo systemctl daemon-reload
  sudo systemctl enable --now somebody.service
  ```
- **Extending to Other IM Platforms**: Subclass [`IMAdapter`](src/somebody/adapters/base.py) (`start`, `stop`, `send_text`, `send_sticker`, `get_message`, `count_reactions`, `download_image`) and call `self.assert_text_send_allowed(...)` / `self.assert_sticker_send_allowed(...)` inside outbound methods to inherit the entire trigger, context, prompt, 6-tier fallback, dedup, and burst-delivery engine.

</details>

---

<a id="security"></a>
## 🔒 Security, Data Disclosure & Known Limits

### Built-In Safeguards
- **SHA256 Corpus Lock + Double-Check + Pre-Send Assertion**: Startup fails closed on any corpus/manifest mismatch; model output passes strict ID+text verification (exact adoption, text rescue, bad-line truncation); `IMAdapter` enforces a final provenance assertion before any non-echo text or sticker leaves the process.
- **Demo Safety Lock & Fail-Closed Allowlist**: Demo datasets carry `is_demo: true` and refuse live IM connections; group allowlists default to empty (deny all); self and other bots/apps are always ignored to prevent bot-to-bot loops.
- **Echo `<at>` Block & Sandboxed CLI Agent**: 3-in-a-row echo strictly refuses any message containing Feishu `<at ...>` syntax; `cli_agent` isolates every call in a fresh empty tempdir, prepends a fixed Chinese prefix to neutralize `/` slash commands, kills the subprocess immediately on streamed tool/permission attempts, and enforces per-bucket quota circuit breaking (30-minute cap with auto-probe).
- **Automated Privacy Scanner**: [`scripts/privacy_check.py`](scripts/privacy_check.py) checks for secrets, intranet URLs, non-example emails, and real Feishu IDs on every test run and [GitHub Actions CI](.github/workflows/ci.yml) build.

> [!CAUTION]
> **Honest Data Disclosure**: Whenever an external cloud LLM API or third-party subscription CLI provider is enabled, each reply turn sends your **entire static quote corpus, sticker descriptions, active conversation context (including reply-chain ancestors), and downloaded chat images** to the provider configured in `providers.yaml`.
> Use `sources.yaml` (`author_ids`, `blocked_words`, `blocked_regexes`, `exclude_message_ids`) to scrub private or sensitive lines before building your corpus, and review your provider's data retention terms. If data must never leave your own machine/network, point `openai_compat` at a self-hosted server (vLLM / Ollama) or use local fallback only.

### Known Limits
- **Single-Instance Runtime**: Uses a local `flock` lockfile and in-memory reservation / reaction-watch state (replaying prior sent items from `audit.jsonl` on restart). Horizontal multi-replica deployment is not supported.
- **Proactive Reaction Blind Spots**: High-reaction watching only tracks live human group messages observed while the process is running (no backfill across restarts), stops after 10 minutes at 0 reactions, and caps watching at 60 minutes. Without `im:message.group_msg`, both echo and high-reaction triggers remain inactive.
- **Recommended Corpus Size**: Full-corpus prompting shines around **100–5,000** deduplicated colloquial lines; very large exports should be trimmed via `sources.yaml` filters to keep latency and token cost crisp.
- **Pick-Only Trade-Off**: By design, your clone will not search the web, solve math problems, or compose formal answers outside your real chat history — that is the exact price of never sounding like a generic AI assistant.

---

## 📄 License

Released under the [MIT License](LICENSE). Issues, PRs, and new `IMAdapter` integrations are welcome!
