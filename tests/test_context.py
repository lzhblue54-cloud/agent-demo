"""上下文工程单元测试：Token 估算、头尾截断、原子分组与滚动摘要压缩。"""

import pytest

from app.context import (
    SUMMARY_PREFIX,
    ContextConfig,
    compact_messages,
    estimate_message_tokens,
    estimate_text_tokens,
    split_message_groups,
    truncate_tool_output,
    validate_message_integrity,
)


def _tool_turn(turn_idx: int, body_repeat: int = 20) -> list[dict[str, object]]:
    call_id = f"call_{turn_idx}"
    return [
        {"role": "user", "content": f"第 {turn_idx} 轮：请查询城市{turn_idx}并总结"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": "search_web",
                        "arguments": f'{{"query": "城市{turn_idx}"}}',
                    },
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": call_id,
            "content": f"结果{turn_idx}：" + ("详细气象与新闻摘要内容。" * body_repeat),
        },
        {
            "role": "assistant",
            "content": f"第 {turn_idx} 轮回答：" + ("关键结论总结。" * 8),
        },
    ]


def test_estimate_tokens_handles_cjk_ascii_and_tool_calls() -> None:
    assert estimate_text_tokens("") == 0
    assert estimate_text_tokens("北京天气") == 4
    assert estimate_text_tokens("abcdefgh") == 2

    msg_tokens = estimate_message_tokens(
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "c1", "function": {"name": "get_weather"}}],
        }
    )
    assert msg_tokens > 4


def test_truncate_tool_output_keeps_head_and_tail_with_notice() -> None:
    short = "短文本"
    assert truncate_tool_output(short, max_chars=100) == short

    long_text = ("HEAD_" * 200) + ("MID_" * 800) + ("TAIL_" * 200)
    truncated = truncate_tool_output(long_text, max_chars=600)

    assert len(truncated) <= 600
    assert truncated.startswith("HEAD_")
    assert truncated.endswith("TAIL_")
    assert "工具输出过长已截断" in truncated


def test_split_message_groups_never_orphans_tool_messages() -> None:
    messages: list[dict[str, object]] = [
        {"role": "system", "content": "系统提示"},
        {"role": "system", "content": f"{SUMMARY_PREFIX}\n早期摘要"},
    ]
    for i in range(1, 5):
        messages.extend(_tool_turn(i, body_repeat=2))

    base_system, existing_summary, groups = split_message_groups(messages)

    assert len(base_system) == 1
    assert existing_summary == "早期摘要"
    assert len(groups) == 4
    assert all(validate_message_integrity(base_system + g) for g in groups)

    # 手工构造孤儿 tool 消息时，完整性校验必须失败。
    broken = [messages[0], *messages[4:]]
    assert validate_message_integrity(broken) is False


@pytest.mark.asyncio
async def test_compact_messages_rolling_summary_merges_existing_summary() -> None:
    messages: list[dict[str, object]] = [
        {"role": "system", "content": "系统提示"},
        {"role": "system", "content": f"{SUMMARY_PREFIX}\n已查过北京天气。"},
    ]
    for i in range(1, 6):
        messages.extend(_tool_turn(i, body_repeat=5))

    captured: dict[str, object] = {}

    async def fake_summarizer(
        existing: str | None, older_groups: list[list[dict[str, object]]]
    ) -> str:
        captured["existing"] = existing
        captured["older_count"] = len(older_groups)
        return "已查过北京与城市1-2，未发送任何邮件。"

    cfg = ContextConfig(compact_threshold_tokens=100, keep_recent_groups=3)
    compacted, result = await compact_messages(
        messages, config=cfg, summarizer=fake_summarizer
    )

    assert result.compacted is True
    assert result.used_summary is True
    assert result.dropped_groups == 2
    assert captured["existing"] == "已查过北京天气。"
    assert captured["older_count"] == 2
    assert validate_message_integrity(compacted) is True
    assert compacted[1]["role"] == "system"
    assert "已查过北京与城市1-2" in str(compacted[1]["content"])


@pytest.mark.asyncio
async def test_compact_messages_degrades_gracefully_when_summarizer_fails() -> None:
    messages: list[dict[str, object]] = [{"role": "system", "content": "系统提示"}]
    for i in range(1, 6):
        messages.extend(_tool_turn(i, body_repeat=5))

    async def failing_summarizer(
        _existing: str | None, _older: list[list[dict[str, object]]]
    ) -> str:
        raise RuntimeError("summary timeout")

    cfg = ContextConfig(compact_threshold_tokens=100, keep_recent_groups=2)
    compacted, result = await compact_messages(
        messages, config=cfg, summarizer=failing_summarizer
    )

    assert result.compacted is True
    assert result.used_summary is False
    assert result.dropped_groups == 3
    assert result.after_tokens < result.before_tokens
    assert validate_message_integrity(compacted) is True


@pytest.mark.asyncio
async def test_compact_messages_15_turn_long_conversation_saves_tokens() -> None:
    messages: list[dict[str, object]] = [{"role": "system", "content": "系统提示"}]
    for i in range(1, 16):
        messages.extend(_tool_turn(i, body_repeat=25))

    async def fake_summarizer(
        _existing: str | None, older_groups: list[list[dict[str, object]]]
    ) -> str:
        return f"已完成第 1-{len(older_groups)} 轮城市查询与资料整理，无副作用操作。"

    cfg = ContextConfig(compact_threshold_tokens=1500, keep_recent_groups=3)
    compacted, result = await compact_messages(
        messages, config=cfg, summarizer=fake_summarizer
    )

    assert result.compacted is True
    assert result.dropped_groups == 12
    assert validate_message_integrity(compacted) is True
    savings_ratio = 1 - result.after_tokens / result.before_tokens
    assert savings_ratio >= 0.70
