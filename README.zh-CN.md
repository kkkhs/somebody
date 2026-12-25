<div align="center">

# somebody

### 只挑不写：一个只说你本人原话的开源群聊分身框架

*Pick-Only, Never Write: An open-source group-chat clone that only speaks in your real quotes.*

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-22C55E)](LICENSE)
[![CI](https://img.shields.io/badge/CI-GitHub%20Actions-2088FF?logo=githubactions&logoColor=white)](.github/workflows/ci.yml)
[![Pick-Only](https://img.shields.io/badge/mode-Pick--Only%20%7C%20Never%20Write-F59E0B)](#why-pick-only)

[English](README.md) · **简体中文**

[效果展示](#preview) · [为什么只挑不写](#why-pick-only) · [架构全貌](#architecture) · [5 分钟试玩](#quick-start) · [接入自有语料](#bring-your-own-clone) · [飞书配置](#feishu-setup) · [模型选型](#model-selection) · [安全与边界](#security)

</div>

---

<a id="preview"></a>
## 💬 5 秒看懂有多像本人

用仓库内置 100% 虚构示例分身 **阿码**（见 [`examples/demo-data/`](examples/demo-data/)）演示一个日常群聊瞬间：

> **群友**：`@阿码` PM 刚拍板：加个小按钮，两行代码搞定，今晚顺手发版！
>
> **阿码** *(引用回复 · 语料 `#80`)*：需求说很简单的时候，通常都不太简单
>
> *(停顿 1.3s 模拟打字……)*
>
> **阿码** *(语料 `#53`)*：我已经把锅提前刷干净了
>
> *(停顿 0.8s……)*
>
> **阿码** *(表情包 `E8`)*：🖼️ *仓鼠呆坐原地石化，配文：这个需求先别提*

注意看最神奇的一点：**群友这句话和 `#80`、`#53` 连一个重合的字都没有。**

- 传统提示词模仿 Bot 会忍不住回复：“*哈哈，PM 总是说很简单！建议先评估一下改动范围和测试时间哦～*”——AI 味瞬间穿帮。
- 传统 RAG Top-K 检索因为字面/向量召回不到“没有共同词”的神补刀，往往只能捞出带“代码”“发版”的干巴句子。
- **`somebody` 跳过词面初筛，把整份紧凑编号的个人原话库直接塞进长上下文模型**：让模型听懂潜台词，从你本人真实说过的话里挑出 2 句神补刀 + 1 张白名单表情包，经 **SHA256 语料锁** 核验后按真人打字节奏连发。

除此之外，它还原生支持群聊里的另两种“活人感”互动：**群里连续 3 条相同文本自动跟风复读**（硬拦 `<at>` 注入），以及**真人群消息满 10 赞主动插嘴补刀**。

---

<a id="why-pick-only"></a>
## 🎯 为什么是「全量直塞 + 只挑不写」？

| 维度 | 传统提示词模仿 Bot | RAG Top-K 检索 Bot | `somebody`（全量直塞 + 只挑不写） |
| --- | --- | --- | --- |
| **像不像本人** | 容易“AI 味溢出”、端着说话、莫名其妙说教 | 取决于召回片段，拼装出来常有割裂感 | **100% 本人真实原话**，连标点和口癖都原汁原味 |
| **无字面重合接梗** | 能理解语境，但会自己造假话 | **短板明显**：没重合关键词/近义词就捞不到神句 | **直接全局翻牌**：跨话题、反讽、潜台词也能精准接住 |
| **编造 / 越界风险** | 高（可能替你答应排期、乱编事实） | 中（生成阶段仍会改写或幻觉） | **工程级硬锁死**：候选双核对 + 发送前 SHA256 语料锁，绝不造新句 |
| **连发节奏与表情包** | 通常一大段文字一次吐完 | 仍以单段生成为主 | 原生 **1～3 句打字节奏连发 + 表情包白名单联动** + 话题保序 |
| **防复读与新鲜感** | 靠 Prompt 口头约束，经常反复刷同一句 | 缺乏跨轮次按群避重 | **4 类按群避重**（触发句/7 天文字/2 天表情/并发占位）+ **6:3:1 加权抽样** |
| **长上下文成本** | 短输入 | 短输入（但多一套向量库运维） | 零向量库运维；静态语料前置**最大化命中前缀缓存（如 Claude 省 ~90%）** |

---

<a id="architecture"></a>
## 🏗️ 一眼看懂全链路架构

原生适配**飞书 / Lark 官方 WebSocket 长连接**（无需公网域名或内网穿透），并通过抽象 [`IMAdapter`](src/somebody/adapters/base.py) 方便扩展到企微、钉钉、Telegram、Discord 等平台。

```mermaid
flowchart TD
    WS["飞书 WebSocket 长连接双线程：接收线程毫秒 ACK -> 异步工作事件循环"] --> T1["触发 1：群内 @ / 私聊（fail-closed 白名单 · 过滤机器人与非文本）"]
    WS --> T2["触发 2：群聊三连复读（5 条窗 3 相同 · 同波去重 · 硬拦 at 标签注入）"]
    WS --> T3["触发 3：高赞主动回复（30s 轮询 · 10m 零赞止盯 · 60m 上限 · 即时反应）"]

    T1 --> CTX["ContextBuilder：parent_id 引用链回溯 + TTL 缓存 + 说话人标签 + 多模态看图"]
    T3 --> CTX
    CTX --> PRM["PromptBuilder：静态前置（三军规 + 人设 + 全量短编号语料 + 表情包）+ 动态避重与上下文"]
    PRM --> CHAIN["6 级可插拔兜底链：OpenAI 兼容 / Gemini / Anthropic / 沙箱 CLI -> 本地词面 -> 随机原句"]
    CHAIN --> PARSE["CandidateParser：编号 + 原文双核对 -> 采用精确原句 / 错位救回 / 坏行截断"]
    PARSE --> DEDUP["DedupManager + WeightedSampler：4 类按群避重 + 全局并发占位锁 + 前缀救回 + 6:3:1 抽样"]
    DEDUP --> SEND["HumanPacedSender：按群串行锁 + 真人打字节奏 1-3 条连发 + 表情包停顿 + 话题保序"]
    T2 -->|"绕过模型，仅允许安全复读"| SEND
    SEND --> LOCK["IMAdapter 最终防线：发送前 SHA256 语料锁 & 表情包白名单强校验 -> 发送 + audit.jsonl"]
```

---

<a id="quick-start"></a>
## ⚡ 5 分钟零配置体验（Demo 沙箱）

无需飞书应用、无需模型 API Key，本地只要有 **Python >= 3.11** 和 [`uv`](https://docs.astral.sh/uv/) 就能立即试玩内置虚构分身 **阿码**（80 条虚构语料 + 8 张虚构表情包）：

```bash
# 1. 安装依赖
uv sync

# 2. 对内置虚构示例数据执行完整离线预检（配置、SHA256 语料锁、引擎加载）
uv run somebody check --data-dir examples/demo-data

# 3. 跑一轮多场景沙箱模拟（展示 Prompt token 估算、3 组候选双核对、避重过滤与连发）
uv run somebody simulate --data-dir examples/demo-data --mock-llm

# 4. 自己发一句试试看（也可以给 simulate 加上 --interactive 进入交互对话模式）
uv run somebody chat "今天中午吃啥呀？" --data-dir examples/demo-data --mock-llm
```

> [!NOTE]
> **内置 Demo 安全锁（`is_demo: true`）**：[`examples/demo-data/persona.yaml`](examples/demo-data/persona.yaml) 带有 `is_demo: true` 标记。即使配置了飞书密钥，直接对示例目录运行 `somebody serve` 也会 **fail-closed 拒绝连线**，防止不小心把虚构演示数据放到真实群里（仅在显式传入 `--allow-demo-live` 时放行）。

---

<a id="bring-your-own-clone"></a>
## 🚀 接入你自己的分身（4 步上线）

代码与数据完全物理隔离——你的全部语料、人设、屏蔽词与表情包都只留在独立的 `--data-dir` 目录里，`src/somebody/` 中零硬编码数据。

### Step 1 · 初始化个人数据目录

```bash
uv run somebody init ./data
```

会在 `./data` 下生成 `persona.yaml`、`stickers.yaml`、`sources.yaml`、`providers.example.yaml`、`.env.example` 五份起步模板（已存在的文件默认跳过，加 `--force` 覆盖）。按需编辑 `persona.yaml` 填写分身名称、风格与选句细则。

### Step 2 · 导入历史语料并构建 SHA256 语料锁

```bash
# 导入个人发言（自动识别格式；多作者导出文件务必通过 --author-id 仅保留本人发言）
uv run somebody corpus build \
  --data-dir ./data \
  --input ./my_messages.jsonl \
  --format auto \
  --author-id your_author_id

# 离线核验 corpus.lock.json 与 manifest.json 完整性
uv run somebody corpus verify --data-dir ./data
```

- **支持的 5 种输入格式**（`--format` 支持 `auto` 自动探测）：
  | 格式 | 说明 |
  | --- | --- |
  | `txt` | 每行一条发言（搭配 `--author-id` 可归属默认作者） |
  | `jsonl` | 每行一个 JSON 对象，默认读取 `text` / `reply` / `content` / `message` 字段 |
  | `csv` | 带表头 CSV，默认读取 `text` / `reply` / `content` / `message` 列 |
  | `sqlite` | **只读模式**打开，自动读取 `messages` 或 `utterances` 表（默认读 `text` / `reply` / `content` / `body` / `message` 列） |
  | `feishu-json` | 飞书导出 JSON（支持列表或 `items` / `data.items` / `messages` 包装，自动解析 `text` 与富文本 `post`，自动跳过非人类发送者） |
- **`--text-field <列名>`**：当 `jsonl`、`csv` 或 `sqlite` 使用自定义文本字段名时显式指定（例如 `--text-field body_text`）。
- **5 步全量重洗与 SHA256 锁**：每次执行 `corpus build` 都会合并「历史原始记录 `.corpus_raw.jsonl` + 新导入记录」（传 `--replace-history` 可清空历史重写）并执行全量重洗：
  1. **严格按作者导入**（配合 `sources.yaml` 的 `author_ids` / `chat_ids` 过滤）；
  2. **全量重洗**：剥离 `<p>`/`<at>` 等 HTML 痕迹、未解析 `@_user_x` / `@用户名` 与零宽字符；整条剔除含 URL、解析失败占位符、`exclude_message_ids`、`blocked_words`、`blocked_regexes` 及长度越界句子；
  3. **紧凑短编号去重**：按频次降序 + 文本字典序确定性分配短编号 `1..N`（保留 `count`）；
  4. **版本化输出**：递增 `version` 写入 `corpus.jsonl` 与 `manifest.json`；
  5. **生成并强校验 `corpus.lock.json`**：锁定文件 SHA256、条数、作者与群 ID，启动时任何字节篡改均 fail-closed 拒绝运行。

> 修改了 `sources.yaml` 里的屏蔽词后，不传 `--input` 直接重跑 `uv run somebody corpus build --data-dir ./data` 即可对全部历史语料重新清洗并重签锁。

### Step 3 · （可选）配置表情包白名单

```bash
# 方式 A：先生成 TODO 占位模板，再手工补充描述
uv run somebody sticker label --data-dir ./data --images-dir ./my_stickers --stub-only

# 方式 B：调用 providers.yaml 中支持看图的模型自动生成中文画面与情绪描述
uv run somebody sticker label --data-dir ./data --images-dir ./my_stickers --providers ./providers.yaml
```

扫描支持 `.png` / `.jpg` / `.jpeg` / `.gif` / `.webp`，自动编号为 `E1..En` 写入 `data/stickers.yaml`。上线前请为每张表情包填好飞书 key，**原生双模式兼容**：

```yaml
stickers:
  # 模式 1：上传到飞书的图片资源（img_ 开头，msg_type=auto 时自动以 image 发送）
  - id: E1
    image_key: "img_v3_your_uploaded_image_key"
    description: "橘猫捧着冰美式发呆，配文：先别急，让我缓两秒"

  # 模式 2：飞书原生/自定义表情包 file_key（自动以 sticker 发送；也可显式写 msg_type: sticker）
  - id: E2
    file_key: "your_feishu_sticker_file_key"
    msg_type: auto
    description: "仓鼠呆坐原地石化，配文：这个需求先别提"
```

### Step 4 · 预检、启动服务与日常观测

```bash
# 1. 准备密钥与模型配置
cp .env.example .env
cp providers.example.yaml providers.yaml
# 编辑 .env（填入 FEISHU_APP_ID / FEISHU_APP_SECRET / SOMEBODY_ALLOWED_CHAT_IDS 与模型 Key）
# 编辑 providers.yaml（开启你选用的模型方案）

# 2. 启动前离线全检（不连真实飞书）
uv run somebody check --data-dir ./data --providers ./providers.yaml

# 3. 启动飞书长连接服务（自动带 flock 单实例锁与 SIGTERM/SIGINT 优雅排空）
uv run somebody serve --data-dir ./data --providers ./providers.yaml

# 4. 查看运行审计指标（触发分布、p50/p90 延迟、模型命中率、降级率、名次分布）
uv run somebody stats --audit-log ./runtime/audit.jsonl

# 5. 安全重启（先跑 pytest + somebody check 全部通过后再优雅重启）
./scripts/safe_restart.sh ./data ./providers.yaml
```

---

<a id="feishu-setup"></a>
## 🧩 飞书开放平台 1 分钟权限与事件清单

在 [飞书开放平台](https://open.feishu.cn/) 创建 **企业自建应用** → 在「添加应用能力」中开启 **机器人** → 在「事件与回调 → 事件配置」中选择 **使用长连接接收事件**（无需公网 IP 或 Webhook 域名），然后按需勾选以下事件与权限：

| 功能能力 | 类型 | 飞书事件 / 权限码 | 说明 |
| --- | --- | --- | --- |
| 接收消息总入口 | 事件（长连接） | `im.message.receive_v1` | **必开**；所有群聊与私聊消息均通过此长连接事件投递 |
| 触发 1：群内 `@` 机器人 | 权限 | `im:message.group_at_msg:readonly` | 接收群聊中 `@` 机器人的消息 |
| 触发 1：单聊 / 私聊 | 权限 | `im:message.p2p_msg:readonly` | 仅在开启 `allow_dm: true`（或 `SOMEBODY_ALLOW_DM=true`）时需要 |
| **触发 2（三连复读）& 触发 3（高赞主动插嘴）** | **权限** | **`im:message.group_msg`** | **获取群组中所有消息**（非 `@` 消息也必须收到才能统计复读与盯赞） |
| 触发 3：30s 轮询表情回应数 | 权限 | `im:message.reaction:read` | 定时轮询 `message_reaction.list` 获取消息总点赞/表情数 |
| 触发 3：即时表情回应推送 | 事件（长连接） | `im.message.reaction.created_v1` | 推荐订阅；有人点表情时立即触发一次即时检查，减少轮询等待 |
| 引用链上下文回溯 | 权限 | `im:message:readonly` | 沿 `parent_id` 调用 `message.get` 回溯历史引用链 |
| 多模态看图 | 权限 | `im:resource` | 调用 `message_resource.get` 下载群聊与引用链中的图片 |
| 发送文字与表情包 | 权限 | `im:message:send_as_bot` | **必开**；以机器人身份发送/引用回复文字、图片与表情包 |

> [!IMPORTANT]
> **新手最常踩的 3 个坑：**
> 1. **没开 `im:message.group_msg`**：只开了 `group_at_msg:readonly` 时，机器人只能收到 `@` 它的消息，**三连复读**和**满 10 赞主动插嘴**永远不会触发！
> 2. **改完权限/事件没发版**：飞书开放平台每次调整权限或事件订阅后，必须到「版本管理与发布」**创建版本并发布上线**才会真正生效。
> 3. **忘了加群白名单**：出于安全默认 **fail-closed（空白名单 = 拒绝所有群）**，启动前务必把机器人拉进目标群并在 `.env` 的 `SOMEBODY_ALLOWED_CHAT_IDS`（或 `persona.yaml` 的 `triggers.mention.allowed_chat_ids`）填入群 `chat_id`；同时建议填写 `FEISHU_BOT_OPEN_ID` 确保精准识别 `@` 与过滤自身消息。

---

<a id="model-selection"></a>
## 🤖 模型选型与订阅接入指南

因为 `somebody` 采用「**静态前置全量直塞**」，每次请求都会带入你的完整去重短编号语料库（几百～数千句约 10K～100K+ tokens）。因此理想模型需要兼顾：**长上下文不丢细节 + 懂中文接梗与潜台词 + （可选）多模态看图**。

完整的 4 套即改即用配置已内置在 [`providers.example.yaml`](providers.example.yaml)，按需把对应条目的 `enabled` 改为 `true` 即可按优先级串联兜底：

| 方案 | 接入方式 | 响应速度 | 使用成本 | 看图 | 前缀缓存 | 适用人群与特点 |
| --- | --- | --- | --- | --- | --- | --- |
| **1. Gemini Pro / Flash** | `type: gemini`<br>`mode: api` 或 `vertex_cli` | 快～中<br>（2–8s） | 中等 | 原生看图 | 平台隐式缓存 | **综合首选**：百万级上下文、接梗稳、看图强；`vertex_cli` 超过 96 KiB 自动降级 stdin 防参数超长 |
| **2. Claude Sonnet** | `type: anthropic`<br>`enable_prompt_cache: true` | 快<br>（2–6s） | **命中缓存省 ~90%** | 原生看图 | 原生 `ephemeral` 前缀缓存 | **细腻接梗 + 高频省钱**：静态语料放 `system` 块自动打 `cache_control`，热群高频触发成本大降 |
| **3. DeepSeek-V3 / R1** | `type: openai_compat`<br>（亦兼容 OpenAI / OpenRouter / vLLM） | 快<br>（V3 约 2–5s） | **极低** | 文本模型不看图（自动标占位） | 平台自动前缀缓存 | **中文网感强 + 极致性价比**：不懂图的场景自动标注 `【图片（无法查看）】` 绝不瞎编；换 `base_url` 即可无缝切 OpenAI `gpt-4.1` 或本地模型 |
| **4. 本地订阅 CLI** | `type: cli_agent`<br>（如已登录 `claude -p` 等 Coding Agent CLI） | 较慢<br>（30–60s） | **零额外 API 账单**（共用编码订阅额度） | 默认 `false` | 视 CLI 而定 | **轻度尝鲜 / 备用兜底**：内置 4 重隔离——**空临时目录执行并自动清理**、**中文首行前缀防 `/` 斜杠命令**、**流式检测到工具调用/权限申请立即 `kill`**、**按 `quota_bucket` 熔断（上限 30 分钟）并自动探活恢复** |
| **5–6. 内置零模型保底** | `fallback:` 内置启用 | 毫秒级 | 免费 / 离线 | 无 | — | 前面所有模型超时、报错或额度熔断时，自动降级至 **第 5 级本地 CJK 单/双字词面重合匹配** → **第 6 级随机干净原句**，依然严守语料锁 |

快速组合示例（主模型 Gemini API + 备用 Claude 缓存 + 免费本地兜底，完整 4 套模板见 [`providers.example.yaml`](providers.example.yaml)）：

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

## 📦 进阶参考（点击展开）

<details>
<summary><b>1. 数据目录文件说明（<code>--data-dir</code>）</b></summary>

| 文件 | 作用 | 是否手动编辑 |
| --- | --- | --- |
| `persona.yaml` | 分身名称、风格、选句细则、三大触发开关、群白名单、避重窗口、打字延迟与上下文参数 | 是 |
| `sources.yaml` | 作者/群过滤、`exclude_message_ids`、`blocked_words`、`blocked_regexes`、句长上下限 | 是 |
| `stickers.yaml` | 表情包白名单（`E1..En`，支持 `image_key` 与 `file_key` 双模式） | 是（可由 `sticker label` 生成） |
| `corpus.jsonl` | 清洗去重后的紧凑短编号语料（`{"id": 1, "text": "...", "count": 2}`） | 否（由 `corpus build` 生成） |
| `manifest.json` | 语料版本号、清洗规则版本、条数、作者/群列表与 `corpus_sha256` | 否（由 `corpus build` 生成） |
| `corpus.lock.json` | 启动期 fail-closed 强校验锁（锁定 `corpus.jsonl` 与 `manifest.json` SHA256） | 否（由 `corpus build` 生成） |
| `.corpus_raw.jsonl` | 历史原始导入记录缓存，供后续每次 `corpus build` 执行全量重洗 | 否（内部状态文件） |
| `.env`（可选） | 数据目录专属环境变量（优先级高于当前工作目录 `.env`，低于系统环境变量） | 可选 |

</details>

<details>
<summary><b>2. <code>persona.yaml</code> 关键参数与完整 CLI 命令速查</b></summary>

**`persona.yaml` 常用配置项与默认值：**

| 配置路径 | 默认值 | 说明 |
| --- | --- | --- |
| `is_demo` | `false` | `true` 时阻止 `somebody serve` 连接真实飞书（除非传 `--allow-demo-live`） |
| `candidate_weights` | `[6, 3, 1]` | 3 组存活候选的加权随机抽样权重 |
| `max_burst` | `3` | 单次连发最大文字条数（1～5，另最多附加 1 张表情包） |
| `triggers.mention.allowed_chat_ids` | `[]` | fail-closed 群白名单（也可被 `SOMEBODY_ALLOWED_CHAT_IDS` 覆盖） |
| `triggers.mention.allow_dm` | `false` | 是否响应私聊（也可被 `SOMEBODY_ALLOW_DM` 覆盖） |
| `triggers.echo` | `window_size: 5, threshold: 3` | 最近 5 条真人文本内出现 3 条相同文本即安全复读 |
| `triggers.hot_reaction` | `threshold: 10, poll_interval_seconds: 30, zero_stop_minutes: 10, max_watch_minutes: 60` | 高赞主动插嘴阈值与轮询生命周期 |
| `dedup` | `text_recent_messages: 30, text_recent_days: 7, sticker_recent_messages: 15, sticker_recent_days: 2, avoid_prompt_max_lines: 400` | 4 类按群避重窗口与注入 Prompt 的避重条数上限 |
| `context` | `max_reply_depth: 12, cache_ttl_seconds: 300, max_images: 3` | 引用链回溯深度、内存缓存 TTL 与单次最多下载图片数 |
| `typing_delay` | `min_seconds: 0.6, max_seconds: 2.8, per_char_seconds: 0.08` | 连发第 2 条起的打字停顿与表情包停顿（`0.4s–1.2s`） |

**完整 CLI 命令一览（与 `src/somebody/cli.py` 严格对齐）：**

| 命令 | 说明 |
| --- | --- |
| `somebody --version` | 查看当前版本号 |
| `somebody init <dir> [--force]` | 初始化个人分身数据目录模板 |
| `somebody corpus build --data-dir <dir> [--input <path>] [--format auto\|txt\|jsonl\|csv\|sqlite\|feishu-json] [--text-field <name>] [--author-id <id>] [--sources-file <path>] [--replace-history]` | 执行 5 步语料导入、全量重洗、短编号去重与 SHA256 上锁 |
| `somebody corpus verify --data-dir <dir>` | 离线严格校验 `corpus.lock.json`、`manifest.json` 与 `corpus.jsonl` |
| `somebody sticker label --data-dir <dir> --images-dir <dir> [--providers <path>] [--provider <name>] [--stub-only]` | 扫描本地表情包目录，通过视觉模型或占位模式更新 `stickers.yaml` |
| `somebody check --data-dir <dir> [--providers <path>] [--audit-log <path>]` | 启动前全量离线检查（配置、语料锁、表情包、引擎加载） |
| `somebody simulate --data-dir <dir> [--providers <path>] [--mock-llm] [--chat-id <id>] [--message <msg>] [--interactive]` | 本地沙箱模拟（支持自定义多句或 `--interactive` REPL） |
| `somebody chat "<msg>" --data-dir <dir> [--providers <path>] [--mock-llm] [--chat-id <id>]` | 单轮本地沙箱快速测试 |
| `somebody serve --data-dir <dir> [--providers <path>] [--audit-log <path>] [--lock-file <path>] [--shutdown-timeout <sec>] [--allow-demo-live]` | 启动飞书长连接服务（含 `flock` 单实例锁与优雅排空） |
| `somebody stats --audit-log <path> [--recent <N>] [--json]` | 汇总 `audit.jsonl` 运行指标 |

> 所有 `--providers` 参数均支持别名 `--providers-file`。

</details>

<details>
<summary><b>3. 生产运维部署（Docker / systemd / 安全重启）与扩展其他 IM</b></summary>

- **安全重启脚本**（先跑 `uv run pytest` + `uv run somebody check` 全部通过后，再通过 systemd 或 `SIGTERM` 优雅停机重启）：
  ```bash
  ./scripts/safe_restart.sh ./data ./providers.yaml
  ```
- **Docker Compose**（见 [`Dockerfile`](Dockerfile) 与 [`docker-compose.yml`](docker-compose.yml)，只读挂载 `./data` 与 `./providers.yaml`，`stop_grace_period: 10m` 覆盖默认 `570s` 在途排空）：
  ```bash
  docker compose up -d --build
  ```
- **systemd 常驻服务**（见 [`deploy/somebody.service`](deploy/somebody.service)，`KillSignal=SIGTERM` + `TimeoutStopSec=600`）：
  ```bash
  sudo cp deploy/somebody.service /etc/systemd/system/somebody.service
  sudo systemctl daemon-reload
  sudo systemctl enable --now somebody.service
  ```
- **扩展到其他 IM 平台**：继承 [`IMAdapter`](src/somebody/adapters/base.py) 实现 `start`、`stop`、`send_text`、`send_sticker`、`get_message`、`count_reactions`、`download_image`，并在发送方法中调用 `self.assert_text_send_allowed(...)` 与 `self.assert_sticker_send_allowed(...)`，即可复用全部触发器、Prompt、6 级兜底、避重与连发引擎。

</details>

---

<a id="security"></a>
## 🔒 安全机制、数据披露与已知边界

### 多层防线
- **SHA256 语料锁 + 双核对 + 发送前最终断言**：启动时对 `corpus.jsonl` 与 `manifest.json` 做 fail-closed 校验；模型输出经编号/原文双核对（错位救回、坏行截断）；`IMAdapter` 发送边界再次断言所有非复读文本必在锁定语料集合中、表情包必在 `stickers.yaml` 白名单中。
- **Demo 安全锁与群白名单**：内置演示数据标 `is_demo: true` 默认拒绝连线；群白名单默认 fail-closed（空即全拒）；自动忽略自己及其他机器人/应用消息，杜绝机器人互聊死循环。
- **复读防注入与 CLI 沙箱**：三连复读硬性拦截包含 `<at ...>` 标签的文本防止恶搞群内 `@` 轰炸；`cli_agent` 强制空临时目录隔离、中文首行防 `/` 斜杠命令、流式检测工具调用/权限申请立即 `kill`，配合按额度池 30 分钟上限熔断。
- **开源仓库隐私清查**：内置 [`scripts/privacy_check.py`](scripts/privacy_check.py) 与单测，自动扫描密钥、私网 URL、非示例邮箱与真实飞书 ID，并集成至 [GitHub Actions CI](.github/workflows/ci.yml)。

> [!CAUTION]
> **数据流向诚实披露**：当你启用云端模型 API 或第三方订阅 CLI Provider 时，每次触发选句都会把你的**全量静态语料库、表情包说明、当前对话上下文（含回溯引用链）以及下载的群聊图片**发送给你在 `providers.yaml` 中配置的模型服务商。
> 请在构建语料前善用 `sources.yaml`（`author_ids` / `blocked_words` / `blocked_regexes` / `exclude_message_ids`）剔除敏感或他人发言，并自行评估目标模型服务商的数据保留与隐私政策。如需数据完全不出内网，可将 `openai_compat` 指向本地部署的模型服务（如 vLLM / Ollama），或仅使用内置本地兜底。

### 已知边界与限制
- **单实例运行架构**：依赖本地 `flock` 文件锁与进程内并发占位/高赞监听状态（重启时从 `audit.jsonl` 恢复已发送避重历史），不支持多副本水平扩展。
- **高赞主动回复的监听盲区**：仅对服务运行期间观察到的白名单真人群消息启动盯赞，不回溯重启前的历史消息；单条消息 10 分钟仍为 0 赞自动止盯，最长监听 60 分钟；未开启 `im:message.group_msg` 权限时，三连复读与高赞插嘴均不会触发。
- **语料规模建议**：全量直塞最适合约 **100～5,000 条**去重后的精炼口语短句；若历史消息过多，建议通过 `sources.yaml` 的句长和屏蔽规则收敛噪声以降低延迟与成本。
- **只挑不写的天然边界**：分身不会联网搜索、不会写代码、也不会针对你从未说过的话题编造正经科普——这正是它“只像你本人，绝不变成客服 AI”的设计取舍。

---

## 📄 开源协议

基于 [MIT License](LICENSE) 开源。欢迎提交 Issue、PR 或分享新的 `IMAdapter` 适配！
