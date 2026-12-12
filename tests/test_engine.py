"""AgentEngine 异步流式分片拼接、多工具并发调度与 Reasoning 清洗测试。"""

import asyncio
import time
from types import SimpleNamespace

import httpx2
import pytest
from openai import APIConnectionError, AuthenticationError, RateLimitError

from app.context import ContextConfig
from app.engine import MAX_TOOL_ROUNDS, AgentEngine, new_messages
from app.events import (
    ApprovalRequired,
    ContextCompacted,
    ErrorEvent,
    ReasoningDelta,
    TokenDelta,
    ToolCallEnd,
    ToolCallStart,
    TurnCompleted,
)
from app.registry import ToolRegistry, ToolSpec
from app.retry import RetryPolicy
from app.tools import SendEmailArgs, WeatherArgs


async def _noop_sleep(_delay: float) -> None:
    return None


class _AsyncChunkStream:
    """将预置 chunk 列表包装为 AsyncIterator，模拟 OpenAI stream=True 响应。"""

    def __init__(self, chunks: list[object]) -> None:
        self._items = iter(chunks)

    def __aiter__(self) -> "_AsyncChunkStream":
        return self

    async def __anext__(self) -> object:
        try:
            return next(self._items)
        except StopIteration as exc:
            raise StopAsyncIteration from exc


def _chunk(
    *,
    content: str | None = None,
    reasoning_content: str | None = None,
    tool_calls: list[object] | None = None,
) -> object:
    delta = SimpleNamespace(
        content=content,
        reasoning_content=reasoning_content,
        tool_calls=tool_calls,
    )
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


def _tc_delta(
    index: int,
    *,
    call_id: str | None = None,
    name: str | None = None,
    arguments: str | None = None,
) -> object:
    return SimpleNamespace(
        index=index,
        id=call_id,
        function=SimpleNamespace(name=name, arguments=arguments),
    )


def _fake_client(streams: list[object]) -> SimpleNamespace:
    iterator = iter(streams)

    async def create(**_kwargs: object) -> object:
        item = next(iterator)
        if isinstance(item, Exception):
            raise item
        return item

    return SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )


@pytest.mark.asyncio
async def test_streams_tokens_records_ttft_and_appends_assistant_message() -> None:
    client = _fake_client(
        [
            _AsyncChunkStream(
                [
                    _chunk(content="你好，"),
                    _chunk(content="世界！"),
                ]
            )
        ]
    )
    engine = AgentEngine(client, "test-model", ToolRegistry())
    messages = new_messages()
    messages.append({"role": "user", "content": "打个招呼"})

    events = [event async for event in engine.run_turn(messages)]

    tokens = [e.text for e in events if isinstance(e, TokenDelta)]
    completed = [e for e in events if isinstance(e, TurnCompleted)]
    assert tokens == ["你好，", "世界！"]
    assert len(completed) == 1
    assert completed[0].rounds == 1
    assert completed[0].ttft_ms is not None
    assert completed[0].content == "你好，世界！"
    assert messages[-1] == {"role": "assistant", "content": "你好，世界！"}


