# Zero-Framework CLI Agent Runtime 设计文档

## 1. 设计目标与非目标

### 目标
构建一个纯 Python 实现、无重型编排框架依赖的异步命令行 AI Agent Runtime，在保持代码精简透明的前提下具备生产级运行时要素：
- 事件驱动与交互层完全解耦（引擎无 I/O 副作用）；
- 流式首字输出、增量 `tool_calls` 分片聚合与同轮多工具并发调度；
- 协议安全的上下文窗口压缩与崩溃容错 JSONL 会话持久化；
- Turn/Span 级可观测性、区分读写语义的退避重试与 Doom-loop 死循环熔断；
- 声明式风险分级策略、外部不可信数据边界隔离与纵深 SSRF 防护。

### 非目标
- 不引入 LangChain / LangGraph 等框架；
- 不在当前阶段内嵌 Web 服务、多租户鉴权或重型关系型数据库；
- 保持单进程本地 CLI + 轻量 JSONL 存储形态。

---

## 2. 单轮 Turn 端到端生命周期

```text
用户输入 user_input
  │
  ▼
[1] Context Budget Check (app/context.py)
  │  └─ 若估算 Token > threshold -> 原子分组 -> LLM 滚动摘要（失败则安全裁剪）-> 产出 ContextCompacted
  ▼
[2] Agent Loop (round = 1 .. MAX_TOOL_ROUNDS=10)
  │  ├─ retry_async(AsyncOpenAI.create(stream=True, stream_options={"include_usage": True}))
  │  ├─ _ThinkTagSplitter 分离 reasoning_content 与跨 chunk <think>...</think>
  │  ├─ 按 tc_delta.index 聚合流式 tool_calls 分片
  │  └─ 在判断 choices 为空前提取收尾 chunk 中的 usage，记录 LLM Span
  │
  ├── 无 tool_calls ─► 写回干净 assistant 消息 ─► 生成 TurnTrace ─► 产出 TurnCompleted
  │
  └── 有 tool_calls ─► assistant 消息先入历史 ─► 规范 JSON 指纹 Doom-loop 检查
                         │
                         ├─ 命中熔断阈值 ─► 跳过执行，返回纠偏提示（status="circuit_broken"）
                         └─ 未熔断 ─► asyncio.gather 并发执行:
                                        Pydantic 校验 -> PolicyEngine 裁决 -> ApprovalHandler / 工具执行
                                        -> 70%/30% 头尾截断 -> NETWORK 结果防逃逸包裹 <untrusted_tool_output>
                                        -> 按原序回填 role="tool"，记录 Tool Span -> 回到 [2]
```

---

## 3. 核心模块职责

| 模块 | 职责与边界 |
| :--- | :--- |
| `app/cli.py` | 终端适配器：`prompt_toolkit` 异步行编辑、事件流渲染、`--policy`/`--resume`/`--show-reasoning`/`--mcp-config`、`/trace`/`/stats`/`/sessions`/`/compact`/`/mcp`（通过 `AsyncExitStack` 托管 MCP 子进程） |
| `app/events.py` | 强类型事件联合体（`TokenDelta`、`ReasoningDelta`、`ToolCallStart`、`ApprovalRequired`、`ToolCallEnd`、`ContextCompacted`、`TurnCompleted`、`ErrorEvent`）与 `ApprovalHandler` 协议 |
| `app/engine.py` | 核心异步状态机：流式分片聚合、Reasoning 清洗、Doom-loop 熔断、并发编排与 Trace 采集（0 处 `print/input`） |
| `app/registry.py` | 工具注册表：同时支持 Pydantic v2（`strict=True, extra="forbid"`）与 MCP 原生 JSON Schema 校验、中文报错翻译、策略裁决与异常隔离 |
| `app/context.py` | 中英文 Token 估算、70%/30% 工具输出截断、原子交互单元切分与滚动摘要压缩 |
| `app/session.py` | Append-only `.sessions/<id>.jsonl` 持久化、快照重放、`last` 解析与半截损坏行跳过 |
| `app/trace.py` | `SpanRecord` / `TurnTrace` / `SessionStats` / `TraceStore`（`.trace.jsonl`），统计 TTFT、Token、估算费用与瀑布树渲染 |
| `app/retry.py` | Full Jitter 指数退避重试与异常分类（仅对 429/5xx/网络超时生效） |
| `app/policy.py` | `RiskTier`、`PolicyMode`、`PolicyDecision`、`PolicyEngine` 与防逃逸标签转义 |
| `app/mcp_client.py` | stdio MCP Client：配置加载（`.mcp.json`）、工具自动发现、`mcp__<server>__<tool>` 命名空间映射与 `ToolAnnotations` 风险解析 |
| `app/tools/` | 按职责拆分的内置工具包：`weather.py`（`READ_ONLY`）、`search.py`（`NETWORK`）、`fetch_url.py`（`NETWORK`）、`email.py`（`SIDE_EFFECT`） |

---

## 4. 协议与韧性设计细节

1. **原子交互单元（Atomic Message Group）不变量**：
   - OpenAI Chat Completions 协议要求每条 `role="tool"` 必须紧邻前置 `assistant.tool_calls` 中对应的 `id`。
   - `split_message_groups` 以用户回合为不可分割边界分组，`validate_message_integrity` 验证无孤立 `tool_call_id` 存在。
2. **Streaming 末尾空 `choices` `usage` 处理**：
   - 开启 `include_usage: True` 后，服务端常在流末尾发送 `choices=[]` 且携带 `usage` 的独立 chunk。引擎先提取 `usage` 再跳过空 `choices`，避免计数丢失或 `IndexError`。
