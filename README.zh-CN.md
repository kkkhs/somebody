<div align="center">

# somebody

基于个人历史语料的群聊回复机器人框架。

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-22C55E)](LICENSE)
[![CI](https://img.shields.io/badge/CI-GitHub%20Actions-2088FF)](.github/workflows/ci.yml)

[English](README.md) | **简体中文**

</div>

---

## 简介

`somebody` 从你导出的个人聊天记录中构建本地 SHA256 锁定语料库，并在群聊中直接从已校验的语料里挑选回复。仓库内置飞书 / Lark WebSocket 长连接适配器、可配置的触发器与按群去重机制、按顺序执行且带离线兜底的模型调用链，以及可扩展至其他聊天平台的 [`IMAdapter`](src/somebody/adapters/base.py) 抽象基类。

![架构总览](docs/assets/architecture.svg)

## 核心功能

- **基于锁定语料选句**：模型候选回复会按编号与原文核对本地语料库（`corpus.jsonl`），非复读消息发出前在 `IMAdapter` 边界再次校验原文出处与表情包白名单。
- **代码与数据隔离**：人设配置、过滤规则、表情包与语料均独立存放在 `--data-dir`；标记 `is_demo: true` 的示例数据默认禁止接入真实 IM，除非显式传入 `--allow-demo-live`。
- **可配置触发器与保护机制**：支持 `@` 提及 / 私聊（群白名单默认 fail-closed）、群内连续相同文本复读（拦截 `<at ...>` 标签）、高互动消息触发，以及按群去重冷却和分条发送间隔控制。
- **多格式语料导入与清洗**：支持 `txt`、`jsonl`、`csv`、只读 `sqlite` 与 `feishu-json`（支持 `--text-field`），按 `sources.yaml` 清洗过滤并生成 `corpus.lock.json` 校验锁。
- **多模型接口与离线兜底**：按顺序调用 `openai_compat`、`gemini`、`anthropic`、`cli_agent`，内置额度熔断冷却与本地词面匹配 / 随机语料兜底。
- **飞书 / Lark 长连接与可扩展适配**：使用官方 WebSocket 长连接 SDK（无需公网 Webhook），并可通过继承 [`IMAdapter`](src/somebody/adapters/base.py) 接入其他 IM 平台。

## 工作流程

![消息处理流程](docs/assets/pipeline.svg)

1. **独立数据目录**：个人数据与配置（`persona.yaml`、`sources.yaml`、`stickers.yaml`、`corpus.jsonl`、`manifest.json`、`corpus.lock.json`）集中在 `--data-dir`，启动时校验 SHA256 锁文件。
2. **发送前校验**：模型输出的候选经编号与原文核对、按群去重过滤及抽样后，发送前由 `IMAdapter` 再次校验文本归属锁定语料、表情包在白名单中。
3. **内置离线兜底**：当所有已启用的模型接口超时、报错或进入额度冷却时，自动退回到本地词面匹配，再退回到未命中的可用语料条目。

## 快速开始

环境要求：**Python 3.11+** 与 [`uv`](https://docs.astral.sh/uv/)。

### 本地 Demo 沙箱

无需飞书凭证或模型 API Key，可直接运行内置的虚构示例目录 `examples/demo-data`：

```bash
uv sync
uv run somebody check --data-dir examples/demo-data
uv run somebody simulate --data-dir examples/demo-data --mock-llm
```

也可以进行单句测试或进入交互模式：

```bash
uv run somebody chat "今天中午吃啥呀？" --data-dir examples/demo-data --mock-llm
uv run somebody simulate --data-dir examples/demo-data --mock-llm --interactive
```

[`examples/demo-data/persona.yaml`](examples/demo-data/persona.yaml) 中设置了 `is_demo: true`，直接运行 `somebody serve` 会拒绝连接真实飞书 / Lark，避免误将示例数据接入生产群（仅传入 `--allow-demo-live` 时放行）。

### 导入自有语料

1. **初始化数据目录**（生成 `persona.yaml`、`stickers.yaml`、`sources.yaml`、`providers.example.yaml`、`.env.example`）：

   ```bash
   uv run somebody init ./data
   ```

2. **导入历史记录并校验语料锁**：

   ```bash
   uv run somebody corpus build \
     --data-dir ./data \
     --input ./messages.jsonl \
     --format auto \
     --author-id your_author_id
   uv run somebody corpus verify --data-dir ./data
   ```

   `--format` 支持 `auto`、`txt`、`jsonl`、`csv`、`sqlite`（只读）和 `feishu-json`；当 `jsonl`、`csv` 或 `sqlite` 使用自定义文本列时可通过 `--text-field <列名>` 指定。修改 `sources.yaml` 中的过滤规则后，不传 `--input` 直接重跑 `somebody corpus build --data-dir ./data` 即可基于历史原始记录重建（传 `--replace-history` 可清空历史重写）。

3. **（可选）生成表情包白名单**（扫描 `.png`、`.jpg`、`.jpeg`、`.gif`、`.webp` 写入 `data/stickers.yaml`）：

   ```bash
   uv run somebody sticker label --data-dir ./data --images-dir ./stickers --stub-only
   # 或使用已启用的视觉模型自动填写描述：
   uv run somebody sticker label --data-dir ./data --images-dir ./stickers --providers ./providers.yaml
   ```

   上线前在 `stickers.yaml` 中填入飞书图片 `image_key`（`img_` 开头）或原生表情包 `file_key`（`msg_type: auto` 自动识别两种发送方式）。

4. **配置环境变量、检查并启动**：

   ```bash
   cp .env.example .env
   cp providers.example.yaml providers.yaml
   uv run somebody check --data-dir ./data --providers ./providers.yaml
   uv run somebody serve --data-dir ./data --providers ./providers.yaml
   ```

## 飞书 / Lark 应用配置

在 [飞书开放平台](https://open.feishu.cn/) 或 [Lark 开发者后台](https://open.larksuite.com/) 创建 **企业自建应用**，开启 **机器人** 能力，在 **事件与回调** 中选择 **使用长连接接收事件（WebSocket）**，并按需开通以下事件与权限：

| 功能 | 类型 | 事件 / 权限码 | 说明 |
| --- | --- | --- | --- |
| 接收消息 | 事件（长连接） | `im.message.receive_v1` | 必开；接收群聊与单聊消息事件 |
| 群内 `@` 提及 | 权限 | `im:message.group_at_msg:readonly` | 接收群聊中 `@` 机器人的消息 |
| 单聊消息 | 权限 | `im:message.p2p_msg:readonly` | 仅在开启 `allow_dm: true` 时需要 |
| 复读与高互动触发 | 权限 | `im:message.group_msg` | 接收群内全部消息（非 `@` 消息） |
| 表情回应查询 | 权限 | `im:message.reaction:read` | 通过 `message_reaction.list` 查询消息表情数 |
| 即时表情回应事件 | 事件（长连接） | `im.message.reaction.created_v1` | 可选；收到新表情回应时立即检查计数 |
| 引用链上下文 | 权限 | `im:message:readonly` | 沿 `parent_id` 获取历史引用消息 |
| 聊天图片读取 | 权限 | `im:resource` | 下载上下文中的聊天图片 |
| 发送回复 | 权限 | `im:message:send_as_bot` | 必开；以机器人身份发送文字、图片与表情包 |

- 复读和高互动触发需要开通 `im:message.group_msg`，否则机器人只能收到 `@` 提及消息。
- 飞书开放平台中新增或修改权限与事件订阅后，需要创建并发布新版本才会生效。
- 群白名单默认为空（拒绝所有群）；请在 `.env` 中设置 `SOMEBODY_ALLOWED_CHAT_IDS`（或在 `persona.yaml` 配置 `triggers.mention.allowed_chat_ids`），同时建议配置 `FEISHU_BOT_OPEN_ID` 用于精确识别 `@` 与过滤自身消息。

## 模型配置

模型按 `providers.yaml` 中的顺序依次调用，完整模板见 [`providers.example.yaml`](providers.example.yaml)，环境变量模板见 [`.env.example`](.env.example)。

| 类型 | 模式 / 端点 | 视觉支持 | 说明 |
| --- | --- | --- | --- |
| `openai_compat` | OpenAI、DeepSeek、OpenRouter、vLLM、Ollama | 可配置 | 通过 `base_url`、`api_key`、`model`、`supports_vision` 配置 |
| `gemini` | `mode: api` 或 `mode: vertex_cli` | 支持 | REST API 或本地 `vertex-gemini` 封装（超过 96 KiB 自动改走 stdin） |
| `anthropic` | Anthropic Messages API | 支持 | 可开启 `enable_prompt_cache: true` 缓存静态语料 system 块 |
| `cli_agent` | 本地 CLI 子进程（如 `claude -p`） | 默认 `false` | 独立空临时目录运行，带额度冷却与工具调用输出终止保护 |
| `fallback` | 内置离线兜底 | 不支持 | 本地 CJK 词面重合匹配，随后退回到未命中的可用语料条目 |

精简配置示例（完整选项见 [`providers.example.yaml`](providers.example.yaml)）：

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

## CLI 与部署

### CLI 速查

与 [`src/somebody/cli.py`](src/somebody/cli.py) 一致（`--providers` 均支持别名 `--providers-file`，`somebody --version` 查看版本）：

| 命令 | 说明 |
| --- | --- |
| `somebody init <dir> [--force]` | 在指定目录生成起步配置模板 |
| `somebody corpus build --data-dir <dir> [--input <path>] [--format auto\|txt\|jsonl\|csv\|sqlite\|feishu-json] [--text-field <name>] [--author-id <id>] [--sources-file <path>] [--replace-history]` | 导入、清洗、去重并生成 SHA256 语料锁 |
| `somebody corpus verify --data-dir <dir>` | 离线校验 `corpus.lock.json`、`manifest.json` 与 `corpus.jsonl` |
| `somebody sticker label --data-dir <dir> --images-dir <dir> [--providers <path>] [--provider <name>] [--stub-only]` | 扫描本地图片并更新 `stickers.yaml` |
| `somebody check --data-dir <dir> [--providers <path>] [--audit-log <path>]` | 离线检查配置、语料锁、表情包与引擎加载 |
| `somebody simulate --data-dir <dir> [--providers <path>] [--mock-llm] [--chat-id <id>] [--message <msg>] [--interactive]` | 运行本地沙箱模拟或交互式 REPL |
| `somebody chat "<msg>" --data-dir <dir> [--providers <path>] [--mock-llm] [--chat-id <id>]` | 执行单轮本地测试 |
| `somebody serve --data-dir <dir> [--providers <path>] [--audit-log <path>] [--lock-file <path>] [--shutdown-timeout <sec>] [--allow-demo-live]` | 启动飞书 / Lark WebSocket 服务 |
| `somebody stats --audit-log <path> [--recent <N>] [--json]` | 汇总 `audit.jsonl` 中的触发、延迟与模型命中统计 |

### `persona.yaml` 常用默认参数

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `max_burst` / `candidate_weights` | `3` / `[6, 3, 1]` | 单次最大发送条数与候选位次加权抽样权重 |
| `triggers.mention` | `allowed_chat_ids: []`, `allow_dm: false` | 群白名单与私聊开关（可由 `SOMEBODY_ALLOWED_CHAT_IDS` / `SOMEBODY_ALLOW_DM` 覆盖） |
| `triggers.echo` | `window_size: 5`, `threshold: 3` | 群聊复读观察窗口与相同消息阈值 |
| `triggers.hot_reaction` | `threshold: 10`, `poll_interval_seconds: 30`, `zero_stop_minutes: 10`, `max_watch_minutes: 60` | 高互动回复的表情数阈值与监听时长 |
| `dedup` | `text_recent_messages: 30`, `text_recent_days: 7`, `sticker_recent_messages: 15`, `sticker_recent_days: 2` | 按群文本与表情包去重冷却窗口 |
| `context` / `typing_delay` | `max_reply_depth: 12`, `max_images: 3`, `0.6s–2.8s` | 引用链回溯深度、图片上限与分条发送间隔 |

### 部署与扩展

- **Docker Compose**：使用 [`Dockerfile`](Dockerfile) 与 [`docker-compose.yml`](docker-compose.yml) 运行 `docker compose up -d --build`（只读挂载 `./data` 与 `./providers.yaml`，`stop_grace_period: 10m`）。
- **systemd**：复制 [`deploy/somebody.service`](deploy/somebody.service) 到 `/etc/systemd/system/somebody.service`，按实际路径调整后执行 `systemctl enable --now somebody.service`（`KillSignal=SIGTERM`，`TimeoutStopSec=600`）。
- **安全重启脚本**：`./scripts/safe_restart.sh ./data ./providers.yaml` 会先执行 `uv run pytest` 和 `uv run somebody check`，全部通过后再通过 systemd 或 `SIGTERM` 重启。
- **自定义 IM 适配器**：继承 [`IMAdapter`](src/somebody/adapters/base.py) 实现 `start`、`stop`、`send_text`、`send_sticker`、`get_message`、`count_reactions`、`download_image`，并在发送方法中调用 `assert_text_send_allowed` 与 `assert_sticker_send_allowed`。

## 数据与说明

- **外部数据流向**：启用云端模型 API 或第三方 CLI Provider 时，每次触发回复都会将语料库、表情包描述、当前对话上下文（含回溯引用消息）及下载的图片发送至 `providers.yaml` 中配置的模型服务商。构建语料前请通过 `sources.yaml`（`author_ids`、`blocked_words`、`blocked_regexes`、`exclude_message_ids`）过滤敏感内容；若不希望数据离开本地网络，可将 `openai_compat` 指向自托管服务（如 vLLM、Ollama）或仅使用离线兜底。
- **单实例运行**：`somebody serve` 使用本地 `flock` 锁文件（`./runtime/somebody.lock`）以及进程内并发占位和高互动监听状态（重启时从 `audit.jsonl` 恢复近期去重记录），不支持多副本水平扩展。
- **仓库隐私检查**：内置 [`scripts/privacy_check.py`](scripts/privacy_check.py)（并在 [CI](.github/workflows/ci.yml) 中运行），用于检查密钥、内网地址、非示例邮箱与真实飞书 ID。
- **许可证**：基于 [MIT License](LICENSE) 开源。
