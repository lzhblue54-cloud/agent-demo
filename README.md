# Zero-Framework CLI Agent

[![CI](https://github.com/lzhblue54-cloud/agent-demo/actions/workflows/ci.yml/badge.svg)](https://github.com/lzhblue54-cloud/agent-demo/actions/workflows/ci.yml)

一个从零实现的异步命令行 AI Agent Runtime：支持流式多轮对话、单轮多工具并发调度、
长对话上下文压缩与 JSONL 断点续聊，能自主调用工具查询真实天气、联网搜索最新信息，
并在代码层人工确认后真实发送邮件。

项目不使用 LangChain / LangGraph 等重型 Agent 框架，事件驱动引擎、流式 `tool_calls`
分片拼接、并发调度、上下文窗口治理与 Pydantic v2 参数校验均由纯 Python 手写完成，
便于直接观察、评测和演进 Agent 的完整决策与执行链路。

## 功能特性

- **事件驱动解耦**：`AgentEngine` 通过 `AsyncIterator[AgentEvent]` 向外产出事件，与终端 `print()` / `input()` 彻底分离
- **流式首字输出 + 多工具并发**：基于 `AsyncOpenAI(stream=True)` 按 `index` 拼装增量 `tool_calls`，通过 `asyncio.gather` + `httpx.AsyncClient` 并发执行同轮工具并按原序回填
- **上下文工程（Context Engineering）**：原子交互单元分组（绝不切出孤立 `tool_call_id`）、超长工具输出 70%/30% 头尾截断、Token 预算触发滚动摘要压缩（摘要失败自动安全降级）
- **Append-only JSONL 断点续聊**：实时追加 `.sessions/<id>.jsonl`，支持快照重放与损坏末尾行容错，提供 `--resume <id|last>`、`/sessions`、`/compact`
- **Pydantic v2 声明式校验**：工具入参只需定义一次 `BaseModel`，自动导出严格 JSON Schema 并翻译校验错误供模型自愈
- **推理模型兼容**：自动剥离 `reasoning_content` 与跨 chunk `<think>...</think>` 思考链，不污染多轮历史（支持 `--show-reasoning` 按需展示）
- **代码层人工确认**：敏感工具由 `ToolRegistry` 强制拦截并触发 `ApprovalHandler`（默认 Fail-Closed），不受提示词影响
- **Windows 中文终端友好**：基于 `prompt_toolkit` 异步行编辑，修复 Windows ConPTY 中文退格与方向键错位

## 技术栈

| 层 | 选型 | 说明 |
| --- | --- | --- |
| 语言 | Python 3.12+ | 基于 `pyproject.toml`（PEP 621）管理依赖与入口（开发验证为 3.14） |
| 模型接口 | `AsyncOpenAI` | `stream=True` 异步流式对话，兼容 DeepSeek 等服务 |
| 校验层 | `pydantic` v2 | 自动生成 Tool JSON Schema 与 `strict=True` 参数校验 |
| 异步 HTTP | `httpx.AsyncClient` | 原生非阻塞并发调用 Open-Meteo、Tavily、Resend |
| 交互与存储 | `prompt_toolkit` + JSONL | 跨平台中文行编辑与 Append-only 会话持久化 |
| 配置 | `python-dotenv` | 从 `.env` 读取密钥 |
| 质量与测试 | `ruff` + `pytest` | 静态检查、`pytest-asyncio` 无网络 Mock 单测与 GitHub Actions CI |
| Agent 框架 | **无** | 手写事件流引擎 + 上下文治理 + function calling |

## 架构

```
┌──────────────────────────────────┐
│   CLI Adapter (app/cli.py)        │  prompt_toolkit 输入、事件渲染、--resume /compact /sessions
└─────────────▲────────────────────┘
              │ AsyncIterator[AgentEvent] + ApprovalHandler
┌─────────────┴──────────────────────────────────┐
│     AgentEngine (app/engine.py, ≤ 10 轮)       │  0 处 print/input
│  1. context.py 检查 Token 预算与滚动摘要压缩   │
│  2. AsyncOpenAI(stream=True) 调模型并拼片      │
│  3. assistant(tool_calls) 先入干净历史         │
│  4. asyncio.gather 并发执行工具 + 输出头尾截断 │
└─────────────┬──────────────────────────────────┘
              │ validate + approval gate + invoke
┌─────────────▼──────────────────────────────┐
│  ToolRegistry (app/registry.py) + tools.py │  Pydantic v2 Schema + httpx.AsyncClient
├────────────────────────────────────────────┤
│ get_weather  ──► Open-Meteo（geocoding + forecast）
│ search_web   ──► Tavily Search API
│ send_email   ──► Resend API（requires_approval=True）
└────────────────────────────────────────────┘
```

`SYSTEM_PROMPT` 是横切的约束层：规定"只陈述工具返回的事实、缺参数先追问、
搜索必须给链接、搜索结果不可信"。它改变模型的行为方式，但不改变能力边界。

## 工具与外部 API

| 工具 | 后端 | 认证方式 | 确认策略 | 限制 |
| --- | --- | --- | --- | --- |
| `get_weather` | Open-Meteo | 无需 Key | 自动执行 | 仅当前天气，无历史预报 |
| `search_web` | Tavily | `Authorization: Bearer <TAVILY_API_KEY>` | 自动执行 | 结果含摘要，不返回整页正文 |
| `send_email` | Resend | `Authorization: Bearer <RESEND_API_KEY>` | **强制人工确认** | 测试发件人 `onboarding@resend.dev` 只能发往注册邮箱 |

### 工具参数

- `get_weather(city: str)`：城市名先经地理编码得到经纬度，再查询当前温度、湿度、天气代码
- `search_web(query: str, count: int = 5)`：`count` 取值 1–10；相关性分数低于 `0.1` 的结果会被过滤
- `send_email(to: str, subject: str, body: str)`：三个参数均必填，执行前展示待发内容并要求确认

## 实测表现（M6 + M7）

### 1. 多工具并发加速（v0.2.0 / M6）
4 工具同轮模拟调用基准（3 次 `get_weather` 各 150ms + 1 次 `search_web` 250ms）：

| 执行方式 | 实测耗时 | 加速比 | 延迟降幅 |
| --- | --- | --- | --- |
| 串行执行（顺序 `await`） | `735.2 ms` | `1.00x` | — |
| 并发执行（`AgentEngine` + `asyncio.gather`） | **`263.9 ms`** | **`2.79x`** | **`64.1%`** |

### 2. 长对话上下文压缩（M7）
15 轮含工具调用的长对话基准（阈值 `1500` tokens，压缩早期 12 轮为滚动摘要，保留最近 3 轮完整原子交互单元）：

| 策略 | 上下文估算 Token | Token 节省率 | 协议完整性校验 |
| --- | --- | --- | --- |
| 无压缩原始历史 | `6410 tokens` | — | `True` |
| 滚动摘要 + 原子分组压缩 | **`1347 tokens`** | **`79.0%`** | **`True`（0 孤立 `tool_call_id`）** |

## 快速开始

### 1. 环境要求

- Python 3.12 及以上（开发环境为 3.14）
- 可访问 `api.deepseek.com`、`api.tavily.com`、`api.resend.com`、`api.open-meteo.com`

### 2. 安装

```powershell
git clone https://github.com/lzhblue54-cloud/agent-demo.git
cd agent-demo
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

### 3. 配置

复制 `.env.example` 为 `.env`，填写：

```ini
LLM_API_KEY=sk-...
LLM_BASE_URL=https://api.deepseek.com/v1
MODEL=deepseek-chat
RESEND_API_KEY=re_...
TAVILY_API_KEY=tvly-...
```

- `.env` 已被 `.gitignore` 忽略，不会进入版本库
- 只有天气工具不需要 Key；缺少其余 Key 时对应工具会返回中文错误提示，程序不崩溃

### 4. 运行

单轮问答（执行后退出）：

```powershell
python -m app "北京天气怎么样"
```

交互式多轮对话（同时兼容 `python -m app.chat` 或安装后的 `agent-chat`）：

```powershell
# 新开会话
python -m app

# 恢复最近一次历史会话继续追问
python -m app --resume last

# 展示推理模型思考过程
python -m app --show-reasoning
```

| 输入 / 参数 | 行为 |
| --- | --- |
| 任意文本 | 作为用户消息发送，保留上下文并实时追加至 `.sessions/<id>.jsonl` |
| `/sessions` | 列出最近 10 条本地历史会话与首句预览 |
| `/compact` | 手动触发滚动摘要压缩并输出 Token 节省统计 |
| `/reset` | 清空当前上下文并脱离旧会话（下轮自动开启新会话） |
| `/exit`、`/quit` | 退出，退出码 0 |
| `Ctrl+C`、`Ctrl+Z` | 安静退出，不打印 traceback |

## 安全设计

1. **Human-in-the-loop（Fail-Closed）**：`send_email` 在 `ToolRegistry` 中标记 `requires_approval=True`。未配置 `approval_handler` 时默认拒绝；配置后经 `asyncio.Lock` 串行化确认，先于任何网络请求执行。
2. **密钥与会话不落盘到版本库**：所有 Key 只从环境变量读取；`.env` 与 `.sessions/` 均被 `.gitignore` 忽略。
3. **提示注入防护与历史清洗**：搜索结果在 system prompt 中标记为外部不可信数据；推理模型 `<think>` / `reasoning_content` 仅作展示分流，不回填至对话历史。
4. **最小权限**：Resend Key 使用 `Sending access` 权限，不具备读取或管理能力。

## 设计取舍

- **不用框架**：聚焦把"流式分片 → 并发工具执行 → 上下文压缩 → 异常隔离回填"的核心链路完全掌控在手写代码中。
- **原子交互单元分组而非简单切片**：按“整轮交互”捆绑 `assistant(tool_calls)` 与对应 `role="tool"`，从根本上避免滑动窗口切出孤立 `tool_call_id` 触发 HTTP 400。
- **Append-only JSONL 而非整文件覆盖 JSON**：每次对话只向末尾追加一行，崩溃或 `Ctrl+C` 时不破坏历史；配合压缩快照行实现秒级恢复。
- **事件流驱动 + 原生 `httpx.AsyncClient`**：引擎只产出 `AgentEvent`，前端可无缝替换；单事件循环复用连接池并发调度多工具。

## 项目结构

```
agent-demo/
├── .github/
│   └── workflows/
│       └── ci.yml           # ruff + pytest 自动化检查
├── app/
│   ├── __init__.py          # 包初始化
│   ├── __main__.py          # python -m app 入口
│   ├── chat.py              # 向后兼容入口（python -m app.chat）
│   ├── cli.py               # prompt_toolkit 输入、事件渲染、--resume /compact /sessions
│   ├── context.py           # Token 估算、头尾截断、原子分组与滚动摘要压缩
│   ├── session.py           # Append-only JSONL 会话持久化与断点恢复
│   ├── events.py            # 强类型事件流定义
│   ├── engine.py            # 事件驱动异步 Agent 引擎（流式拼片 + 并发调度 + 上下文治理）
│   ├── registry.py          # Pydantic v2 工具注册表与参数校验
│   └── tools.py             # 基于 httpx.AsyncClient 的工具实现
├── tests/
│   ├── test_chat.py         # CLI 渲染、确认回调、--resume /compact /sessions 与兼容测试
│   ├── test_context.py      # Token 估算、截断、原子分组、滚动摘要与 15 轮节省率测试
│   ├── test_engine.py       # 流式分片、并发调度、自动压缩与输出截断测试
│   ├── test_registry.py     # Pydantic Schema 生成、参数校验与审批护栏测试
│   ├── test_session.py      # JSONL 追加写、快照重放、损坏行容错与 last 解析测试
│   └── test_tools.py        # 基于 httpx.MockTransport 的无网络异步工具测试
├── .env.example
├── .gitignore
├── DESIGN.md                # 架构设计与安全不变量文档
├── ROADMAP.md               # M5 → M9 升级路线图与教学指南
├── pyproject.toml           # PEP 621 项目配置、依赖与工具链设置
└── requirements.txt
```

## 测试与检查

```powershell
ruff check .
pytest -v
```

当前共包含 **48 个**无网络异步测试，不访问真实外部服务，也不消耗 API 额度。

## 已知限制与后续演进

当前已完成 **M7**，后续计划详见 [ROADMAP.md](ROADMAP.md)：

- **可观测性与韧性**：尚未做 Turn/Span 结构化 Token/成本 Trace、指数退避重试与死循环熔断（将在 **M8** 解决）
- **统一策略引擎与网页读取**：尚未做风险分级策略、`fetch_url`（SSRF 防护）与外部数据边界标签隔离（将在 **M9** 解决）

## 开发里程碑

| 阶段 | 内容 |
| --- | --- |
| M0–M4 | 项目骨架、同步工具循环、Resend 发信与人工确认、Tavily 搜索、Open-Meteo 天气与单测（`v0.1.0`） |
| M5 | 仓库卫生清理、PEP 621 `pyproject.toml`、`ruff` + `pytest` 与 GitHub Actions CI |
| M6 | 事件驱动异步引擎、流式 `tool_calls` 分片拼接、多工具并发、Pydantic v2 注册表与 Reasoning 清洗（`v0.2.0`） |
| M7 | 上下文工程（原子分组 + 头尾截断 + 滚动摘要压缩）、Append-only JSONL 会话持久化与 `--resume` / `/compact` / `/sessions` |
| M8–M9 | 详见 [ROADMAP.md](ROADMAP.md) |

## License

仅用于学习与练习。