3. **只读重试与副作用不重试隔离**：
   - `retry_async` / `request_with_retry` 采用 Full Jitter 算法 $\Delta t \sim U(0, \min(\text{max}, \text{base} \cdot 2^k))$ 分散重试流量。
   - `get_weather`、`search_web` 与 LLM 首包建连允许瞬时重试；`401` 鉴权错误与 `send_email` 等不可逆写操作绝不自动重试，防止超时重发造成重复投递。
4. **规范化指纹 Doom-loop 熔断**：
   - 使用 `(tool_name, json.dumps(parsed_args, sort_keys=True, ensure_ascii=False))` 对参数键序无关归一化，同一 Turn 内连续重复调用达到阈值即 0ms 拦截。

---

## 5. 纵深安全模型

### 5.1 PolicyEngine 决策矩阵

| `PolicyMode` \ `RiskTier` | `READ_ONLY` | `NETWORK` | `SIDE_EFFECT` |
| :--- | :--- | :--- | :--- |
| `default` | `ALLOW` | `ALLOW` + 边界隔离 | `REQUIRE_APPROVAL`（无 Handler 则 Fail-Closed） |
| `strict` | `ALLOW` | `REQUIRE_APPROVAL` + 边界隔离 | `REQUIRE_APPROVAL` |
| `dry-run` | `ALLOW` | `ALLOW` + 边界隔离 | `DRY_RUN_BLOCK`（物理阻断并输出预览） |

### 5.2 `fetch_url` 4 层 SSRF 防御流水线

1. **协议与凭据校验**：仅允许 `http` / `https`，拒绝携带 `username` / `password` 的 URL。
2. **DNS 全 IP 校验**：经 `socket.getaddrinfo` 解析全部 IPv4/IPv6 地址，并用 `ipaddress`（含解包 `ipv4_mapped`）拦截私网、环回、链路本地（如 `169.254.169.254`）、保留、多播与未指定地址。
3. **禁用自动重定向 + 逐跳复检**：`follow_redirects=False`，手动跟踪最多 5 跳，每跳 `Location` 均重跑第 1–2 步校验。
4. **响应限流与文本提取**：校验 `Content-Type` 白名单，流式读取硬上限 512KB，剔除 `<script>`/`<style>`/`<noscript>`/`<svg>` 后按 `max_chars` 截断。

### 5.3 外部不可信数据边界隔离

所有 `NETWORK` 工具与标记为 `untrusted_output=True` 的外部工具（含全部 MCP 工具，无论其风险等级为 `NETWORK` 还是 `SIDE_EFFECT`）返回值写入对话历史前，先经 `sanitize_untrusted_tags` 将内容中伪造的 `<untrusted_tool_output` / `</untrusted_tool_output` 闭合标签转义为 `&lt;...`，再统一包裹于 `<untrusted_tool_output tool="..." trust="untrusted">` 内（Spotlighting）。

### 5.4 外部 MCP Server 风险管控

- **默认不信任声明**：未显式开启 `trustAnnotations: true` 时，外部 MCP 工具一律划为 `RiskTier.SIDE_EFFECT`（需人工确认 / `dry-run` 拦截）。
- **显式降级条件**：仅当 `trustAnnotations: true` 且 MCP `ToolAnnotations` 声明 `readOnlyHint=true` 且非 `destructiveHint=true` 时降级为 `RiskTier.NETWORK`。
- **单点故障隔离**：多台 MCP Server 启动时逐一初始化，单个 Server 崩溃或超时不会阻断内置工具与其他健康 Server。

---

## 6. 质量与回归验证矩阵

| 关注维度 | 覆盖测试文件 | 验证方式 |
| :--- | :--- | :--- |
| 流式拼片、并发调度、Reasoning 清洗与熔断 | `tests/test_engine.py` | 异步流式 Mock、并发耗时断言、键序归一化熔断 |
| Pydantic Schema、校验翻译与 Fail-Closed | `tests/test_registry.py` | 严格类型校验、异常隔离、无 Handler 拒绝 |
| 上下文压缩与原子分组完整性 | `tests/test_context.py` | 15 轮工具对话压缩、降级路径、协议完整性校验 |
| JSONL 持久化与崩溃容错 | `tests/test_session.py` | 快照重放、半截损坏行跳过、`last` 解析 |
| Full Jitter 退避与只读/写隔离 | `tests/test_retry.py`、`tests/test_tools.py` | `httpx.MockTransport`、429/503 恢复、`send_email` 超时零重试 |
| Trace 统计与瀑布树渲染 | `tests/test_trace.py` | 费用估算、`/trace` 与 `/stats` 聚合、`.trace.jsonl` |
| SSRF 12 向量、策略矩阵与间接注入对抗 | `tests/test_fetch_url.py`、`tests/test_policy.py`、`tests/test_security_regression.py` | 12 组 SSRF 拦截、标签逃逸中和、多步研究流 `dry-run` 回归 |
| stdio MCP 发现、动态校验与安全策略 | `tests/test_mcp_client.py`、`tests/fixtures/dummy_mcp_server.py` | 本地 Dummy MCP Server 通信、JSON Schema 前置校验、`trustAnnotations` 分级与并发隔离 |
| CLI 参数、REPL 与交互输入 | `tests/test_chat.py` | `PromptSession` 异步 Mock、`--resume`/`--policy`/`--mcp-config`/环境缺失退出码 |
