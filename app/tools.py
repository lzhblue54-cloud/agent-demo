"""异步工具实现、Pydantic v2 参数模型与默认注册表构建。"""

import asyncio
import os
from collections.abc import Awaitable, Callable
from datetime import datetime
from functools import partial
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .registry import ToolRegistry, ToolSpec
from .retry import RetryPolicy, request_with_retry

RESEND_API_URL = "https://api.resend.com/emails"
TAVILY_API_URL = "https://api.tavily.com/search"
GEOCODING_API_URL = "https://geocoding-api.open-meteo.com/v1/search"
WEATHER_API_URL = "https://api.open-meteo.com/v1/forecast"

EMAIL_TIMEOUT_SECONDS = 20.0
SEARCH_TIMEOUT_SECONDS = 20.0
WEATHER_TIMEOUT_SECONDS = 15.0
SEARCH_MIN_SCORE = 0.1

WEATHER_DESCRIPTIONS = {
    0: "晴",
    1: "主要晴朗",
    2: "多云",
    3: "阴",
    45: "雾",
    48: "雾",
    51: "毛毛雨",
    53: "毛毛雨",
    55: "毛毛雨",
    61: "雨",
    63: "雨",
    65: "雨",
    71: "雪",
    73: "雪",
    75: "雪",
    80: "阵雨",
    81: "阵雨",
    82: "阵雨",
    95: "雷暴",
    96: "雷暴伴冰雹",
    99: "雷暴伴冰雹",
}

NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
TimeRange = Literal["day", "week", "month", "year"]
_VALID_TIME_RANGES = frozenset({"day", "week", "month", "year"})


def _search_web_description() -> str:
    today = datetime.now().strftime("%Y-%m-%d")
    return (
        f"联网搜索（当前日期：{today}），返回网页标题、链接和内容摘要；"
        "查询今天/本周/本月/最新动态时优先传 time_range（day/week/month/year），"
        "严禁将年份回退为旧年份"
    )


class WeatherArgs(BaseModel):
    """天气查询工具入参。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    city: NonEmptyStr = Field(..., description="城市名称")


class SendEmailArgs(BaseModel):
    """发送邮件工具入参。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    to: NonEmptyStr = Field(..., description="收件人邮箱")
    subject: NonEmptyStr = Field(..., description="邮件主题")
    body: NonEmptyStr = Field(..., description="邮件正文")


