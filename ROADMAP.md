# 项目演进路线图（Roadmap）

本文档记录 `agent-demo` 从初始同步命令行原型（`v0.1.0`）演进至事件驱动、可观测、带纵深安全边界并支持 MCP 协议扩展的异步 Agent Runtime（`v0.5.0`）的完整里程碑与后续扩展方向。

---

## 1. 版本演进总览

| 阶段 | 分支 / 版本 | 核心主题 | 状态 |
| :--- | :--- | :--- | :--- |
| **M0–M4** | `main` (`v0.1.0`) | 同步工具调用循环、Resend 发信确认、Tavily 搜索、Open-Meteo 天气、Mock 单测 | 已完成 |
| **M5** | `chore/m5-repo-hygiene` | PEP 621 `pyproject.toml`、`ruff` + `pytest` 工程化与 GitHub Actions CI | 已完成 |
| **M6** | `feat/m6-async-engine` (`v0.2.0`) | 事件驱动异步引擎、Streaming `tool_calls` 拼片、多工具并发、Pydantic v2、Reasoning 清洗 | 已完成 |
| **M7** | `feat/m7-context-session` | 上下文工程（原子分组 + 头尾截断 + 滚动摘要压缩）、Append-only JSONL 持久化 | 已完成 |
| **M8** | `feat/m8-trace-reliability` (`v0.3.0`) | Turn/Span 结构化 Trace（`/trace` `/stats`）、Full Jitter 指数退避重试与 Doom-loop 熔断 | 已完成 |
| **M9** | `feat/m9-policy-fetch` (`v0.4.0`) | 声明式风险策略引擎（`--policy`）、防逃逸数据边界隔离、4 层 SSRF 防护 `fetch_url` 与安全回归 | 已完成 |
| **M10** | `feat/m10-mcp-client` (`v0.5.0`) | stdio MCP 客户端接入、动态 JSON Schema 校验、命名空间与安全策略复用（`/mcp`） | 已完成 |

---

## 2. 已完成里程碑验收记录（M5 → M10）

### M5：工程基建与 CI 自动化
- [x] 建立 PEP 621 [pyproject.toml](pyproject.toml)，分离运行时依赖与 `dev` 工具链，提供 `agent-chat` 命令入口。
- [x] 配置 `.github/workflows/ci.yml`（Python 3.12 / 3.13 矩阵自动执行 `ruff check .` 与 `pytest -v`）。
- [x] 整理架构设计文档 [DESIGN.md](DESIGN.md) 与 [README.md](README.md)，冻结 `v0.1.0` 基线标签。

### M6：事件驱动异步引擎与多工具并发（`v0.2.0`）
- [x] 拆出 `app/events.py`、`app/registry.py`、`app/engine.py`、`app/cli.py`，确保核心引擎与注册表 0 处 `print()` / `input()`。
- [x] 实现 `AsyncOpenAI(stream=True)` 下按 `tc_delta.index` 聚合分片 `tool_calls`，并剔除 `reasoning_content` 与跨 chunk `<think>...</think>`。
- [x] 迁移至原生 `httpx.AsyncClient` 与 `asyncio.gather` 并发调度：4 工具同轮模拟场景下耗时由串行 `735.2 ms` 降至并发 **`263.9 ms`**（加速 **`2.79x`**，延迟降低 **`64.1%`**）。

### M7：上下文工程与 JSONL 断点续聊
- [x] 实现原子交互单元切分（`split_message_groups`）与协议完整性校验（`validate_message_integrity`），杜绝裁剪出孤立 `tool_call_id`。
- [x] 实现工具输出 70%/30% 头尾截断与滚动摘要压缩（失败自动降级）：15 轮含工具调用长对话由 `6410` tokens 压缩至 **`1347` tokens**（节省 **`79.0%`**）。
- [x] 基于 Append-only `.sessions/<id>.jsonl` 实现会话持久化和损坏行容错，提供 `--resume <id|last>`、`/sessions`、`/compact`。

### M8：结构化 Trace 可观测性与执行韧性（`v0.3.0`）
- [x] 实现 `app/trace.py` 与 `stream_options={"include_usage": True}` 末尾空 `choices` chunk 解析，支持 `/trace` 瀑布树、`/stats` 汇总与 `.trace.jsonl` 归档。
- [x] 实现 Full Jitter 指数退避重试（`app/retry.py`），严格限定仅对 LLM 建连及只读查询重试，对 `401` 与 `send_email` 保持零自动重试。
- [x] 实现规范 JSON 指纹 Doom-loop 死循环熔断，重复调用第 2 次 0ms 拦截并回填纠偏提示。

### M9：声明式策略引擎、边界隔离与 SSRF 防护（`v0.4.0`）
- [x] 新增 `app/policy.py`，按 `READ_ONLY` / `NETWORK` / `SIDE_EFFECT` 与 `--policy default|strict|dry-run` 统一裁决，并对 `NETWORK` 输出进行防逃逸 `<untrusted_tool_output>` 包裹。
- [x] 将工具层拆分为 `app/tools/` 子包并新增 `fetch_url`，在 12 组 SSRF 绕过向量（`127.0.0.1`、`[::1]`、`::ffff:127.0.0.1`、`169.254.169.254`、DNS 私网解析、`302` 跳转元数据、`file://` 等）上实现 **12/12（100%）** 拦截。
- [x] 3 组间接提示词注入 + 标签逃逸对抗测试实现 **3/3（100%）** 物理拦截；全量 **93 个**无网络单测与 `ruff check .` 全部通过。

### M10：stdio MCP 客户端与安全策略桥接（`v0.5.0`）
- [x] 新增 `app/mcp_client.py`（基于官方 `mcp` SDK `stdio_client` + `ClientSession`），支持 `.mcp.json` / `--mcp-config` 解析、`mcp__<server>__<tool>` 命名空间映射与单点故障隔离。
- [x] 扩展 `app/registry.py`（`ToolSpec.json_schema` 与 `untrusted_output`）、`app/policy.py`（`should_wrap_untrusted` 支持 `untrusted_output=True`）及 `app/engine.py`，复用动态 JSON Schema 前置校验与 `<untrusted_tool_output>` 防逃逸包裹。
- [x] 在 `app/cli.py` 引入 `AsyncExitStack` 托管 MCP 子进程生命周期并新增 `/mcp` 命令；新增本地无外网 `tests/fixtures/dummy_mcp_server.py` 与 `tests/test_mcp_client.py`，全量 **100 个**测试与 `ruff check .` 全部通过。

---

## 3. Git 工程规范

- **分支策略**：每个特性或修复独立拉取分支（`feat/*` / `fix/*` / `docs/*`），通过 `ruff check .` 与全量 `pytest` 后以 `--no-ff` 合回 `main`。
- **提交与标签**：遵循 Conventional Commits（`feat:` / `fix:` / `test:` / `docs:` / `chore:`），里程碑版本打语义化带注解标签（`v0.1.0` → `v0.5.0`）。

---

## 4. 后续可选扩展方向

- **Streamable HTTP / SSE MCP Transport**：在 `app/mcp_client.py` 之上扩展远程 HTTP/SSE MCP Server 连接与鉴权支持。
- **多模型 Live Eval 套件**：面向多款兼容 OpenAI 协议的模型运行统一基准评测集，横向对比工具选择准确率、延迟与抗间接提示词注入表现。
