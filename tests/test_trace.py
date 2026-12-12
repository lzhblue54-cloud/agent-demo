"""结构化 Trace、费用估算、SessionStats 与 TraceStore 单元测试。"""

import json
from pathlib import Path

from app.trace import (
    SessionStats,
    SpanRecord,
    TraceStore,
    TurnTrace,
    estimate_cost_usd,
)


def test_estimate_cost_usd_for_deepseek_models() -> None:
    chat_cost = estimate_cost_usd("deepseek-chat", 1_000_000, 1_000_000)
    reasoner_cost = estimate_cost_usd("deepseek-reasoner", 1_000_000, 1_000_000)
    assert round(chat_cost, 4) == 1.37
    assert round(reasoner_cost, 4) == 2.74


def test_session_stats_aggregates_metrics_and_formats_waterfall_and_stats() -> None:
    stats = SessionStats()
    assert "暂无运行统计" in stats.format_stats()
    assert "暂无链路追踪记录" in stats.format_last_trace()

    t1 = TurnTrace(
        turn_index=1,
        model="deepseek-chat",
        rounds=2,
        ttft_ms=220.0,
        total_ms=850.0,
        prompt_tokens=300,
        completion_tokens=100,
        estimated_cost_usd=estimate_cost_usd("deepseek-chat", 300, 100),
        compacted=False,
        circuit_breaks=0,
        spans=(
            SpanRecord("llm", "round-1", 0.0, 220.0, "ok", "in=150, out=30", retries=1),
            SpanRecord("tool", "get_weather", 221.0, 180.0, "ok", '{"city": "北京"}'),
            SpanRecord("llm", "round-2", 402.0, 448.0, "ok", "in=150, out=70"),
        ),
    )
    t2 = TurnTrace(
        turn_index=2,
        model="deepseek-chat",
        rounds=2,
        ttft_ms=180.0,
        total_ms=420.0,
        prompt_tokens=200,
        completion_tokens=50,
        estimated_cost_usd=estimate_cost_usd("deepseek-chat", 200, 50),
        compacted=True,
        circuit_breaks=1,
        spans=(
            SpanRecord("llm", "round-1", 0.0, 180.0, "ok", "in=100, out=20"),
            SpanRecord("tool", "get_weather", 181.0, 0.0, "circuit_broken", '{"city": "火星"}'),
            SpanRecord("llm", "round-2", 182.0, 238.0, "ok", "in=100, out=30"),
        ),
    )
    stats.record(t1)
    stats.record(t2)

    assert stats.turns == 2
    assert stats.llm_calls == 4
    assert stats.tool_calls == 2
    assert stats.successful_tool_calls == 1
    assert stats.circuit_breaks == 1
    assert stats.avg_ttft_ms == 200.0
    assert stats.tool_success_rate == 50.0

    stats_text = stats.format_stats()
    assert "Tokens: 650 (prompt=500, completion=150)" in stats_text
    assert "平均 TTFT: 200ms" in stats_text
    assert "工具调用成功率: 50.0% (1/2) | 死循环熔断: 1 次" in stats_text

    waterfall = stats.format_last_trace()
    assert "Turn #2 | 总耗时 420ms | TTFT 180ms" in waterfall
    assert "[已压缩]" in waterfall
    assert "[熔断 1 次]" in waterfall
    assert "circuit_broken" in waterfall


def test_trace_store_appends_jsonl_lines(tmp_path: Path) -> None:
    store = TraceStore(tmp_path)
    trace = TurnTrace(
        turn_index=1,
        model="deepseek-chat",
        rounds=1,
        ttft_ms=120.0,
        total_ms=300.0,
        prompt_tokens=100,
        completion_tokens=40,
        estimated_cost_usd=0.000071,
        compacted=False,
        circuit_breaks=0,
        spans=(SpanRecord("llm", "round-1", 0.0, 300.0, "ok", "in=100, out=40"),),
    )
    path = store.append_trace("sess-1", trace)
    assert path == tmp_path / "sess-1.trace.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    parsed = json.loads(lines[0])
    assert parsed["turn_index"] == 1
    assert parsed["spans"][0]["name"] == "round-1"