class SearchWebArgs(BaseModel):
    """联网搜索工具入参。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    query: NonEmptyStr = Field(..., description="搜索关键词")
    count: int = Field(default=5, ge=1, le=10, description="返回结果数量")
    time_range: TimeRange | None = Field(
        default=None,
        description=(
            "按发布时间过滤（day=近1天，week=近1周，month=近1月，year=近1年）；"
            "查询今天/本周/本月/最新资讯时优先传入"
        ),
    )


def _format_exception_detail(exc: Exception) -> str:
    detail = str(exc).strip().replace("\n", " ")[:200]
    return detail or "无详细信息"


async def send_email(
    to: str,
    subject: str,
    body: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> str:
    """通过 Resend API 异步发送邮件，并将所有异常转换为可读文本。"""
    api_key = os.getenv("RESEND_API_KEY")
    if not api_key:
        return "发送失败：未配置 RESEND_API_KEY"
    if not all(isinstance(value, str) and value.strip() for value in (to, subject, body)):
        return "发送失败：收件人、主题和正文不能为空"

    async def _post(http_client: httpx.AsyncClient) -> str:
        # 发信属于不可逆外部副作用，严禁在超时或 5xx 时自动重试，避免重复投递邮件。
        response = await http_client.post(
            RESEND_API_URL,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "from": "onboarding@resend.dev",
                "to": to,
                "subject": subject,
                "text": body,
            },
            timeout=EMAIL_TIMEOUT_SECONDS,
        )
        if 200 <= response.status_code < 300:
            message_id = response.json().get("id")
            if not message_id:
                return "发送失败：响应中缺少邮件 id"
            return f"邮件已发送，id={message_id}"
        return f"发送失败：HTTP {response.status_code} {response.text[:200]}"

    try:
        if client is not None:
            return await _post(client)
        async with httpx.AsyncClient(timeout=EMAIL_TIMEOUT_SECONDS) as local_client:
            return await _post(local_client)
    except Exception as exc:
        return f"发送失败：{type(exc).__name__} {_format_exception_detail(exc)}"


async def get_weather(
    city: str,
    *,
    client: httpx.AsyncClient | None = None,
    retry_policy: RetryPolicy | None = None,
    retry_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> str:
    """通过 Open-Meteo 异步查询指定城市的当前天气（只读接口支持瞬时退避重试）。"""
    if not isinstance(city, str) or not city.strip():
        return "查询失败：城市不能为空"

    async def _fetch(http_client: httpx.AsyncClient) -> str:
        geocoding_response = await request_with_retry(
            lambda: http_client.get(
                GEOCODING_API_URL,
                params={
                    "name": city,
                    "count": 1,
                    "language": "zh",
                    "format": "json",
                },
                timeout=WEATHER_TIMEOUT_SECONDS,
            ),
            policy=retry_policy,
            sleep=retry_sleep,
        )
        geocoding_response.raise_for_status()
        results = geocoding_response.json().get("results", [])
        if not results:
            return f"查询失败：找不到城市 {city}"

        location = results[0]
        location_name = location["name"]
        latitude = location["latitude"]
        longitude = location["longitude"]

        weather_response = await request_with_retry(
            lambda: http_client.get(
                WEATHER_API_URL,
                params={
                    "latitude": latitude,
                    "longitude": longitude,
                    "current": "temperature_2m,relative_humidity_2m,weather_code",
                    "timezone": "auto",
                },
                timeout=WEATHER_TIMEOUT_SECONDS,
            ),
            policy=retry_policy,
            sleep=retry_sleep,
        )
        weather_response.raise_for_status()
        current = weather_response.json()["current"]
        temperature = float(current["temperature_2m"])
        humidity = current["relative_humidity_2m"]
        weather_code = int(current["weather_code"])
        description = WEATHER_DESCRIPTIONS.get(
            weather_code, f"未知天气({weather_code})"
        )
        return f"{location_name}：{description}，{temperature:.1f}℃，湿度 {humidity}%"

    try:
        if client is not None:
            return await _fetch(client)
        async with httpx.AsyncClient(timeout=WEATHER_TIMEOUT_SECONDS) as local_client:
            return await _fetch(local_client)
    except Exception as exc:
        return f"查询失败：{type(exc).__name__} {_format_exception_detail(exc)}"


async def search_web(
    query: str,
    count: int = 5,
    time_range: TimeRange | None = None,
    *,
    client: httpx.AsyncClient | None = None,
    retry_policy: RetryPolicy | None = None,
    retry_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> str:
    """通过 Tavily Search API 异步搜索网页（只读接口支持瞬时退避重试）。"""
    api_key = os.getenv("TAVILY_API_KEY")
    if not api_key:
        return "搜索失败：未配置 TAVILY_API_KEY"
    if not isinstance(query, str) or not query.strip():
        return "搜索失败：查询内容不能为空"
    if type(count) is not int or not 1 <= count <= 10:
        return "搜索失败：count 必须是 1-10 的整数"
    if time_range is not None and time_range not in _VALID_TIME_RANGES:
        return "搜索失败：time_range 必须是 day/week/month/year 之一"

    payload: dict[str, object] = {"query": query, "max_results": count}
    if time_range is not None:
        payload["time_range"] = time_range

    async def _post(http_client: httpx.AsyncClient) -> str:
        response = await request_with_retry(
            lambda: http_client.post(
                TAVILY_API_URL,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=SEARCH_TIMEOUT_SECONDS,
            ),
            policy=retry_policy,
            sleep=retry_sleep,
        )
        if not 200 <= response.status_code < 300:
            return f"搜索失败：HTTP {response.status_code} {response.text[:200]}"

        # Tavily 可能为随机字符串返回低相关页面，过滤明显不相关的结果。
        results = [
            result
            for result in response.json().get("results", [])
            if result.get("score", 0) >= SEARCH_MIN_SCORE
        ]
        if not results:
            return "没有找到相关结果"

        formatted_results = []
        for index, result in enumerate(results, start=1):
            title = str(result.get("title") or "")
            url = str(result.get("url") or "")
            summary = str(result.get("content") or "")[:200]
            formatted_results.append(f"{index}. {title}\n{url}\n{summary}")
        return "\n\n".join(formatted_results)

    try:
        if client is not None:
            return await _post(client)
        async with httpx.AsyncClient(timeout=SEARCH_TIMEOUT_SECONDS) as local_client:
            return await _post(local_client)
    except Exception as exc:
        return f"搜索失败：{type(exc).__name__} {_format_exception_detail(exc)}"


def build_default_registry(http_client: httpx.AsyncClient | None = None) -> ToolRegistry:
    """构建默认工具注册表，统一声明 Schema 与人工确认边界。"""
    weather_fn = partial(get_weather, client=http_client) if http_client else get_weather
    email_fn = partial(send_email, client=http_client) if http_client else send_email
    search_fn = partial(search_web, client=http_client) if http_client else search_web

    return ToolRegistry(
        [
            ToolSpec(
                name="get_weather",
                description="查询指定城市的当前天气",
                args_model=WeatherArgs,
                func=weather_fn,
                requires_approval=False,
            ),
            ToolSpec(
                name="send_email",
                description="发送一封邮件（需要用户明确给出收件人、主题、正文）",
                args_model=SendEmailArgs,
                func=email_fn,
                requires_approval=True,
            ),
            ToolSpec(
                name="search_web",
                description=_search_web_description(),
                args_model=SearchWebArgs,
                func=search_fn,
                requires_approval=False,
            ),
        ]
    )


WEATHER_TOOL_SCHEMA = ToolSpec(
    name="get_weather",
    description="查询指定城市的当前天气",
    args_model=WeatherArgs,
    func=get_weather,
).to_openai_schema()

SEND_EMAIL_TOOL_SCHEMA = ToolSpec(
    name="send_email",
    description="发送一封邮件（需要用户明确给出收件人、主题、正文）",
    args_model=SendEmailArgs,
    func=send_email,
    requires_approval=True,
).to_openai_schema()

SEARCH_TOOL_SCHEMA = ToolSpec(
    name="search_web",
    description=_search_web_description(),
    args_model=SearchWebArgs,
    func=search_web,
).to_openai_schema()
