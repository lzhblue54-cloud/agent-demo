# Zero-Framework CLI Agent

[![CI](https://github.com/lzhblue54-cloud/agent-demo/actions/workflows/ci.yml/badge.svg)](https://github.com/lzhblue54-cloud/agent-demo/actions/workflows/ci.yml)

一个从零实现的异步命令行 AI Agent Runtime：支持流式多轮对话、单轮多工具并发调度，
能自主调用工具查询真实天气、联网搜索最新信息，并在代码层人工确认后真实发送邮件。

项目不使用 LangChain / LangGraph 等重型 Agent 框架，事件驱动引擎、流式 `tool_calls`
分片拼接、并发调度与 Pydantic v2 参数校验均由纯 Python 手写完成，
便于直接观察、评测和演进 Agent 的完整决策与执行链路。

## 功能特性

- **事件驱动解耦**：`AgentEngine` 通过 `AsyncIterator[AgentEvent]` 向外产出事件，与终端 `print()` / `input()` 彻底分离
- **流式首字输出 + 多工具并发**：基于 `AsyncOpenAI(stream=True)` 按 `index` 拼装增量 `tool_calls`，通过 `asyncio.gather` + `httpx.AsyncClient` 并发执行同轮工具并按原序回填
- **Pydantic v2 声明式校验**：工具入参只需定义一次 `BaseModel`，自动导出严格 JSON Schema 并翻译校验错误供模型自愈
- **推理模型兼容**：自动剥离 `reasoning_content` 与跨 chunk `<think>...</think>` 思考链，不污染多轮历史（支持 `--show-reasoning` 按需展示）
- **代码层人工确认**：敏感工具由 `ToolRegistry` 强制拦截并触发 `ApprovalHandler`（默认 Fail-Closed），不受提示词影响
- **并发异常隔离**：单批并发工具中任意工具失败均转为可读中文文本，不中断同批其余工具与主循环

## 技术栈

| 层 | 选型 | 说明 |
| --- | --- | --- |
| 语言 | Python 3.12+ | 基于 `pyproject.toml`（PEP 621）管理依赖与入口（开发验证为 3.14） |
| 模型接口 | `AsyncOpenAI` | `stream=True` 异步流式对话，兼容 DeepSeek 等服务 |
| 校验层 | `pydantic` v2 | 自动生成 Tool JSON Schema 与 `strict=True` 参数校验 |
| 异步 HTTP | `httpx.AsyncClient` | 原生非阻塞并发调用 Open-Meteo、Tavily、Resend |
| 配置 | `python-dotenv` | 从 `.env` 读取密钥 |
| 质量与测试 | `ruff` + `pytest` | 静态检查、`pytest-asyncio` 无网络 Mock 单测与 GitHub Actions CI |
| Agent 框架 | **无** | 手写事件流引擎 + function calling |

## 架构

```
┌───────────────────────────┐
│   CLI Adapter (app/cli.py) │  终端渲染 TokenDelta/ToolCallEnd、处理 --show-reasoning 与 y/N 确认
└─────────────▲─────────────┘
              │ AsyncIterator[AgentEvent] + ApprovalHandler
┌─────────────┴──────────────────────────────┐
│     AgentEngine (app/engine.py, ≤ 10 轮)   │  0 处 print/input
│  1. AsyncOpenAI(stream=True) 调模型        │
│  2. 分离 reasoning/<think>；按 index 拼片   │
│  3. assistant(tool_calls) 先入干净历史     │
│  4. asyncio.gather 并发执行工具并原序回填    │
└─────────────┬──────────────────────────────┘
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

## 实测表现（v0.2.0 / M6）

4 工具同轮模拟调用基准（3 次 `get_weather` 各 150ms + 1 次 `search_web` 250ms）：

| 执行方式 | 实测耗时 | 加速比 | 延迟降幅 |
| --- | --- | --- | --- |
| 串行执行（顺序 `await`） | `735.2 ms` | `1.00x` | — |
| 并发执行（`AgentEngine` + `asyncio.gather`） | **`263.9 ms`** | **`2.79x`** | **`64.1%`** |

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

交互式多轮对话（同时兼容 `python -m app.chat` 或安装后的 `agent-chat`；加 `--show-reasoning` 可实时查看推理模型思考过程）：

```powershell
python -m app --show-reasoning
```

| 输入 | 行为 |
| --- | --- |
| 任意文本 | 作为用户消息发送，保留上下文 |
| `/reset` | 清空上下文，保留 system prompt |
| `/exit`、`/quit` | 退出，退出码 0 |
| `Ctrl+C`、`Ctrl+Z` | 安静退出，不打印 traceback |

## 安全设计

1. **Human-in-the-loop（Fail-Closed）**：`send_email` 在 `ToolRegistry` 中标记 `requires_approval=True`。未配置 `approval_handler` 时默认拒绝；配置后经 `asyncio.Lock` 串行化确认，先于任何网络请求执行。
2. **密钥不落盘到代码**：所有 Key 只从环境变量读取；`.env` 被忽略；`.env.example` 只保留变量名。
3. **提示注入防护与历史清洗**：搜索结果在 system prompt 中标记为外部不可信数据；推理模型 `<think>` / `reasoning_content` 仅作展示分流，不回填至对话历史。
4. **最小权限**：Resend Key 使用 `Sending access` 权限，不具备读取或管理能力。

## 设计取舍

- **不用框架**：聚焦把"流式分片 → 并发工具执行 → 异常隔离回填"的核心链路完全掌控在手写代码中，避免重型框架隐藏状态流转细节。
- **事件流驱动而非引擎内 `print`/`input`**：引擎只产出 `AgentEvent` 并通过回调请求审批，使自动化单测、未来接入 SSE/Web 前端均可零改动复用核心循环。
- **原生 `httpx.AsyncClient` 而非线程池硬包同步 `requests`**：单事件循环内复用连接池处理多工具并发，内存与切换开销更低。
- **异常转文本**：工具失败不抛异常，而是返回一句模型能读懂的话，让模型有机会解释或改参数重试。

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
│   ├── cli.py               # 异步事件终端渲染、REPL 与人工确认回调
│   ├── events.py            # 强类型事件流定义
│   ├── engine.py            # 事件驱动异步 Agent 引擎（流式拼片 + 并发调度）
│   ├── registry.py          # Pydantic v2 工具注册表与参数校验
│   └── tools.py             # 基于 httpx.AsyncClient 的工具实现
├── tests/
│   ├── test_chat.py         # CLI 渲染、确认回调、环境校验与兼容入口测试
│   ├── test_engine.py       # 流式分片拼接、多工具并发、故障隔离与 Reasoning 清洗
│   ├── test_registry.py     # Pydantic Schema 生成、参数校验与审批护栏测试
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

当前共包含 **28 个**无网络异步测试（覆盖流式分片、并发调度、异常隔离、Pydantic 校验、MockTransport HTTP 与 CLI 交互），不访问真实外部服务，也不消耗 API 额度。

## 已知限制与后续演进

当前处于 **v0.2.0（M6 完成）**，后续计划详见 [ROADMAP.md](ROADMAP.md)：

- **上下文与持久化**：尚未做滑动摘要压缩与 JSONL 断点续聊（将在 **M7** 解决）
- **可观测性与韧性**：尚未做结构化 Token/成本 Trace、指数退避重试与死循环熔断（将在 **M8** 解决）
- **统一策略引擎与网页读取**：尚未做风险分级策略、`fetch_url`（SSRF 防护）与外部数据边界标签隔离（将在 **M9** 解决）

## 开发里程碑

| 阶段 | 内容 |
| --- | --- |
| M0–M4 | 项目骨架、同步工具循环、Resend 发信与人工确认、Tavily 搜索、Open-Meteo 天气与单测（`v0.1.0`） |
| M5 | 仓库卫生清理、PEP 621 `pyproject.toml`、`ruff` + `pytest` 与 GitHub Actions CI |
| M6 | 事件驱动异步引擎、流式 `tool_calls` 分片拼接、多工具并发、Pydantic v2 注册表与 Reasoning 清洗（`v0.2.0`） |
| M7–M9 | 详见 [ROADMAP.md](ROADMAP.md) |

## License

仅用于学习与练习。
