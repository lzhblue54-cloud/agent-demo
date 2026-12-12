"""联网搜索工具：基于 Tavily Search API 异步检索与时间范围过滤。"""

import asyncio
import os
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ..retry import RetryPolicy, request_with_retry
from ._common import NonEmptyStr, _format_exception_detail

TAVILY_API_URL = "https://api.tavily.com/search"
SEARCH_TIMEOUT_SECONDS = 20.0
SEARCH_MIN_SCORE = 0.1

TimeRange = Literal["day", "week", "month", "year"]
_VALID_TIME_RANGES = frozenset({"day", "week", "month", "year"})


def _search_web_description() -> str:
    today = datetime.now().strftime("%Y-%m-%d")
    return (
        f"联网搜索（当前日期：{today}），返回网页标题、链接和内容摘要；"
        "查询今天/本周/本月/最新动态时优先传 time_range（day/week/month/year），"
        "严禁将年份回退为旧年份"
    )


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
