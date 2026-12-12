"""基于 httpx.MockTransport 的异步工具无网络单元测试。"""

import json
import os
from unittest.mock import patch

import httpx
import pytest

from app import tools
from app.retry import RetryPolicy


async def _noop_sleep(_delay: float) -> None:
    return None


@pytest.mark.asyncio
async def test_send_email_requires_api_key() -> None:
    with patch.dict(os.environ, {}, clear=True):
        result = await tools.send_email("a@example.com", "主题", "正文")
    assert result == "发送失败：未配置 RESEND_API_KEY"


@pytest.mark.asyncio
async def test_send_email_sends_text_body_and_returns_id() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["json"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={"id": "mail-id"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with patch.dict(os.environ, {"RESEND_API_KEY": "test-key"}):
            result = await tools.send_email("a@example.com", "主题", "正文", client=client)

    assert result == "邮件已发送，id=mail-id"
    assert captured["url"] == tools.RESEND_API_URL
    assert captured["auth"] == "Bearer test-key"
    payload = captured["json"]
    assert isinstance(payload, dict)
    assert payload["text"] == "正文"
    assert "body" not in payload


@pytest.mark.asyncio
async def test_send_email_without_id_is_not_reported_as_sent() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with patch.dict(os.environ, {"RESEND_API_KEY": "test-key"}):
            result = await tools.send_email("a@example.com", "主题", "正文", client=client)

    assert result == "发送失败：响应中缺少邮件 id"


@pytest.mark.asyncio
async def test_send_email_returns_http_error_text() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="invalid key")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with patch.dict(os.environ, {"RESEND_API_KEY": "bad-key"}):
            result = await tools.send_email("a@example.com", "主题", "正文", client=client)

    assert result == "发送失败：HTTP 401 invalid key"


@pytest.mark.asyncio
async def test_weather_queries_geocoding_then_current_weather() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        if "geocoding-api" in str(request.url):
            return httpx.Response(
                200,
                json={"results": [{"name": "北京", "latitude": 39.9, "longitude": 116.4}]},
            )
        return httpx.Response(
            200,
            json={
                "current": {
                    "temperature_2m": 18.26,
                    "relative_humidity_2m": 52,
                    "weather_code": 2,
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await tools.get_weather("北京", client=client)

    assert result == "北京：多云，18.3℃，湿度 52%"
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_weather_handles_missing_city_and_timeout() -> None:
    def missing_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": []})

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("超时", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(missing_handler)) as client:
        missing_result = await tools.get_weather("不存在的城市", client=client)

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)) as client:
        timeout_result = await tools.get_weather(
            "北京", client=client, retry_policy=RetryPolicy(max_attempts=1)
        )

    assert missing_result == "查询失败：找不到城市 不存在的城市"
    assert "查询失败：ReadTimeout" in timeout_result


@pytest.mark.asyncio
async def test_search_formats_relevant_results_and_truncates_summary() -> None:
    captured_payload: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_payload.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "标题",
                        "url": "https://example.com",
                        "content": "摘" * 250,
                        "score": 0.9,
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with patch.dict(os.environ, {"TAVILY_API_KEY": "test-key"}):
            result = await tools.search_web("Python", count=3, client=client)

    assert result.startswith("1. 标题\nhttps://example.com\n")
    assert len(result.splitlines()[2]) == 200
    assert captured_payload == {"query": "Python", "max_results": 3}


@pytest.mark.asyncio
async def test_search_filters_irrelevant_results_and_validates_count() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "无关内容",
                        "url": "https://example.com",
                        "content": "无关",
                        "score": 0.05,
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with patch.dict(os.environ, {"TAVILY_API_KEY": "test-key"}):
            no_result = await tools.search_web("随机字符串", client=client)
            invalid_count = await tools.search_web("Python", count=11, client=client)

    assert no_result == "没有找到相关结果"
    assert invalid_count == "搜索失败：count 必须是 1-10 的整数"


@pytest.mark.asyncio
async def test_search_returns_http_error_text() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="invalid key")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with patch.dict(os.environ, {"TAVILY_API_KEY": "bad-key"}):
            result = await tools.search_web("Python", client=client)

    assert result == "搜索失败：HTTP 401 invalid key"


@pytest.mark.asyncio
async def test_weather_retries_on_transient_503_and_recovers() -> None:
    geo_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal geo_calls
        if "geocoding-api" in str(request.url):
            geo_calls += 1
            if geo_calls == 1:
                return httpx.Response(503, text="busy")
            return httpx.Response(
                200,
                json={"results": [{"name": "上海", "latitude": 31.2, "longitude": 121.4}]},
            )
        return httpx.Response(
            200,
            json={
                "current": {
                    "temperature_2m": 21.0,
                    "relative_humidity_2m": 60,
                    "weather_code": 0,
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await tools.get_weather(
            "上海", client=client, retry_sleep=_noop_sleep
        )

    assert geo_calls == 2
    assert result == "上海：晴，21.0℃，湿度 60%"


@pytest.mark.asyncio
async def test_search_retries_on_429_and_recovers() -> None:
    attempts = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, text="rate limited")
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "恢复成功",
                        "url": "https://example.com",
                        "content": "内容",
                        "score": 0.9,
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with patch.dict(os.environ, {"TAVILY_API_KEY": "test-key"}):
            result = await tools.search_web(
                "Python", client=client, retry_sleep=_noop_sleep
            )

    assert attempts == 2
    assert "1. 恢复成功" in result


@pytest.mark.asyncio
async def test_send_email_never_retries_on_timeout() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("timeout after post", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with patch.dict(os.environ, {"RESEND_API_KEY": "test-key"}):
            result = await tools.send_email("a@example.com", "主题", "正文", client=client)

    assert calls == 1
    assert "发送失败：ReadTimeout" in result


@pytest.mark.asyncio
async def test_search_passes_time_range_to_tavily_and_rejects_invalid_value() -> None:
    captured_payload: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        captured_payload.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "本月动态",
                        "url": "https://example.com/recent",
                        "content": "最新更新",
                        "score": 0.95,
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with patch.dict(os.environ, {"TAVILY_API_KEY": "test-key"}):
            result = await tools.search_web(
                "AI Agent", count=3, time_range="month", client=client
            )
            bad = await tools.search_web(
                "AI Agent", time_range="century", client=client  # type: ignore[arg-type]
            )

    assert "1. 本月动态" in result
    assert captured_payload == {
        "query": "AI Agent",
        "max_results": 3,
        "time_range": "month",
    }
    assert bad == "搜索失败：time_range 必须是 day/week/month/year 之一"
