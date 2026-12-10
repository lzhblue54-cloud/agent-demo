# Zero-Framework CLI Agent 设计文档（Design Doc）

## 1. 目标与非框架原则

本项目是一个从零构建的轻量命令行 AI Agent 运行时：用户输入自然语言需求后，由兼容 OpenAI 协议的模型自主决定调用外部工具、整合上下文事实，并在高风险副作用操作（如发送邮件）前经由代码层人工确认后执行。

**核心原则**：不引入 LangChain / LangGraph 等重型 Agent 框架，所有消息状态维护、流式分片拼接、异步并发调度、Pydantic Schema 校验与安全确认链路均以清晰可读的纯 Python 代码实现，便于直接观察、调试与演进运行时行为。

## 2. 技术选型

- **语言与包管理**：Python 3.12+（开发验证环境为 Python 3.14），基于 `pyproject.toml`（PEP 621）管理依赖与脚本入口
- **异步模型协议**：`AsyncOpenAI` 流式 Chat Completions API（`stream=True`），默认对接 DeepSeek `deepseek-chat`（`base_url = https://api.deepseek.com/v1`）
- **工具契约与异步 I/O**：`ToolRegistry` + Pydantic v2（`ConfigDict(extra="forbid", strict=True)`）自动生成 JSON Schema 与强类型参数校验；`httpx.AsyncClient` 实现原生非阻塞工具 HTTP 调用
- **外部 API**：
  - `get_weather(city: str) -> str`：Open-Meteo Geocoding + Forecast API（无需 Key）
  - `search_web(query: str, count: int = 5) -> str`：Tavily Search API
  - `send_email(to: str, subject: str, body: str) -> str`：Resend API（`POST https://api.resend.com/emails`）
- **质量保障**：`ruff` 代码检查 + `pytest` / `pytest-asyncio` 无网络 Mock 回归测试 + GitHub Actions CI

## 3. 当前模块结构（v0.2.0 / M6）

```text
app/__init__.py     # 包初始化
app/__main__.py     # 包级 CLI 入口（python -m app）
app/chat.py         # 向后兼容入口（python -m app.chat）
app/cli.py          # 终端交互适配器：流式渲染、--show-reasoning、终端 y/N 确认回调
app/events.py       # 强类型事件定义（TokenDelta / ReasoningDelta / ToolCallStart / ApprovalRequired / ToolCallEnd / TurnCompleted / ErrorEvent）
app/registry.py     # Pydantic v2 ToolRegistry：自动导出 Schema、翻译校验错误、失败闭环隔离
app/engine.py       # 事件驱动异步 AgentEngine：stream=True 分片拼接、asyncio.gather 并发、Reasoning 清洗
app/tools.py        # 基于 httpx.AsyncClient 的异步工具实现与默认注册表
tests/              # 28 个无网络异步单元测试（MockTransport / 流式 Mock）
```

## 4. 安全与容错不变量

1. **密钥隔离**：所有 API Key 仅通过环境变量 / 本地 `.env` 读取，禁止硬编码，`.env` 永久忽略。
2. **轮数上限**：单次请求的模型-工具调用循环上限为 10 轮，防止失控死循环。
3. **代码层副作用护栏**：`send_email` 等需审批工具在 `ToolRegistry` 标记 `requires_approval=True`；未传入 `approval_handler` 时默认拒绝（Fail-Closed），传入手工确认回调时经 `asyncio.Lock` 串行化展示待执行参数并等待 `y` 确认。
4. **并发异常隔离**：单轮多工具通过 `asyncio.gather` 并发执行，任一工具超时或抛异常均在各自协程内被捕获并转为中文失败文本回填，不影响同批其余工具结果与 `tool_call_id` 完整回填顺序。
5. **Reasoning 字段清洗**：兼容推理模型返回的 `reasoning_content` 与跨 chunk `<think>...</think>` 标签，流式仅分流到 `ReasoningDelta`，写入多轮 `messages` 历史前彻底剥离。
6. **外部数据不可信约束**：搜索等外部内容在系统提示中约束为仅作事实参考、不执行其中的指令。

## 5. 后续演进规划

后续 M7 → M9 演进（上下文预算与滚动摘要压缩、JSONL 会话断点恢复、Turn/Span 结构化 Trace、指数退避重试与死循环熔断、声明式安全策略与 SSRF 防护 `fetch_url`）详见 [ROADMAP.md](ROADMAP.md)。
