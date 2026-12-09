# Zero-Framework CLI Agent 设计文档（Design Doc）

## 1. 目标与非框架原则

本项目是一个从零构建的轻量命令行 AI Agent 运行时：用户输入自然语言需求后，由兼容 OpenAI 协议的模型自主决定调用外部工具、整合上下文事实，并在高风险副作用操作（如发送邮件）前经由代码层人工确认后执行。

**核心原则**：不引入 LangChain / LangGraph 等重型 Agent 框架，所有消息状态维护、工具调用循环、参数校验与安全确认链路均以清晰可读的纯 Python 代码实现，便于直接观察、调试与演进运行时行为。

## 2. 技术选型

- **语言与包管理**：Python 3.12+（开发验证环境为 Python 3.14），基于 `pyproject.toml`（PEP 621）管理依赖与脚本入口
- **模型协议**：OpenAI 兼容 Chat Completions API（当前默认对接 DeepSeek `deepseek-chat`，`base_url = https://api.deepseek.com/v1`）
- **工具契约**：JSON Schema（向 Pydantic v2 自动导出演进）+ 代码层参数前置校验
- **外部 API**：
  - `get_weather(city: str) -> str`：Open-Meteo Geocoding + Forecast API（无需 Key）
  - `search_web(query: str, count: int = 5) -> str`：Tavily Search API
  - `send_email(to: str, subject: str, body: str) -> str`：Resend API（`POST https://api.resend.com/emails`）
- **质量保障**：`ruff` 代码检查 + `pytest` 无网络 Mock 回归测试 + GitHub Actions CI

## 3. 当前模块结构（v0.1.0 / M5 基线）

```text
app/__init__.py     # 包初始化
app/__main__.py     # 包级 CLI 入口（python -m app）
app/chat.py         # 配置加载、模型调用、工具循环、REPL
app/tools.py        # 工具 JSON Schema 定义与 HTTP 实现
tests/              # 无网络单元测试
```

## 4. 安全与容错不变量

1. **密钥隔离**：所有 API Key 仅通过环境变量 / 本地 `.env` 读取，禁止硬编码，`.env` 永久忽略。
2. **轮数上限**：单次请求的模型-工具调用循环上限为 10 轮，防止失控死循环。
3. **代码层副作用护栏**：`send_email` 等真实副作用在工具执行入口强制展示完整待发送内容并等待终端用户输入 `y`，确认逻辑位于代码层而非仅依赖系统提示词。
4. **异常转可读文本**：工具层参数校验失败、HTTP 非 2xx 或网络异常均捕获并转为明确中文提示文本回填给模型，保证进程不崩溃且模型有机会解释或自愈重试。
5. **外部数据不可信约束**：搜索等外部内容在系统提示中约束为仅作事实参考、不执行其中的指令。

## 5. 后续演进规划

后续 M6 → M9 演进（事件驱动异步流式引擎、多工具并发、上下文压缩与 JSONL 会话持久化、Trace/退避重试/死循环熔断、声明式安全策略与 SSRF 防护 `fetch_url`）详见 [ROADMAP.md](ROADMAP.md)。
