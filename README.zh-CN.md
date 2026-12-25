# somebody — 只挑不写（Pick-Only, Never Write）群聊分身框架

[English](README.md) | [简体中文](README.zh-CN.md)

**`somebody`** 是一个 100% 开源、开箱即用的「**只挑不写（Pick-Only, Never Write）**」群聊分身机器人框架，原生适配飞书/Lark 官方 WebSocket 长连接，并通过干净的 `IMAdapter` 接口方便扩展到企微、钉钉、Telegram、Discord 等平台。

与传统让大模型自由发挥、容易“AI 味溢出”或编造离谱发言的机器人不同，`somebody` 坚持一条铁律：**只从本人历史真实语料库里原句挑选，绝不自己造句**。

---

## 架构亮点

1. **代码与数据彻底隔离 + Demo 安全锁**
   - `src/somebody/` 中零硬编码人设、语料或群配置。
   - 每个分身对应一个独立数据目录：`persona.yaml`、`corpus.jsonl`、`manifest.json`、`corpus.lock.json`、`stickers.yaml`、`sources.yaml`。
   - 示例目录 `examples/demo-data/` 默认带 `is_demo: true` 安全锁，运行 `somebody serve` 时默认拒绝连接真实飞书，除非显式传入 `--allow-demo-live`。

2. **离线 5 步语料流水线 & SHA256 语料锁**
   - **Step 1 多格式导入**：支持 `txt`、`jsonl`、`csv`、`sqlite`（只读加载 `messages`/`utterances` 表）、`feishu-json`（飞书导出 JSON）；配置 `--author-id` 时仅保留目标作者原文。
   - **Step 2 全量重洗**：每次构建对「全部历史 + 新导入」全量重洗，剥离 `<p>`/`</p>` 等 HTML 痕迹、未解析的 `@用户名` / `@_user_x` 与零宽字符；整条剔除 URL、解析失败占位符、排除消息 ID、屏蔽词/正则与空句/过长句。
   - **Step 3 紧凑短编号去重**：去重保留频次并按确定顺序分配紧凑整数短编号 `1..N`。
   - **Step 4 版本化清单**：递增 `version` 生成 `corpus.jsonl` 与 `manifest.json`。
   - **Step 5 SHA256 强校验锁**：生成 `corpus.lock.json` 锁定语料与清单 SHA256、条数、作者与群 ID；启动时任何字段对不上直接 fail-closed 拒绝运行。

3. **三大触发机制 & 飞书长连接双线程隔离**
   - **双线程隔离**：WebSocket 接收线程仅做最小解析并立即投递给工作线程的 `asyncio` 事件循环，毫秒级返回 ACK 防止飞书重推。
   - **触发 1（@ 或私聊）**：fail-closed 群白名单（默认空即全拒），可配 `allow_dm` 开关；自动忽略文件、语音、卡片及任何机器人（自己或其他 bot）消息。
   - **触发 2（群聊三连复读）**：按群维护最近 5 条真人文本窗口，出现 3 条完全相同的文字即原样跟发 1 条（绕过模型/语料库，同一波不重复触发）；**硬性安全拦截**：含飞书 `<at ...>` 语法时严禁复读。
   - **触发 3（高赞主动回复）**：真人群消息进入后后台每 30 秒轮询一次表情回应计数（最多盯 60 分钟，10 分钟仍为 0 自动止盯），同时兼容实时表情事件即时检查，达阈值（默认 10）即引用触发选句回复；绝不盯梢自己或他家机器人。

4. **上下文整理 & 前缀缓存友好的全量紧凑 Prompt**
   - 沿 `parent_id` 向上回溯引用链（带 TTL 内存缓存与深度限制），精准标注 `对方` / `群友A` / `群友B` / `你（<bot_name>）` / `别的机器人`。
   - 只 `@` 不打字的引用消息自动把被引用消息标为当前要接的话；支持最多 N 张图片下载并标 `【图片1】`，失败或超限显式标 `【图片（无法查看）】`。
   - **全量短编号直塞 Prompt（默认不按词面初筛）**：前半段固定静态内容（接话三军规「回应动作 / 禁止复述 / 连读自检淘汰万能句」+ 人设偏好 + 全量 `编号: 原文` + 全量 `E编号: 说明`）最大化复用前缀缓存；后半段动态拼入本次避重列表（最多 400 行）+ 整理后的多轮上下文。

