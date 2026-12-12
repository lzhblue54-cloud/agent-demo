"""Agent 运行时强类型事件与人工确认回调协议。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from .trace import TurnTrace

ApprovalHandler = Callable[[str, dict[str, object]], Awaitable[bool]]


@dataclass(frozen=True, slots=True)
class TokenDelta:
    """模型流式生成的普通可见文本增量。"""

    text: str


@dataclass(frozen=True, slots=True)
class ReasoningDelta:
    """推理模型流式生成的思考过程增量（不回填对话历史）。"""

    text: str


@dataclass(frozen=True, slots=True)
class ToolCallStart:
    """工具调用开始事件。"""

    call_id: str
    name: str
    arguments: str


@dataclass(frozen=True, slots=True)
class ApprovalRequired:
    """高风险工具触发人工确认前的通知事件。"""

    call_id: str
    name: str
    arguments: dict[str, object]


@dataclass(frozen=True, slots=True)
class ToolCallEnd:
    """工具调用完成事件。"""

    call_id: str
    name: str
    arguments: str
    result: str
    duration_ms: float
    ok: bool
    circuit_broken: bool = False


@dataclass(frozen=True, slots=True)
class ContextCompacted:
    """上下文窗口压缩完成事件。"""

    before_tokens: int
    after_tokens: int
    dropped_groups: int
    used_summary: bool


@dataclass(frozen=True, slots=True)
class TurnCompleted:
    """单轮用户请求处理完成事件。"""

    rounds: int
    ttft_ms: float | None
    total_ms: float
    content: str
    trace: TurnTrace | None = None


@dataclass(frozen=True, slots=True)
class ErrorEvent:
    """运行时错误事件。"""

    message: str
    error_type: str | None = None


AgentEvent = (
    TokenDelta
    | ReasoningDelta
    | ToolCallStart
    | ApprovalRequired
    | ToolCallEnd
    | ContextCompacted
    | TurnCompleted
    | ErrorEvent
)
