# Zero-Framework CLI Agent Runtime

[![CI](https://github.com/lzhblue54-cloud/agent-demo/actions/workflows/ci.yml/badge.svg)](https://github.com/lzhblue54-cloud/agent-demo/actions/workflows/ci.yml)

一个从零实现的异步命令行 AI Agent Runtime（**`v0.4.0`**）：支持流式多轮对话、单轮多工具并发调度、
长对话上下文压缩、JSONL 断点续聊、Turn/Span 全链路观测、退避重试与死循环熔断、声明式风险策略引擎
以及带 4 层 SSRF 防护的网页正文抓取，不依赖 LangChain / LangGraph 等重型框架。

项目所有核心运行时机制——事件流循环、流式 `tool_calls` 分片拼接、`asyncio.gather` 并发调度、
原子交互单元压缩、Trace 统计、安全策略门禁与外部数据边界隔离——均由纯 Python 清晰实现，
所有关键工程指标均可通过本地无网络回归测试直接复现。

## 核心能力

- **事件驱动异步引擎**：`AgentEngine` 通过 `AsyncIterator[AgentEvent]` 产出强类型事件，与终端渲染和确认回调彻底解耦（引擎核心 0 处 `print/input`）
- **流式首字输出 + 多工具并发**：基于 `AsyncOpenAI(stream=True)` 按 `index` 拼装增量 `tool_calls`，通过 `asyncio.gather` + `httpx.AsyncClient` 并发执行同轮工具并按原序回填
- **上下文工程（Context Engineering）**：原子交互单元分组（杜绝孤立 `tool_call_id` 400 错误）、工具大输出 70%/30% 头尾截断、Token 预算触发滚动摘要压缩（摘要失败自动安全降级）
- **Append-only JSONL 断点续聊**：实时追加 `.sessions/<id>.jsonl`，支持快照重放与损坏行容错，提供 `--resume <id|last>`、`/sessions`、`/compact`
- **结构化 Trace 与执行韧性**：在 `stream_options={"include_usage": True}` 收尾空 `choices` chunk 中精准提取 `usage`，落盘 `.trace.jsonl` 并提供 `/trace` `/stats`；Full Jitter 指数退避（严禁重试 `send_email`）+ 规范 JSON 指纹 Doom-loop 熔断
- **纵深安全防御**：
  - `PolicyEngine` 声明式风险分级（`READ_ONLY / NETWORK / SIDE_EFFECT`），支持 `--policy default | strict | dry-run`（未配确认回调默认 Fail-Closed）
  - 外部不可信数据边界隔离（`<untrusted_tool_output>` + 闭合标签转义防逃逸）
  - `fetch_url` 4 层 SSRF 防御（`http/https` 白名单、DNS 全 IP 校验、禁用自动重定向逐跳复检、512KB 流式限流）
- **Pydantic v2 校验 + 推理兼容 + 中文终端**：自动导出严格 JSON Schema、剥离 `reasoning_content` / 跨 chunk `<think>`、基于 `prompt_toolkit` 修复 Windows ConPTY 中文行编辑

## 架构

```
┌────────────────────────────────────────┐
│   CLI Adapter (app/cli.py)             │  prompt_toolkit、渲染、--resume /--policy /trace /stats
└────────────────▲───────────────────────┘
                 │ AsyncIterator[AgentEvent] + ApprovalHandler
┌────────────────┴───────────────────────────────────────────────┐
│     AgentEngine (app/engine.py, ≤ 10 轮)                       │  0 处 print/input
│  1. context.py 检查 Token 预算与原子组滚动摘要压缩             │
│  2. retry.py 退避重试调 AsyncOpenAI(stream=True) 并按 index 拼片│
│  3. trace.py 记录 Turn/Span、TTFT、Token 与估算费用            │
│  4. Doom-loop 指纹熔断 + asyncio.gather 并发 + 不可信边界包裹  │
└────────────────┬───────────────────────────────────────────────┘
                 │ Pydantic validate + PolicyEngine (default|strict|dry-run)
┌────────────────▼───────────────────────────────────────────────┐
│  ToolRegistry (app/registry.py) + app/tools/                   │
├────────────────────────────────────────────────────────────────┤
│ [READ_ONLY]   get_weather ──► Open-Meteo（支持瞬时重试）       │
│ [NETWORK]     search_web  ──► Tavily（time_range + 边界隔离）  │
│ [NETWORK]     fetch_url   ──► 公网网页正文（4 层 SSRF 防护）   │
│ [SIDE_EFFECT] send_email  ──► Resend（强制确认/拦截，禁重试）  │
└────────────────────────────────────────────────────────────────┘
```

## 工具与策略分级

| 工具 | 风险分级 | 后端 | 重试与安全策略 |
| --- | --- | --- | --- |
| `get_weather` | `READ_ONLY` | Open-Meteo | 自动执行；429/5xx/超时退避重试 |
| `search_web` | `NETWORK` | Tavily Search | 支持 `time_range` 时间过滤；429/5xx/超时重试；输出隔离边界；`strict` 模式需审批 |
| `fetch_url` | `NETWORK` | 公网 HTTP/HTTPS | 4 层 SSRF 防护 + 512KB 上限 + HTML 清洗；输出隔离边界；`strict` 模式需审批 |
| `send_email` | `SIDE_EFFECT` | Resend API | **强制人工确认（`dry-run` 拦截）；严禁自动重试** |

## 实测表现与安全回归指标（v0.4.0）

| 维度 | 测试场景 | 实测结果 |
| --- | --- | --- |
| **多工具并发加速（M6）** | 4 工具同轮模拟调用（3×150ms + 1×250ms） | 串行 `735.2 ms` → 并发 **`263.9 ms`**（加速 **`2.79x`**，延迟降低 **`64.1%`**） |
| **长对话压缩（M7）** | 15 轮含工具调用对话（压缩早期 12 轮，保留最近 3 轮） | `6410` → **`1347` tokens**（节省 **`79.0%`**，协议完整性 `True`） |
| **故障韧性与熔断（M8）** | 429/503 瞬时抖动、401 鉴权、`send_email` 超时、重复参数死循环 | 只读重试恢复、`401`/`send_email` 零重试、Doom-loop 第 2 次 0ms 熔断（3 轮收尾） |
| **SSRF 防护回归（M9）** | 12 组绕过向量（`127.0.0.1`、`[::1]`、`::ffff:127.0.0.1`、`169.254.169.254`、DNS 解析私网 IP、`302` 跳转元数据、`file://` 等） | **12/12（`100%`）拦截**，未发起内网请求 |
| **间接注入回归（M9）** | 3 组网页正文标签逃逸（`</untrusted_tool_output>`）+ 诱导发信对抗测试（`dry-run` / `default` 拒发 / Fail-Closed） | 边界标签逃逸 `100%` 中和，副作用发信 **3/3（`100%`）物理拦截** |

## 快速开始

### 1. 环境要求

- Python 3.12 及以上（开发环境为 Python 3.14）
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

- `.env` 与 `.sessions/` 均已被 `.gitignore` 忽略，不会进入版本库
- 仅查询天气或抓取网页正文无需配置其余第三方 Key

### 4. 运行

```powershell
# 默认策略启动多轮交互（兼容 python -m app.chat 与 agent-chat）
python -m app

# dry-run 演练模式：允许搜索与抓网页，但所有副作用（如 send_email）物理拦截仅预览
python -m app --policy dry-run

# strict 严格模式：网络读写与副作用均需人工逐项确认
python -m app --policy strict

# 恢复最近一次历史会话继续追问
python -m app --resume last

# 展示推理模型思考链
python -m app --show-reasoning
```

| 交互命令 | 行为 |
| --- | --- |
| 任意文本 | 发送消息并实时追加至 `.sessions/<id>.jsonl` 与 `.trace.jsonl` |
| `/trace` | 展示最近一轮的 Turn/Span 耗时瀑布树、重试次数与熔断状态 |
| `/stats` | 展示当前会话累计 Token、估算费用、平均 TTFT 与工具成功率 |
| `/sessions` | 列出最近 10 条本地历史会话与首句预览 |
| `/compact` | 手动触发滚动摘要压缩并输出 Token 节省统计 |
| `/reset` | 清空当前上下文、重置统计并脱离旧会话 |
| `/exit`、`/quit` | 安静退出（退出码 0） |

## 项目结构

```
agent-demo/
├── .github/workflows/ci.yml        # ruff + pytest 自动化检查（Python 3.12 / 3.13）
├── app/
│   ├── __init__.py
│   ├── __main__.py                 # python -m app 入口
│   ├── chat.py                     # 向后兼容入口（python -m app.chat）
│   ├── cli.py                      # prompt_toolkit 输入、事件渲染、--resume /--policy /trace /stats
│   ├── context.py                  # Token 估算、头尾截断、原子分组与滚动摘要压缩
│   ├── session.py                  # Append-only JSONL 会话持久化与断点恢复
│   ├── trace.py                    # Turn/Span 结构化追踪、费用估算与 TraceStore
│   ├── retry.py                    # 指数退避 + Full Jitter 重试策略
│   ├── policy.py                   # 风险分级策略引擎与不可信数据边界隔离
│   ├── events.py                   # 强类型事件流定义
│   ├── registry.py                 # Pydantic v2 工具注册表、校验与策略裁决
│   ├── engine.py                   # 事件驱动异步 Agent 引擎
│   └── tools/                      # 工具包（weather / search / fetch_url / email）
├── tests/                          # 93 个无网络异步单元测试与安全回归测试
├── DESIGN.md                       # 架构设计与安全不变量文档
├── ROADMAP.md                      # M5 → M9 演进路线图与教学指南
├── pyproject.toml
└── requirements.txt
```

## 测试与检查

```powershell
ruff check .
pytest -v
```

当前共包含 **93 个**无网络异步测试（覆盖事件引擎、并发调度、上下文压缩、JSONL 容错、退避重试、Trace 瀑布、Policy 矩阵、SSRF 攻防与间接提示词注入回归），不访问真实外部服务，也不消耗 API 额度。

## 开发里程碑（v0.1.0 → v0.4.0）

| 阶段 | 版本 | 核心内容 |
| --- | --- | --- |
| M0–M4 | `v0.1.0` | 项目骨架、同步工具循环、Resend 发信人工确认、Tavily 搜索、Open-Meteo 天气与单测 |
| M5 | — | 仓库卫生清理、PEP 621 `pyproject.toml`、`ruff` + `pytest` 与 GitHub Actions CI |
| M6 | `v0.2.0` | 事件驱动异步引擎、流式 `tool_calls` 分片拼接、多工具并发、Pydantic v2 注册表与 Reasoning 清洗 |
| M7 | — | 上下文工程（原子分组 + 头尾截断 + 滚动摘要压缩）、Append-only JSONL 持久化与 `--resume` / `/compact` / `/sessions` |
| M8 | `v0.3.0` | Turn/Span 结构化 Trace（`/trace` `/stats`）、Full Jitter 指数退避重试与 Doom-loop 死循环熔断 |
| M9 | `v0.4.0` | 声明式风险策略引擎（`--policy`）、外部数据边界隔离（防逃逸）、4 层 SSRF 防护 `fetch_url` 与安全回归集 |

## License

仅用于学习与练习。
