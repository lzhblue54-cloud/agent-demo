"""天气查询工具：基于 Open-Meteo 异步查询地理编码与实时气象。"""

import asyncio
from collections.abc import Awaitable, Callable

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ..retry import RetryPolicy, request_with_retry
from ._common import NonEmptyStr, _format_exception_detail

GEOCODING_API_URL = "https://geocoding-api.open-meteo.com/v1/search"
WEATHER_API_URL = "https://api.open-meteo.com/v1/forecast"
WEATHER_TIMEOUT_SECONDS = 15.0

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


class WeatherArgs(BaseModel):
    """天气查询工具入参。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    city: NonEmptyStr = Field(..., description="城市名称")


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
