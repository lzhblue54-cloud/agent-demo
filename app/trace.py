"""结构化 Trace 可观测性：Turn/Span 耗时瀑布、Token/费用估算与 JSONL 归档。"""

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

MODEL_PRICING_PER_1M_USD: dict[str, tuple[float, float]] = {
    "deepseek-chat": (0.27, 1.10),
    "deepseek-reasoner": (0.55, 2.19),
}
_DEFAULT_PRICING_PER_1M_USD = (0.27, 1.10)


def estimate_cost_usd(
    model: str, prompt_tokens: int, completion_tokens: int
) -> float:
    """按模型百万 Token 单价估算单次交互费用（美元）。"""
    in_price, out_price = MODEL_PRICING_PER_1M_USD.get(
        model, _DEFAULT_PRICING_PER_1M_USD
    )
    return (prompt_tokens * in_price + completion_tokens * out_price) / 1_000_000


@dataclass(frozen=True, slots=True)
class SpanRecord:
    """单次 LLM 调用或工具执行的耗时与状态跨度。"""

    kind: Literal["llm", "tool"]
    name: str
    start_offset_ms: float
    duration_ms: float
    status: Literal["ok", "error", "denied", "circuit_broken"]
    detail: str = ""
    retries: int = 0

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class TurnTrace:
    """单轮用户请求完整链路追踪记录。"""

    turn_index: int
    model: str
    rounds: int
    ttft_ms: float | None
    total_ms: float
    prompt_tokens: int
    completion_tokens: int
    estimated_cost_usd: float
    compacted: bool
    circuit_breaks: int
    spans: tuple[SpanRecord, ...]

    def to_dict(self) -> dict[str, object]:
        payload = asdict(self)
        payload["spans"] = [span.to_dict() for span in self.spans]
        return payload


class SessionStats:
    """会话级运行指标聚合与终端格式化视图（/stats 与 /trace）。"""

    def __init__(self) -> None:
        self.traces: list[TurnTrace] = []

    def record(self, trace: TurnTrace) -> None:
        self.traces.append(trace)

    @property
    def turns(self) -> int:
        return len(self.traces)

    @property
    def llm_calls(self) -> int:
        return sum(
            1
            for trace in self.traces
            for span in trace.spans
            if span.kind == "llm"
        )

    @property
    def tool_calls(self) -> int:
        return sum(
            1
            for trace in self.traces
            for span in trace.spans
            if span.kind == "tool"
        )

    @property
    def successful_tool_calls(self) -> int:
        return sum(
            1
            for trace in self.traces
            for span in trace.spans
            if span.kind == "tool" and span.status == "ok"
        )

    @property
    def circuit_breaks(self) -> int:
        return sum(trace.circuit_breaks for trace in self.traces)

    @property
    def prompt_tokens(self) -> int:
        return sum(trace.prompt_tokens for trace in self.traces)

    @property
    def completion_tokens(self) -> int:
        return sum(trace.completion_tokens for trace in self.traces)

    @property
    def estimated_cost_usd(self) -> float:
        return sum(trace.estimated_cost_usd for trace in self.traces)

    @property
    def avg_ttft_ms(self) -> float | None:
        ttfts = [t.ttft_ms for t in self.traces if t.ttft_ms is not None]
        if not ttfts:
            return None
        return sum(ttfts) / len(ttfts)

    @property
    def tool_success_rate(self) -> float | None:
        if self.tool_calls == 0:
            return None
        return (self.successful_tool_calls / self.tool_calls) * 100

    @property
    def last_trace(self) -> TurnTrace | None:
        return self.traces[-1] if self.traces else None

    def format_stats(self) -> str:
        """格式化当前会话的累计观测指标（/stats）。"""
        if not self.traces:
            return "暂无运行统计（请先发起至少一轮对话）"

        total_tokens = self.prompt_tokens + self.completion_tokens
        ttft_str = (
            f"{self.avg_ttft_ms:.0f}ms" if self.avg_ttft_ms is not None else "N/A"
        )
        rate_str = (
            f"{self.tool_success_rate:.1f}% ({self.successful_tool_calls}/{self.tool_calls})"
            if self.tool_success_rate is not None
            else "N/A (0 次调用)"
        )
        return "\n".join(
            [
                f"会话统计（共 {self.turns} 轮 | 模型 {self.traces[-1].model}）：",
                (
                    f"- Tokens: {total_tokens} "
                    f"(prompt={self.prompt_tokens}, completion={self.completion_tokens})"
                ),
                f"- 估算费用: ${self.estimated_cost_usd:.6f}",
                f"- 平均 TTFT: {ttft_str} | LLM 调用: {self.llm_calls} 次",
                f"- 工具调用成功率: {rate_str} | 死循环熔断: {self.circuit_breaks} 次",
            ]
        )

    def format_last_trace(self) -> str:
        """格式化最近一轮的调用耗时瀑布树（/trace）。"""
        trace = self.last_trace
        if trace is None:
            return "暂无链路追踪记录（请先发起至少一轮对话）"

        ttft_str = f"{trace.ttft_ms:.0f}ms" if trace.ttft_ms is not None else "N/A"
        header = (
            f"Turn #{trace.turn_index} | 总耗时 {trace.total_ms:.0f}ms | "
            f"TTFT {ttft_str} | 轮次 {trace.rounds} | "
            f"Tokens: {trace.prompt_tokens} in / {trace.completion_tokens} out | "
            f"估算费用 ${trace.estimated_cost_usd:.6f}"
        )
        if trace.compacted:
            header += " | [已压缩]"
        if trace.circuit_breaks:
            header += f" | [熔断 {trace.circuit_breaks} 次]"

        lines = [header]
        total_spans = len(trace.spans)
        for idx, span in enumerate(trace.spans):
            branch = "└─" if idx == total_spans - 1 else "├─"
            retry_note = f" retries={span.retries}" if span.retries else ""
            detail_note = f"  {span.detail}" if span.detail else ""
            lines.append(
                f"  {branch} [{span.kind:<4}] {span.name:<14} "
                f"+{span.start_offset_ms:>5.0f}ms  {span.duration_ms:>5.0f}ms  "
                f"{span.status}{retry_note}{detail_note}"
            )
        return "\n".join(lines)


class TraceStore:
    """将每轮 TurnTrace 以 Append-only JSONL 落盘到会话目录。"""

    def __init__(self, sessions_dir: Path | None = None) -> None:
        self.sessions_dir = (
            sessions_dir
            or Path(__file__).resolve().parent.parent / ".sessions"
        )

    def trace_path(self, session_id: str) -> Path:
        if not session_id or any(sep in session_id for sep in ("/", "\\", "..")):
            raise ValueError(f"非法会话 ID: {session_id}")
        return self.sessions_dir / f"{session_id}.trace.jsonl"

    def append_trace(self, session_id: str, trace: TurnTrace) -> Path:
        path = self.trace_path(session_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
            **trace.to_dict(),
        }
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        return path
