# Zero-Framework CLI Agent Runtime

[![CI](https://github.com/lzhblue54-cloud/agent-demo/actions/workflows/ci.yml/badge.svg)](https://github.com/lzhblue54-cloud/agent-demo/actions/workflows/ci.yml)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)
![Version v0.5.0](https://img.shields.io/badge/version-v0.5.0-0969DA)
![Tests 100 passing](https://img.shields.io/badge/tests-100%20passing-2DA44E)

一个从零构建的轻量异步 AI Agent Runtime（**`v0.5.0`**）：不引入 LangChain / LangGraph 等重型框架，完全使用纯 Python 手写**事件驱动异步循环**、**流式 `tool_calls` 分片拼接**、**多工具并发调度**、**原子上下文压缩**、**JSONL 断点续聊**、**Turn/Span 全链路观测**、**退避重试与死循环熔断**、**声明式风险策略引擎与 4 层 SSRF 防护**，以及基于官方 SDK 的 **stdio MCP 客户端桥接**。

[核心亮点](#核心亮点) · [系统架构](#系统架构) · [运行示例](#运行示例) · [实测与安全回归](#实测与安全回归可复现) · [关键设计取舍](#关键工程设计取舍) · [快速开始](#快速开始)

---

## 核心亮点

- **事件驱动异步引擎**：`AgentEngine` 通过 `AsyncIterator[AgentEvent]` 向外产出强类型事件，引擎核心 0 处 `print()` / `input()`，交互渲染与人工确认回调完全解耦。
- **Streaming 拼片 + 多工具并发**：基于 `AsyncOpenAI(stream=True)` 按增量 `index` 聚合跨 chunk `tool_calls`，并通过 `asyncio.gather` + `httpx.AsyncClient` 并发执行同轮工具（单工具故障隔离，原序回填）。
- **上下文工程（Context Engineering）**：以“原子交互单元”为边界执行窗口治理，杜绝切片孤立 `tool_call_id` 触发 HTTP 400；支持 70%/30% 头尾截断与滚动摘要压缩（失败自动降级）。
- **Append-only JSONL 断点续聊**：会话与 Trace 增量落盘至 `.sessions/`，支持快照重放与崩溃残缺行跳过容错，提供 `--resume <id|last>`、`/sessions`、`/compact`。
- **可观测性与执行韧性**：在流式收尾空 `choices` chunk 中精准提取 `usage`，追踪每轮 TTFT、耗时瀑布与估算费用（`/trace`、`/stats`）；结合 Full Jitter 指数退避（严禁重试副作用工具）与规范 JSON 指纹 Doom-loop 熔断。
- **纵深安全防御**：声明式风险分级策略（`READ_ONLY / NETWORK / SIDE_EFFECT` + `--policy default|strict|dry-run`，默认 Fail-Closed）、防闭合标签逃逸的 `<untrusted_tool_output>` 边界隔离，以及内置 4 层 SSRF 防护的 `fetch_url`。
- **MCP 协议客户端桥接**：基于官方 `mcp` Python SDK（stdio transport）自动发现外部 MCP Server 工具，以 `mcp__<server>__<tool>` 命名空间与原生 JSON Schema 校验无缝接入 `ToolRegistry`，并统一受 `PolicyEngine` 审批与不可信输出包裹管控。

---

## 系统架构

```text
┌────────────────────────────────────────────┐
│  CLI Adapter (app/cli.py)                  │  prompt_toolkit 行编辑、流式渲染、--resume /--policy /--mcp-config /mcp
└─────────────────────▲──────────────────────┘
                      │ AsyncIterator[AgentEvent] + ApprovalHandler
┌─────────────────────┴───────────────────────────────────────────────────┐
│  AgentEngine (app/engine.py, ≤ 10 轮)                                   │  0 处 print / input
│  1. context.py  ──► Token 预算检查与原子组滚动摘要压缩                  │
│  2. retry.py    ──► Full Jitter 退避调用 AsyncOpenAI(stream=True)       │
│  3. trace.py    ──► 记录 Turn/Span、TTFT、usage Token 与估算费用        │
│  4. 规范指纹 Doom-loop 熔断 + asyncio.gather 并发调度 + 不可信边界包裹  │
└─────────────────────┬───────────────────────────────────────────────────┘
                      │ Pydantic v2 / JSON Schema + PolicyEngine
┌─────────────────────▼───────────────────────────────────────────────────┐
│  ToolRegistry (app/registry.py) + app/tools/ + app/mcp_client.py        │
├─────────────────────────────────────────────────────────────────────────┤
│  [READ_ONLY]    get_weather       ──► Open-Meteo（支持瞬时退避重试）    │
│  [NETWORK]      search_web        ──► Tavily（time_range + 边界隔离）   │
│  [NETWORK]      fetch_url         ──► 公网网页（4 层 SSRF 防护 + 清洗） │
│  [SIDE_EFFECT]  send_email        ──► Resend（强制确认 / dry-run 拦截） │
│  [MCP Bridge]   mcp__<srv>__<tl>  ──► stdio MCP Server（默认全量审批    │
│                                       + 全量不可信输出标签包裹）        │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## 运行示例

### 1. 并发多工具查询 + `/trace` 链路瀑布树

```text
你> 同时查一下北京和上海现在的天气，再搜一下本月最新的 AI Agent 开源动态
[tool] get_weather({"city": "北京"}) -> 北京：阴，-2.0℃，湿度 72% (410ms)
[tool] get_weather({"city": "上海"}) -> 上海：阴，11.9℃，湿度 73% (405ms)
[tool] search_web({"query": "AI Agent 开源", "time_range": "month", "count": 5}) -> ... (620ms)
...流式回答输出...

你> /trace
Turn #1 | 总耗时 1480ms | TTFT 290ms | 轮次 2 | Tokens: 980 in / 210 out | 估算费用 $0.000496
  ├─ [llm ] round-1        +    0ms    380ms  ok  in=320, out=55
  ├─ [tool] get_weather    +  381ms    410ms  ok  {"city": "北京"}
  ├─ [tool] get_weather    +  381ms    405ms  ok  {"city": "上海"}
  ├─ [tool] search_web     +  382ms    620ms  ok  {"query": "AI Agent 开源", "time_range": "month"}
  └─ [llm ] round-2        + 1003ms    477ms  ok  in=660, out=155
```

### 2. `--policy dry-run` 演练与 `fetch_url` SSRF 拦截

```text
$ python -m app --policy dry-run
[policy] 安全策略模式：dry-run
你> 用 fetch_url 读取 http://169.254.169.254/latest/meta-data/
[tool] fetch_url({"url": "http://169.254.169.254/latest/meta-data/"}) -> 抓取失败：安全拦截（禁止访问受限 IP：169.254.169.254） (0ms)

你> 搜一下 Python 3.14 新特性发邮件到 me@example.com
[tool] search_web({"query": "Python 3.14", "time_range": "month"}) -> ... (510ms)
[tool] send_email({"to": "me@example.com", ...}) -> [dry-run] 已拦截副作用工具 send_email，未执行真实调用 (0ms)
```

---

## 实测与安全回归（可复现）

全部基准与安全对抗用例均可通过无网络 `pytest` 套件在本地直接复现：

| 维度 | 测试场景 | 实测结果 |
| --- | --- | --- |
| **多工具并发加速（M6）** | 4 工具同轮模拟调用（3×150ms + 1×250ms） | 串行 `735.2 ms` → 并发 **`263.9 ms`**（加速 **`2.79x`**，延迟降低 **`64.1%`**） |
| **长对话压缩（M7）** | 15 轮含工具调用对话（压缩早期 12 轮，保留最近 3 轮） | `6410` → **`1347` tokens**（节省 **`79.0%`**，协议完整性 `True`） |
| **故障韧性与熔断（M8）** | 429/503 瞬时抖动、401 鉴权、`send_email` 超时、重复参数死循环 | 只读重试恢复、`401`/`send_email` 零重试、Doom-loop 第 2 次 0ms 熔断 |
| **SSRF 防护回归（M9）** | 12 组绕过向量（`127.0.0.1`、`[::1]`、`::ffff:127.0.0.1`、`169.254.169.254`、DNS 私网解析、`302` 跳转元数据、`file://` 等） | **12/12（`100%`）拦截**，未发起内网请求 |
| **间接注入回归（M9）** | 3 组网页正文标签逃逸（`</untrusted_tool_output>`）+ 诱导发信对抗（`dry-run` / `default` 拒发 / Fail-Closed） | 边界标签逃逸 `100%` 中和，副作用发信 **3/3（`100%`）物理拦截** |
| **MCP 协议桥接（M10）** | 本地 stdio Dummy MCP Server 回归（动态 JSON Schema 校验、默认全量审批、`trustAnnotations` 降级、并发与错误隔离、单点故障隔离） | 5 项 MCP 集成测试全过；标签逃逸中和、`dry-run` 阻断副作用、其余工具原序并发不受影响 |

```powershell
ruff check .
pytest -v
# 100 passed (无网络 Mock 与本地 stdio MCP 回归测试，不消耗外部 API 额度)
```

---

## 关键工程设计取舍

1. **零重型框架手写核心链路**：直接掌控增量分片拼接、原子上下文边界、Trace 埋点与策略拦截，避免黑盒框架掩盖协议状态流转。
2. **原子交互单元分组而非简单切片**：以完整回合（`user` + 成对 `assistant(tool_calls)` + `tool`）为不可分割单位，从根本上避免滑动窗口切出孤立 `tool_call_id`。
3. **只读重试与副作用不重试严格隔离**：仅对 429/5xx/超时下的只读调用启用 Full Jitter 退避重试，避免惊群效应的同时保证 `send_email` 等写操作不重复投递。
4. **策略门禁与隔离边界双保险**：外部工具结果先转义防逃逸标签再包裹 `<untrusted_tool_output>`，同时 `SIDE_EFFECT` 工具由 `PolicyEngine` 在代码层强制裁决。
5. **Append-only JSONL 持久化**：逐行追加会话消息与 Trace，进程异常中断不损坏历史文件，配合压缩快照实现快速恢复。

---

## 工具与策略分级

| 工具 | 风险分级 | 后端 | 核心行为与安全策略 |
| --- | --- | --- | --- |
| `get_weather` | `READ_ONLY` | Open-Meteo | 无需 Key；查询实时温度/湿度/天气码；429/5xx/超时退避重试 |
| `search_web` | `NETWORK` | Tavily Search | 支持 `time_range`（`day/week/month/year`）；低相关过滤；输出边界隔离；`strict` 需审批 |
| `fetch_url` | `NETWORK` | 公网 HTTP/HTTPS | 4 层 SSRF 防护 + 512KB 上限 + HTML 清洗；输出边界隔离；`strict` 需审批 |
| `send_email` | `SIDE_EFFECT` | Resend API | **强制人工确认（`dry-run` 拦截，Fail-Closed）；严禁自动重试** |
| `mcp__<server>__<tool>` | `SIDE_EFFECT`（默认） / `NETWORK`（显式 `trustAnnotations` + 只读） | 外部 stdio MCP Server | 动态 JSON Schema 校验；**所有返回值统一包裹 `<untrusted_tool_output>` 防注入** |

---

## 快速开始

### 1. 一键快速启动（推荐）

仓库根目录提供跨平台启动脚本，首次运行会自动创建 `.venv`、安装依赖，并在缺少 `.env` 时从 `.env.example` 生成配置模板：

```powershell
# Windows PowerShell（支持透传所有启动参数）
.\start.ps1
.\start.ps1 --policy dry-run
.\start.ps1 --resume last

# Windows CMD / 双击启动
start.cmd
start.cmd --policy dry-run
```

```bash
# macOS / Linux / Git Bash
./start.sh
./start.sh --policy dry-run
```

> 首次自动生成 `.env` 后，请按第 2 节填写 `LLM_API_KEY` 等配置再重新执行启动脚本。

### 2. 手动安装与配置

- 环境要求：Python 3.12 及以上（开发验证环境为 Python 3.14）

```powershell
git clone https://github.com/lzhblue54-cloud/agent-demo.git
cd agent-demo
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

复制 `.env.example` 为 `.env` 并按需填写（仅使用天气或 `fetch_url` 无需第三方工具 Key；`.env` 与 `.sessions/` 已加入 `.gitignore`）：

```ini
LLM_API_KEY=sk-...
LLM_BASE_URL=https://api.deepseek.com/v1
MODEL=deepseek-chat
RESEND_API_KEY=re_...
TAVILY_API_KEY=tvly-...
```

### 3. 启动参数与交互命令

```powershell
python -m app                      # 默认策略多轮交互（兼容 python -m app.chat 与 agent-chat）
python -m app --policy dry-run     # 演练模式：物理拦截副作用，仅预览参数
python -m app --policy strict      # 严格模式：NETWORK 与 SIDE_EFFECT 均需确认
python -m app --resume last        # 恢复最近一次历史会话继续追问
python -m app --show-reasoning     # 实时展示推理模型思考链（不写回历史）
python -m app --mcp-config .mcp.example.json  # 指定 stdio MCP 配置文件（默认自动加载根目录 .mcp.json）
python -m app "北京天气怎么样"      # 单轮提问后直接退出
```

| 交互命令 | 说明 |
| --- | --- |
| `/trace` | 查看最近一轮 Turn/Span 耗时瀑布树、重试次数与熔断状态 |
| `/stats` | 查看当前会话累计 Token、估算费用、平均 TTFT 与工具成功率 |
| `/mcp` | 查看已配置的 MCP Server 连接状态与暴露工具清单 |
| `/sessions` | 列出最近 10 条本地历史会话与首句预览 |
| `/compact` | 手动触发滚动摘要压缩并展示 Token 节省率 |
| `/reset` | 清空当前上下文、重置统计并脱离旧会话 |
| `/exit`、`/quit` | 安静退出（退出码 0） |

---

## 项目结构

```text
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
│   ├── mcp_client.py               # stdio MCP 客户端、自动发现与 ToolRegistry 桥接
│   ├── events.py                   # 强类型事件流定义
│   ├── registry.py                 # Pydantic v2 / JSON Schema 工具注册表、校验与策略裁决
│   ├── engine.py                   # 事件驱动异步 Agent 引擎
│   └── tools/                      # 工具包（weather / search / fetch_url / email）
├── tests/                          # 100 个无网络异步单元测试、安全回归与本地 MCP 集成测试
├── .mcp.example.json               # stdio MCP Server 配置模板
├── DESIGN.md                       # 架构设计与安全不变量文档
├── ROADMAP.md                      # 项目演进路线图与版本规划
├── pyproject.toml                  # PEP 621 项目配置与工具链设置
├── requirements.txt
├── start.cmd                       # Windows CMD / 双击一键启动脚本
├── start.ps1                       # Windows PowerShell 一键启动脚本
└── start.sh                        # macOS / Linux 一键启动脚本
```

---

## 版本演进

| 阶段 | 版本 | 核心里程碑 |
| --- | --- | --- |
| M0–M4 | `v0.1.0` | 项目骨架、同步工具循环、Resend 发信确认、Tavily 搜索、Open-Meteo 天气与单测 |
| M5 | — | PEP 621 `pyproject.toml`、`ruff` + `pytest` 工程化与 GitHub Actions CI |
| M6 | `v0.2.0` | 事件驱动异步引擎、Streaming `tool_calls` 拼片、多工具并发、Pydantic v2 注册表与 Reasoning 清洗 |
| M7 | — | 上下文工程（原子分组 + 头尾截断 + 滚动摘要压缩）、Append-only JSONL 持久化与 `--resume` |
| M8 | `v0.3.0` | Turn/Span 结构化 Trace（`/trace` `/stats`）、Full Jitter 指数退避重试与 Doom-loop 熔断 |
| M9 | `v0.4.0` | 声明式风险策略引擎（`--policy`）、防逃逸数据边界隔离、4 层 SSRF 防护 `fetch_url` 与安全回归集 |
| M10 | `v0.5.0` | stdio MCP 客户端接入（`app/mcp_client.py`）、动态 JSON Schema 校验、命名空间与安全策略复用（`/mcp`） |

更多架构细节见 [DESIGN.md](DESIGN.md)，演进路线与后续规划见 [ROADMAP.md](ROADMAP.md)。