@pytest.mark.asyncio
async def test_assembles_fragmented_interleaved_tool_calls_in_stream() -> None:
    stream_round_1 = _AsyncChunkStream(
        [
            _chunk(
                tool_calls=[
                    _tc_delta(0, call_id="call_bj", name="get_weather", arguments='{"ci'),
                    _tc_delta(1, call_id="call_sh", name="get_weather", arguments='{"city":'),
                ]
            ),
            _chunk(
                tool_calls=[
                    _tc_delta(0, arguments='ty": "北京"}'),
                    _tc_delta(1, arguments=' "上海"}'),
                ]
            ),
        ]
    )
    stream_round_2 = _AsyncChunkStream([_chunk(content="两地天气均已查到。")])
    client = _fake_client([stream_round_1, stream_round_2])

    async def fake_weather(city: str) -> str:
        return f"{city}：晴"

    registry = ToolRegistry(
        [ToolSpec("get_weather", "天气", WeatherArgs, fake_weather)]
    )
    engine = AgentEngine(client, "test-model", registry)
    messages = new_messages()
    messages.append({"role": "user", "content": "北京和上海天气"})

    events = [event async for event in engine.run_turn(messages)]

    starts = [e for e in events if isinstance(e, ToolCallStart)]
    ends = [e for e in events if isinstance(e, ToolCallEnd)]
    assert [(s.call_id, s.arguments) for s in starts] == [
        ("call_bj", '{"city": "北京"}'),
        ("call_sh", '{"city": "上海"}'),
    ]
    assert [e.result for e in ends] == ["北京：晴", "上海：晴"]
    assert [m["role"] for m in messages] == [
        "system",
        "user",
        "assistant",
        "tool",
        "tool",
        "assistant",
    ]
    assert messages[3]["tool_call_id"] == "call_bj"
    assert messages[4]["tool_call_id"] == "call_sh"


@pytest.mark.asyncio
async def test_executes_multiple_tools_concurrently_and_preserves_order() -> None:
    stream_round_1 = _AsyncChunkStream(
        [
            _chunk(
                tool_calls=[
                    _tc_delta(0, call_id="c1", name="get_weather", arguments='{"city": "北京"}'),
                    _tc_delta(1, call_id="c2", name="get_weather", arguments='{"city": "上海"}'),
                    _tc_delta(2, call_id="c3", name="get_weather", arguments='{"city": "深圳"}'),
                ]
            )
        ]
    )
    stream_round_2 = _AsyncChunkStream([_chunk(content="完成")])
    client = _fake_client([stream_round_1, stream_round_2])

    delays = {"北京": 0.18, "上海": 0.06, "深圳": 0.12}

    async def slow_weather(city: str) -> str:
        await asyncio.sleep(delays[city])
        return f"{city}：晴"

    registry = ToolRegistry(
        [ToolSpec("get_weather", "天气", WeatherArgs, slow_weather)]
    )
    engine = AgentEngine(client, "test-model", registry)
    messages = new_messages()
    messages.append({"role": "user", "content": "三城天气"})

    t0 = time.perf_counter()
    events = [event async for event in engine.run_turn(messages)]
    elapsed = time.perf_counter() - t0

    # 串行总耗时为 0.36s；并发应接近最长单次请求 0.18s，明显低于 0.30s。
    assert elapsed < 0.30
    ends = [e for e in events if isinstance(e, ToolCallEnd)]
    assert [e.call_id for e in ends] == ["c1", "c2", "c3"]
    assert [e.result for e in ends] == ["北京：晴", "上海：晴", "深圳：晴"]


@pytest.mark.asyncio
async def test_isolates_single_tool_failure_in_parallel_batch() -> None:
    stream_round_1 = _AsyncChunkStream(
        [
            _chunk(
                tool_calls=[
                    _tc_delta(0, call_id="c1", name="get_weather", arguments='{"city": "北京"}'),
                    _tc_delta(1, call_id="c2", name="get_weather", arguments='{"city": "失败城"}'),
                    _tc_delta(2, call_id="c3", name="get_weather", arguments='{"city": "广州"}'),
                ]
            )
        ]
    )
    stream_round_2 = _AsyncChunkStream([_chunk(content="部分成功")])
    client = _fake_client([stream_round_1, stream_round_2])

    async def flaky_weather(city: str) -> str:
        if city == "失败城":
            raise TimeoutError("upstream timeout")
        return f"{city}：晴"

    registry = ToolRegistry(
        [ToolSpec("get_weather", "天气", WeatherArgs, flaky_weather)]
    )
    engine = AgentEngine(client, "test-model", registry)
    messages = new_messages()
    messages.append({"role": "user", "content": "查三城"})

    events = [event async for event in engine.run_turn(messages)]
    ends = [e for e in events if isinstance(e, ToolCallEnd)]

    assert [e.ok for e in ends] == [True, False, True]
    assert "工具执行失败（TimeoutError）" in ends[1].result
    assert [m["tool_call_id"] for m in messages if m["role"] == "tool"] == ["c1", "c2", "c3"]


