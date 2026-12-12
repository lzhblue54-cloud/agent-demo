# Zero-Framework CLI Agent 设计文档（Design Doc）

## 1. 目标与非框架原则

本项目是一个从零构建的轻量命令行 AI Agent 运行时：用户输入自然语言需求后，由兼容 OpenAI 协议的模型自主决定调用外部工具、整合上下文事实，并在高风险副作用操作（如发送邮件）前经由代码层人工确认后执行。

**核心原则**：不引入 LangChain / LangGraph 等重型 Agent 框架，所有消息状态维护、流式分片拼接、异步并发调度、上下文窗口治理、JSONL 持久化、结构化 Trace、退避重试、死循环熔断、Pydantic Schema 校验与安全确认链路均以清晰可读的纯 Python 代码实现，便于直接观察、调试与演进运行时行为。

## 2. 技术选型

- **语言与包管理**：Python 3.12+（开发验证环境为 Python 3.14），基于 `pyproject.toml`（PEP 621）管理依赖与脚本入口
- **异步模型协议**：`AsyncOpenAI` 流式 Chat Completions API（`stream=True` + `stream_options={"include_usage": True}`），默认对接 DeepSeek `deepseek-chat`
- **交互输入与渲染**：`prompt_toolkit`（`PromptSession.prompt_async`）保障 Windows ConPTY 下双宽中文行编辑与历史导航体验，非 TTY 自动回退 `input()`
- **上下文工程与持久化**：`app/context.py`（中英文 Token 估算、70%/30% 头尾截断、原子交互组切分、滚动摘要压缩与失败降级）+ `app/session.py`（Append-only `.sessions/<id>.jsonl` 快照重放与损坏行容错）
- **可观测性与执行韧性**：`app/trace.py`（Turn/Span 耗时瀑布、TTFT/Token/费用统计与 `.trace.jsonl` 归档）+ `app/retry.py`（Full Jitter 指数退避，严格区分只读重试与副作用写操作）+ `app/engine.py`（规范 JSON 指纹 Doom-loop 熔断）
- **工具契约与异步 I/O**：`ToolRegistry` + Pydantic v2（`ConfigDict(extra="forbid", strict=True)`）自动生成 JSON Schema 与强类型参数校验；`httpx.AsyncClient` 实现原生非阻塞工具 HTTP 调用
- **外部 API**：
  - `get_weather(city: str) -> str`：Open-Meteo Geocoding + Forecast API（无需 Key，只读支持瞬时重试）
  - `search_web(query: str, count: int = 5) -> str`：Tavily Search API（只读支持瞬时重试）
  - `send_email(to: str, subject: str, body: str) -> str`：Resend API（副作用写操作，**严禁自动重试**）
- **质量保障**：`ruff` 代码检查 + `pytest` / `pytest-asyncio` 无网络 Mock 回归测试 + GitHub Actions CI

## 3. 当前模块结构（v0.3.0 / M8）

```text
app/__init__.py     # 包初始化
app/__main__.py     # 包级 CLI 入口（python -m app）
app/chat.py         # 向后兼容入口（python -m app.chat）
app/cli.py          # 终端交互适配器：prompt_toolkit、流式渲染、--resume /compact /sessions /trace /stats
app/context.py      # 上下文工程：Token 估算、头尾截断、原子分组、滚动摘要压缩
app/session.py      # Append-only JSONL 会话持久化与断点恢复
app/trace.py        # Turn/Span 结构化追踪、费用估算、SessionStats 与 TraceStore
app/retry.py        # 指数退避 + Full Jitter 重试策略与异常分类器
app/events.py       # 强类型事件定义（含 ContextCompacted、TurnTrace 绑定等）
app/registry.py     # Pydantic v2 ToolRegistry：自动导出 Schema、翻译校验错误、失败闭环隔离
app/engine.py       # 事件驱动异步 AgentEngine：流式拼片、并发调度、上下文治理、重试与 Doom-loop 熔断
app/tools.py        # 基于 httpx.AsyncClient 的异步工具实现与默认注册表
tests/              # 61 个无网络异步单元测试（MockTransport / 流式 Mock / tmp_path）
```

## 4. 安全与容错不变量

1. **密钥隔离**：所有 API Key 仅通过环境变量 / 本地 `.env` 读取，禁止硬编码，`.env` 与 `.sessions/` 永久忽略。
2. **轮数上限与死循环熔断**：单次请求上限 10 轮；`AgentEngine` 对规范化工具指纹 `(tool_name, sorted_json_args)` 做重复计数，达到阈值立即熔断回填纠偏提示，避免无效空跑。
3. **只读重试与副作用不重试隔离**：`retry_async` / `request_with_retry` 仅用于 LLM 建连与 `get_weather`/`search_web` 等只读操作上的 429/5xx/超时；`401` 鉴权错误及 `send_email` 等不可逆写操作**绝不自动重试**，防止重复发信。
4. **代码层副作用护栏**：`send_email` 等需审批工具在 `ToolRegistry` 标记 `requires_approval=True`；未传入 `approval_handler` 时默认拒绝（Fail-Closed），传入手工确认回调时经 `asyncio.Lock` 串行化展示待执行参数并等待 `y` 确认。
5. **并发异常隔离**：单轮多工具通过 `asyncio.gather` 并发执行，任一工具超时或抛异常均在各自协程内被捕获并转为中文失败文本回填，不影响同批其余工具结果与 `tool_call_id` 完整回填顺序。
6. **协议完整性不变量**：上下文窗口裁剪与滚动摘要压缩严格以“原子交互单元”为边界，`assistant(tool_calls)` 与其对应的 `role="tool"` 消息永不被拆散，压缩失败自动安全降级，确保不触发孤立 `tool_call_id` 400 错误。
7. **Reasoning 字段清洗**：兼容推理模型返回的 `reasoning_content` 与跨 chunk `<think>...</think>` 标签，流式仅分流到 `ReasoningDelta`，写入多轮 `messages` 历史前彻底剥离。
8. **外部数据不可信约束**：搜索等外部内容在系统提示中约束为仅作事实参考、不执行其中的指令。

## 5. 后续演进规划

M9（声明式风险分级策略引擎、外部数据边界标签隔离、带 SSRF 纵深防御的 `fetch_url` 工具与安全回归验证，封版 `v0.4.0`）详见 [ROADMAP.md](ROADMAP.md)。