5. **双核对、4 类按群避重、加权抽样、真人连发与发送前最后一道校验**
   - **候选双核对**：解析 `回复1：` / `回复2：` / `回复3：`；编号与原文大体一致即采用语料库精确原句（绝不发错字）；编号错位按原文救回；两者都对不上直接丢弃该行并在此前截断该候选；表情包严格核对 `stickers.yaml`。
   - **4 类按群避重 + 并发锁**：避开 (1) 对方刚说原话、(2) 本群最近 30 条或 7 天文字、(3) 本群最近 15 条或 2 天表情包、(4) 全局异步复查锁原子并发占位；按群持有独立串行发送锁防连发交错。全候选被滤时优先尝试未污染开头前缀救回。
   - **加权抽样 & 真人连发**：剩余候选按 `[6, 3, 1]`（可配）加权抽取；第 1 条引用触发消息（话题内全程留在原话题），第 2 条起按字数模拟打字停顿，表情包前自然短暂停顿。
   - **发送前最终防线**：`IMAdapter` 发送层对所有非复读消息再次断言文本必在锁定语料集合中、表情包必在白名单中。

6. **6 级可插拔兜底链路 & CLI Agent 安全隔离**
   - 支持按顺序尝试 `openai_compat`、`gemini`（API / `vertex-gemini` CLI）、`anthropic`、`cli_agent`，失败后无缝降级至 **第 5 级本地词面重合匹配**（CJK 单字+双字 gram）与 **第 6 级随机干净原句保底**。
   - `cli_agent` 每次请求在独立空临时目录启动并在结束时彻底杀进程清理；首行固定拼接 `"以下是需要你接话的群聊消息："` 防 `/` 斜杠命令注入；流式检测工具调用/权限申请立即中止作废；按额度池（bucket）熔断冷却（上限 30 分钟）并自动探活恢复。

---

## 5 分钟本地体验

依赖 **Python >= 3.11** 与 [`uv`](https://docs.astral.sh/uv/)：

```bash
# 1. 安装依赖
uv sync

# 2. 对内置虚构示例数据执行完整预检（离线，无需飞书密钥）
uv run somebody check --data-dir examples/demo-data

# 3. 本地多场景沙箱模拟（展示 token 估算、双核对、避重与连发结果）
uv run somebody simulate --data-dir examples/demo-data --mock-llm

# 4. 单句快速测试
uv run somebody chat "线上刚发完版开始疯狂报警了怎么办" --data-dir examples/demo-data --mock-llm

# 5. 运行全量测试与隐私扫描
uv run pytest
uv run python scripts/privacy_check.py
```

---

## 接入你自己的分身

```bash
# 1. 初始化个人分身数据目录
uv run somebody init ./data

# 2. 导入个人历史语料并构建 SHA256 语料锁（支持 txt/jsonl/csv/sqlite/feishu-json）
uv run somebody corpus build \
  --data-dir ./data \
  --input ./my_chat_export.json \
  --format auto \
  --author-id your_author_id

# 3. 校验语料锁
uv run somebody corpus verify --data-dir ./data

# 4. （可选）扫描本地表情包并生成 stickers.yaml 模板或调视觉模型打标
uv run somebody sticker label --data-dir ./data --images-dir ./stickers --stub-only

# 5. 配置 .env（飞书应用密钥与群白名单）和 providers.yaml，然后执行预检
cp .env.example .env
cp providers.example.yaml providers.yaml
uv run somebody check --data-dir ./data --providers ./providers.yaml

# 6. 启动飞书长连接服务（自动带 flock 单实例锁与 SIGTERM/SIGINT 优雅退出）
uv run somebody serve --data-dir ./data --providers ./providers.yaml

# 7. 查看审计统计指标（触发分布、p50/p90 延迟、模型命中与降级率、名次分布）
uv run somebody stats --audit-log ./runtime/audit.jsonl
```

---

## 运维与部署

- **安全重启**：`./scripts/safe_restart.sh ./data ./providers.yaml`（先跑 `pytest` + `somebody check` 通过后再重启）
- **systemd**：参见 `deploy/somebody.service`（`TimeoutStopSec=600`，覆盖默认 `570s` 在途任务排空超时）
- **Docker**：参见 `Dockerfile` 与 `docker-compose.yml`

## 开源协议

MIT License，详见 [LICENSE](LICENSE)。