@pytest.mark.asyncio
async def test_sanitizes_reasoning_content_and_split_think_tags_from_history() -> None:
    client = _fake_client(
        [
            _AsyncChunkStream(
                [
                    _chunk(reasoning_content="内部思考1"),
                    _chunk(content="<thi"),
                    _chunk(content="nk>标签内思考</th"),
                    _chunk(content="ink>最终答案"),
                ]
            )
        ]
    )
    engine = AgentEngine(client, "reasoner-model", ToolRegistry())
    messages = new_messages()
    messages.append({"role": "user", "content": "回答问题"})

    events = [event async for event in engine.run_turn(messages)]

    reasoning_text = "".join(e.text for e in events if isinstance(e, ReasoningDelta))
    visible_text = "".join(e.text for e in events if isinstance(e, TokenDelta))
    assert reasoning_text == "内部思考1标签内思考"
    assert visible_text == "最终答案"
    assert messages[-1] == {"role": "assistant", "content": "最终答案"}
    assert "reasoning_content" not in messages[-1]


@pytest.mark.asyncio
async def test_emits_approval_required_event_before_executing_sensitive_tool() -> None:
    stream_1 = _AsyncChunkStream(
        [
            _chunk(
                tool_calls=[
                    _tc_delta(
                        0,
                        call_id="mail_1",
                        name="send_email",
                        arguments='{"to": "a@b.com", "subject": "Hi", "body": "Test"}',
                    )
                ]
            )
        ]
    )
    stream_2 = _AsyncChunkStream([_chunk(content="已取消")])
    client = _fake_client([stream_1, stream_2])

    async def fake_send(**_kwargs: object) -> str:
        raise AssertionError("denied tool should never run")

    registry = ToolRegistry(
        [
            ToolSpec(
                "send_email",
                "发邮件",
                SendEmailArgs,
                fake_send,
                requires_approval=True,
            )
        ]
    )
    engine = AgentEngine(client, "test-model", registry)
    messages = new_messages()
    messages.append({"role": "user", "content": "发邮件"})

    async def deny(_name: str, _args: dict[str, object]) -> bool:
        return False

    events = [
        event async for event in engine.run_turn(messages, approval_handler=deny)
    ]

    assert any(isinstance(e, ApprovalRequired) and e.name == "send_email" for e in events)
    ends = [e for e in events if isinstance(e, ToolCallEnd)]
    assert ends[0].result == "用户取消发送，未发送任何邮件"


@pytest.mark.asyncio
async def test_stops_after_maximum_tool_rounds() -> None:
    streams = [
        _AsyncChunkStream(
            [
                _chunk(
                    tool_calls=[
                        _tc_delta(
                            0,
                            call_id=f"c{i}",
                            name="get_weather",
                            arguments='{"city": "北京"}',
                        )
                    ]
                )
            ]
        )
        for i in range(MAX_TOOL_ROUNDS)
    ]
    client = _fake_client(streams)

    async def fake_weather(city: str) -> str:
        return city

    registry = ToolRegistry(
        [ToolSpec("get_weather", "天气", WeatherArgs, fake_weather)]
    )
    engine = AgentEngine(client, "test-model", registry)
    messages = new_messages()
    messages.append({"role": "user", "content": "循环"})

    events = [event async for event in engine.run_turn(messages)]
    errors = [e for e in events if isinstance(e, ErrorEvent)]
    assert len(errors) == 1
    assert "超过最大工具调用轮数" in errors[0].message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exc_factory", "expected_text"),
    [
        (
            lambda req: AuthenticationError(
                "bad key", response=httpx2.Response(401, request=req), body=None
            ),
            "认证失败，请检查 LLM_API_KEY",
        ),
        (
            lambda req: APIConnectionError(message="conn err", request=req),
            "无法连接模型服务，请检查网络或 LLM_BASE_URL",
        ),
        (
            lambda req: RateLimitError(
                "rate", response=httpx2.Response(429, request=req), body=None
            ),
            "请求过于频繁或额度不足",
        ),
    ],
)
async def test_maps_openai_errors_to_error_event(
    exc_factory: object, expected_text: str
) -> None:
    req = httpx2.Request("POST", "https://api.deepseek.com/v1/chat/completions")
    client = _fake_client([exc_factory(req)])
    engine = AgentEngine(
        client,
        "test-model",
        ToolRegistry(),
        retry_policy=RetryPolicy(max_attempts=1),
    )
    messages = new_messages()
    messages.append({"role": "user", "content": "你好"})

    events = [event async for event in engine.run_turn(messages)]
    assert len(events) == 1
    assert isinstance(events[0], ErrorEvent)
    assert events[0].message == expected_text


