"""Pydantic v2 ToolRegistry 的 Schema 生成、参数校验与确认护栏测试。"""

from unittest.mock import AsyncMock

import pytest

from app.registry import ToolRegistry, ToolSpec
from app.tools import SearchWebArgs, WeatherArgs, build_default_registry


def test_schema_generation_strips_titles_and_preserves_constraints() -> None:
    registry = build_default_registry()
    schemas = {schema["function"]["name"]: schema for schema in registry.schemas()}

    weather_params = schemas["get_weather"]["function"]["parameters"]
    assert weather_params["additionalProperties"] is False
    assert weather_params["required"] == ["city"]
    assert "title" not in weather_params

    search_params = schemas["search_web"]["function"]["parameters"]
    count_schema = search_params["properties"]["count"]
    assert count_schema["minimum"] == 1
    assert count_schema["maximum"] == 10
    assert count_schema["default"] == 5


@pytest.mark.asyncio
async def test_registry_rejects_invalid_json_non_dict_and_unknown_tool() -> None:
    registry = build_default_registry()

    _, invalid_json, ok1 = await registry.execute("get_weather", "{")
    _, non_dict, ok2 = await registry.execute("get_weather", "[1, 2]")
    _, unknown, ok3 = await registry.execute("missing_tool", "{}")

    assert not ok1 and "参数解析失败" in invalid_json
    assert not ok2 and non_dict == "工具参数错误：参数必须是 JSON 对象"
    assert not ok3 and unknown == "未知工具 missing_tool"


@pytest.mark.asyncio
async def test_registry_validates_required_extra_types_and_ranges() -> None:
    registry = build_default_registry()

    _, missing, _ = await registry.execute("get_weather", "{}")
    _, unknown, _ = await registry.execute("get_weather", '{"city": "北京", "extra": true}')
    _, blank, _ = await registry.execute("get_weather", '{"city": "   "}')
    _, bool_count, _ = await registry.execute("search_web", '{"query": "Python", "count": true}')
    _, too_large, _ = await registry.execute("search_web", '{"query": "Python", "count": 11}')
    _, too_small, _ = await registry.execute("search_web", '{"query": "Python", "count": 0}')

    assert missing == "工具参数错误：缺少必填参数 city"
    assert unknown == "工具参数错误：未知参数 extra"
    assert blank == "工具参数错误：city 必须是非空字符串"
    assert bool_count == "工具参数错误：count 必须是整数"
    assert too_large == "工具参数错误：count 不能大于 10"
    assert too_small == "工具参数错误：count 不能小于 1"


@pytest.mark.asyncio
async def test_registry_approval_fail_closed_cancel_and_allow() -> None:
    email_mock = AsyncMock(return_value="邮件已发送，id=mail-1")
    registry = build_default_registry()
    spec = registry.get("send_email")
    assert spec is not None
    registry.register(
        ToolSpec(
            name=spec.name,
            description=spec.description,
            args_model=spec.args_model,
            func=email_mock,
            requires_approval=True,
        )
    )
    args_json = '{"to": "a@example.com", "subject": "测试", "body": "正文"}'

    _, no_handler_msg, ok_none = await registry.execute("send_email", args_json)
    assert not ok_none
    assert "未配置人工确认处理器" in no_handler_msg
    email_mock.assert_not_called()

    async def deny(_name: str, _args: dict[str, object]) -> bool:
        return False

    _, denied_msg, ok_deny = await registry.execute(
        "send_email", args_json, approval_handler=deny
    )
    assert not ok_deny
    assert denied_msg == "用户取消发送，未发送任何邮件"
    email_mock.assert_not_called()

    async def approve(_name: str, _args: dict[str, object]) -> bool:
        return True

    _, sent_msg, ok_send = await registry.execute(
        "send_email", args_json, approval_handler=approve
    )
    assert ok_send
    assert sent_msg == "邮件已发送，id=mail-1"
    email_mock.assert_awaited_once_with(to="a@example.com", subject="测试", body="正文")


@pytest.mark.asyncio
async def test_registry_catches_sync_and_async_tool_exceptions() -> None:
    def boom_sync(city: str) -> str:
        raise RuntimeError(f"sync failed for {city}")

    async def boom_async(query: str, count: int = 5) -> str:
        raise ValueError(f"async failed for {query}:{count}")

    registry = ToolRegistry(
        [
            ToolSpec("get_weather", "weather", WeatherArgs, boom_sync),
            ToolSpec("search_web", "search", SearchWebArgs, boom_async),
        ]
    )

    _, res1, ok1 = await registry.execute("get_weather", '{"city": "北京"}')
    _, res2, ok2 = await registry.execute("search_web", '{"query": "Python"}')

    assert not ok1 and "工具执行失败（RuntimeError）：sync failed for 北京" == res1
    assert not ok2 and "工具执行失败（ValueError）：async failed for Python:5" == res2


@pytest.mark.asyncio
async def test_search_schema_includes_time_range_and_current_date_and_validates_literal() -> None:
    registry = build_default_registry()
    search_schema = next(
        s for s in registry.schemas() if s["function"]["name"] == "search_web"
    )
    assert "当前日期：" in search_schema["function"]["description"]
    props = search_schema["function"]["parameters"]["properties"]
    assert "time_range" in props

    _, result, ok = await registry.execute(
        "search_web", '{"query": "AI Agent", "time_range": "decade"}'
    )
    assert ok is False
    assert result.startswith("工具参数错误：")
