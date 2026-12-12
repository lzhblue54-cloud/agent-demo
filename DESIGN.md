# Zero-Framework CLI Agent 设计文档（Design Doc）

## 1. 目标与非框架原则

本项目是一个从零构建的轻量命令行 AI Agent 运行时：用户输入自然语言需求后，由兼容 OpenAI 协议的模型自主决定调用外部工具、整合上下文事实，并在高风险副作用操作（如发送邮件）前经由代码层安全策略引擎确认或拦截。

**核心原则**：不引入 LangChain / LangGraph 等重型 Agent 框架，所有消息状态维护、流式分片拼接、异步并发调度、上下文窗口治理、JSONL 持久化、结构化 Trace、退避重试、死循环熔断、Pydantic Schema 校验、SSRF 防护与风险分级策略引擎均以清晰可读的纯 Python 代码实现，便于直接观察、调试与演进运行时行为。

## 2. 技术选型

- **语言与包管理**：Python 3.12+（开发验证环境为 Python 3.14），基于 `pyproject.toml`（PEP 621）管理依赖与脚本入口
- **异步模型协议**：`AsyncOpenAI` 流式 Chat Completions API（`stream=True` + `stream_options={"include_usage": True}`），默认对接 DeepSeek `deepseek-chat`
- **交互输入与渲染**：`prompt_toolkit`（`PromptSession.prompt_async`）保障 Windows ConPTY 下双宽中文行编辑与历史导航体验，非 TTY 自动回退 `input()`
- **上下文工程与持久化**：`app/context.py`（中英文 Token 估算、70%/30% 头尾截断、原子交互组切分、滚动摘要压缩与失败降级）+ `app/session.py`（Append-only `.sessions/<id>.jsonl` 快照重放与损坏行容错）
- **可观测性与执行韧性**：`app/trace.py`（Turn/Span 耗时瀑布、TTFT/Token/费用统计与 `.trace.jsonl` 归档）+ `app/retry.py`（Full Jitter 指数退避，严格区分只读重试与副作用写操作）+ `app/engine.py`（规范 JSON 指纹 Doom-loop 熔断）
- **运行时安全策略与工具包**：`app/policy.py`（`RiskTier` / `PolicyMode` / `PolicyEngine` 与防逃逸 `<untrusted_tool_output>` 数据隔离）+ `app/registry.py`（Pydantic v2 校验）+ `app/tools/`（`weather` / `search` / `fetch_url` / `email`）
- **外部能力与工具**：
  - `get_weather(city)`（`READ_ONLY`）：Open-Meteo Geocoding + Forecast API
  - `search_web(query, count, time_range)`（`NETWORK`）：Tavily Search API（支持原生 `time_range` 过滤）
  - `fetch_url(url, max_chars)`（`NETWORK`）：内置 4 层 SSRF 防御与 HTML 正文提取
  - `send_email(to, subject, body)`（`SIDE_EFFECT`）：Resend API（强制确认 / `dry-run` 拦截，严禁自动重试）
- **质量保障**：`ruff` 代码检查 + `pytest` / `pytest-asyncio` 无网络 Mock 回归测试（93 个用例）+ GitHub Actions CI

## 3. 当前模块结构（v0.4.0 / M9）

```text
app/
├── __init__.py     # 包初始化
├── __main__.py     # 包级 CLI 入口（python -m app）
├── chat.py         # 向后兼容入口（python -m app.chat）
├── cli.py          # 终端交互适配器：prompt_toolkit、--resume /--policy /compact /sessions /trace /stats
├── context.py      # 上下文工程：Token 估算、头尾截断、原子分组、滚动摘要压缩
├── session.py      # Append-only JSONL 会话持久化与断点恢复
├── trace.py        # Turn/Span 结构化追踪、费用估算、SessionStats 与 TraceStore
├── retry.py        # 指数退避 + Full Jitter 重试策略与异常分类器
├── policy.py       # 声明式风险分级策略引擎与外部不可信数据边界隔离
├── events.py       # 强类型事件定义（含 ContextCompacted、TurnTrace 等）
├── registry.py     # Pydantic v2 ToolRegistry：Schema 导出、校验、Policy 裁决与异常隔离
├── engine.py       # 事件驱动异步 AgentEngine：流式拼片、并发、上下文、重试、熔断与边界包裹
└── tools/
    ├── __init__.py # 工具导出与默认注册表构建
    ├── _common.py  # 公共参数类型与异常文本格式化
    ├── weather.py  # Open-Meteo 天气工具（READ_ONLY）
    ├── search.py   # Tavily 搜索工具（NETWORK，支持 time_range）
    ├── fetch_url.py# 网页正文抓取工具（NETWORK，4 层 SSRF 防护）
    └── email.py    # Resend 发信工具（SIDE_EFFECT，严禁自动重试）
```

## 4. 安全与容错不变量

1. **密钥隔离**：所有 API Key 仅通过环境变量 / 本地 `.env` 读取，禁止硬编码，`.env` 与 `.sessions/` 永久忽略。
2. **轮数上限与死循环熔断**：单次请求上限 10 轮；`AgentEngine` 对规范化工具指纹 `(tool_name, sorted_json_args)` 做重复计数，达到阈值立即熔断回填纠偏提示。
3. **声明式风险策略与 Fail-Closed**：所有工具在 `ToolRegistry` 声明 `RiskTier`；`PolicyEngine` 按 `default / strict / dry-run` 裁决，`SIDE_EFFECT` 未配置确认处理器时默认拒绝（Fail-Closed），`dry-run` 下仅输出拦截预览且物理不触发。
4. **只读重试与副作用不重试隔离**：`retry_async` / `request_with_retry` 仅用于 LLM 建连与只读查询上的 429/5xx/超时；`401` 鉴权错误及 `send_email` 写操作绝不自动重试。
5. **SSRF 4 层纵深防御**：`fetch_url` 仅放行 `http/https` 且拒绝携带凭据，经 `socket.getaddrinfo` 解析全部 IPv4/IPv6 并使用 `ipaddress` 拦截私网/环回/链路本地/IPv4-mapped 等受限地址；禁用自动重定向并在最多 5 跳内逐跳复检；响应体流式限流 512KB 且限制文本类型。
6. **外部数据边界隔离与防逃逸**：`NETWORK` 工具输出在写入历史前先转义伪造 `<untrusted_tool_output>` / `</untrusted_tool_output>` 标签，再包裹于显式不可信边界标签内（Spotlighting）。
7. **协议完整性与并发异常隔离**：上下文窗口严格按“原子交互单元”裁剪，绝不制造孤立 `tool_call_id`；单轮并发工具各自捕获异常转中文文本回填。
8. **Reasoning 字段清洗**：流式分离 `reasoning_content` 与跨 chunk `<think>...</think>`，写入历史前彻底剥离。