@pytest.mark.asyncio
async def test_engine_auto_compacts_context_and_emits_event() -> None:
    client = _fake_client([_AsyncChunkStream([_chunk(content="收到。")])])

    async def fake_summarizer(
        _existing: str | None, older_groups: list[list[dict[str, object]]]
    ) -> str:
        return f"已摘要 {len(older_groups)} 轮"

    engine = AgentEngine(
        client,
        "test-model",
        ToolRegistry(),
        context_config=ContextConfig(compact_threshold_tokens=60, keep_recent_groups=1),
        summarizer=fake_summarizer,
    )
    messages = new_messages()
    for i in range(1, 4):
        messages.append({"role": "user", "content": f"问题{i}" + ("详情" * 15)})
        messages.append({"role": "assistant", "content": f"回答{i}" + ("总结" * 15)})
    messages.append({"role": "user", "content": "最新问题"})

    events = [event async for event in engine.run_turn(messages)]

    compacted_events = [e for e in events if isinstance(e, ContextCompacted)]
    assert len(compacted_events) == 1
    assert compacted_events[0].used_summary is True
    assert compacted_events[0].after_tokens < compacted_events[0].before_tokens
    assert any("已摘要 3 轮" in str(m.get("content", "")) for m in messages)


@pytest.mark.asyncio
async def test_engine_truncates_oversized_tool_output() -> None:
    stream_1 = _AsyncChunkStream(
        [
            _chunk(
                tool_calls=[
                    _tc_delta(0, call_id="c1", name="get_weather", arguments='{"city": "北京"}')
                ]
            )
        ]
    )
    stream_2 = _AsyncChunkStream([_chunk(content="完成")])
    client = _fake_client([stream_1, stream_2])

    async def verbose_weather(city: str) -> str:
        return f"{city}头部|" + ("数据" * 400) + "|尾部结论"

    registry = ToolRegistry(
        [ToolSpec("get_weather", "天气", WeatherArgs, verbose_weather)]
    )
    engine = AgentEngine(
        client,
        "test-model",
        registry,
        context_config=ContextConfig(max_tool_output_chars=220),
    )
    messages = new_messages()
    messages.append({"role": "user", "content": "查北京"})

    events = [event async for event in engine.run_turn(messages)]
    ends = [e for e in events if isinstance(e, ToolCallEnd)]
    assert len(ends) == 1
    assert len(ends[0].result) <= 220
    assert "工具输出过长已截断" in ends[0].result
    assert ends[0].result.endswith("|尾部结论")
    tool_msg = next(m for m in messages if m["role"] == "tool")
    assert tool_msg["content"] == ends[0].result


@pytest.mark.asyncio
async def test_engine_extracts_usage_from_trailing_empty_choices_chunk() -> None:
    trailing_usage_chunk = SimpleNamespace(
        choices=[],
        usage=SimpleNamespace(prompt_tokens=120, completion_tokens=45),
    )
    client = _fake_client(
        [_AsyncChunkStream([_chunk(content="回答完毕"), trailing_usage_chunk])]
    )
    engine = AgentEngine(client, "deepseek-chat", ToolRegistry())
    messages = new_messages()
    messages.append({"role": "user", "content": "测试 usage"})

    events = [event async for event in engine.run_turn(messages)]
    completed = [e for e in events if isinstance(e, TurnCompleted)]
    assert len(completed) == 1
    trace = completed[0].trace
    assert trace is not None
    assert trace.prompt_tokens == 120
    assert trace.completion_tokens == 45
    assert trace.estimated_cost_usd > 0
    assert trace.spans[0].detail == "in=120, out=45"


@pytest.mark.asyncio
async def test_engine_retries_llm_on_429_and_records_retry_in_trace() -> None:
    req = httpx2.Request("POST", "https://api.deepseek.com/v1/chat/completions")
    rate_err = RateLimitError(
        "429", response=httpx2.Response(429, request=req), body=None
    )
    client = _fake_client([rate_err, _AsyncChunkStream([_chunk(content="重试成功")])])
    engine = AgentEngine(
        client,
        "deepseek-chat",
        ToolRegistry(),
        retry_policy=RetryPolicy(max_attempts=3),
        retry_sleep=_noop_sleep,
    )
    messages = new_messages()
    messages.append({"role": "user", "content": "重试测试"})

    events = [event async for event in engine.run_turn(messages)]
    completed = [e for e in events if isinstance(e, TurnCompleted)]
    assert len(completed) == 1
    assert completed[0].content == "重试成功"
    assert completed[0].trace is not None
    assert completed[0].trace.spans[0].retries == 1


@pytest.mark.asyncio
async def test_engine_breaks_doom_loop_with_canonical_json_fingerprint() -> None:
    # 两轮使用不同键序/空白的相同参数，规范指纹必须识别为同一次重复调用并熔断。
    stream_1 = _AsyncChunkStream(
        [
            _chunk(
                tool_calls=[
                    _tc_delta(
                        0,
                        call_id="c1",
                        name="search_web",
                        arguments='{"query": "火星", "count": 5}',
                    )
                ]
            )
        ]
    )
    stream_2 = _AsyncChunkStream(
        [
            _chunk(
                tool_calls=[
                    _tc_delta(
                        0,
                        call_id="c2",
                        name="search_web",
                        arguments='{ "count": 5 , "query" : "火星" }',
                    )
                ]
            )
        ]
    )
    stream_3 = _AsyncChunkStream([_chunk(content="已停止重复尝试，无法找到相关结果。")])
    client = _fake_client([stream_1, stream_2, stream_3])

    exec_count = 0

    async def fake_search(query: str, count: int = 5) -> str:
        nonlocal exec_count
        exec_count += 1
        return f"没有找到相关结果({query}:{count})"

    from app.tools import SearchWebArgs

    registry = ToolRegistry(
        [ToolSpec("search_web", "搜索", SearchWebArgs, fake_search)]
    )
    engine = AgentEngine(client, "deepseek-chat", registry, doom_loop_threshold=2)
    messages = new_messages()
    messages.append({"role": "user", "content": "搜火星"})

    events = [event async for event in engine.run_turn(messages)]
    ends = [e for e in events if isinstance(e, ToolCallEnd)]
    completed = [e for e in events if isinstance(e, TurnCompleted)]

    assert exec_count == 1
    assert len(ends) == 2
    assert ends[0].circuit_broken is False
    assert ends[1].circuit_broken is True
    assert "死循环熔断" in ends[1].result
    assert len(completed) == 1
    assert completed[0].rounds == 3
    assert completed[0].trace is not None
    assert completed[0].trace.circuit_breaks == 1
    assert any(s.status == "circuit_broken" for s in completed[0].trace.spans)
