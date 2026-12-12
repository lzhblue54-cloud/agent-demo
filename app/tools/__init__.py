"""异步工具子包：按职责拆分天气、联网搜索、网页抓取与邮件发送，并构建默认注册表。"""

from functools import partial

import httpx

from ..policy import RiskTier
from ..registry import ToolRegistry, ToolSpec
from .email import EMAIL_TIMEOUT_SECONDS, RESEND_API_URL, SendEmailArgs, send_email
from .fetch_url import (
    FETCH_MAX_BYTES,
    FETCH_MAX_REDIRECTS,
    FETCH_TIMEOUT_SECONDS,
    FetchUrlArgs,
    SSRFBlockedError,
    fetch_url,
    is_restricted_ip,
    validate_public_url,
)
from .search import (
    SEARCH_MIN_SCORE,
    SEARCH_TIMEOUT_SECONDS,
    TAVILY_API_URL,
    SearchWebArgs,
    TimeRange,
    _search_web_description,
    search_web,
)
from .weather import (
    GEOCODING_API_URL,
    WEATHER_API_URL,
    WEATHER_DESCRIPTIONS,
    WEATHER_TIMEOUT_SECONDS,
    WeatherArgs,
    get_weather,
)


def build_default_registry(http_client: httpx.AsyncClient | None = None) -> ToolRegistry:
    """构建默认工具注册表，统一声明 Schema 与风险分级策略边界。"""
    weather_fn = partial(get_weather, client=http_client) if http_client else get_weather
    email_fn = partial(send_email, client=http_client) if http_client else send_email
    search_fn = partial(search_web, client=http_client) if http_client else search_web
    fetch_fn = partial(fetch_url, client=http_client) if http_client else fetch_url

    return ToolRegistry(
        [
            ToolSpec(
                name="get_weather",
                description="查询指定城市的当前天气",
                args_model=WeatherArgs,
                func=weather_fn,
                requires_approval=False,
                risk_tier=RiskTier.READ_ONLY,
            ),
            ToolSpec(
                name="search_web",
                description=_search_web_description(),
                args_model=SearchWebArgs,
                func=search_fn,
                requires_approval=False,
                risk_tier=RiskTier.NETWORK,
            ),
            ToolSpec(
                name="fetch_url",
                description="读取指定公网 HTTP/HTTPS 网页的正文纯文本（内置 SSRF 防护）",
                args_model=FetchUrlArgs,
                func=fetch_fn,
                requires_approval=False,
                risk_tier=RiskTier.NETWORK,
            ),
            ToolSpec(
                name="send_email",
                description="发送一封邮件（需要用户明确给出收件人、主题、正文）",
                args_model=SendEmailArgs,
                func=email_fn,
                requires_approval=True,
                risk_tier=RiskTier.SIDE_EFFECT,
            ),
        ]
    )


WEATHER_TOOL_SCHEMA = ToolSpec(
    name="get_weather",
    description="查询指定城市的当前天气",
    args_model=WeatherArgs,
    func=get_weather,
    risk_tier=RiskTier.READ_ONLY,
).to_openai_schema()

SEND_EMAIL_TOOL_SCHEMA = ToolSpec(
    name="send_email",
    description="发送一封邮件（需要用户明确给出收件人、主题、正文）",
    args_model=SendEmailArgs,
    func=send_email,
    requires_approval=True,
    risk_tier=RiskTier.SIDE_EFFECT,
).to_openai_schema()

SEARCH_TOOL_SCHEMA = ToolSpec(
    name="search_web",
    description=_search_web_description(),
    args_model=SearchWebArgs,
    func=search_web,
    risk_tier=RiskTier.NETWORK,
).to_openai_schema()

FETCH_URL_TOOL_SCHEMA = ToolSpec(
    name="fetch_url",
    description="读取指定公网 HTTP/HTTPS 网页的正文纯文本（内置 SSRF 防护）",
    args_model=FetchUrlArgs,
    func=fetch_url,
    risk_tier=RiskTier.NETWORK,
).to_openai_schema()

__all__ = [
    "EMAIL_TIMEOUT_SECONDS",
    "FETCH_MAX_BYTES",
    "FETCH_MAX_REDIRECTS",
    "FETCH_TIMEOUT_SECONDS",
    "FETCH_URL_TOOL_SCHEMA",
    "FetchUrlArgs",
    "GEOCODING_API_URL",
    "RESEND_API_URL",
    "SEARCH_MIN_SCORE",
    "SEARCH_TIMEOUT_SECONDS",
    "SEARCH_TOOL_SCHEMA",
    "SEND_EMAIL_TOOL_SCHEMA",
    "SSRFBlockedError",
    "SearchWebArgs",
    "SendEmailArgs",
    "TAVILY_API_URL",
    "TimeRange",
    "WEATHER_API_URL",
    "WEATHER_DESCRIPTIONS",
    "WEATHER_TIMEOUT_SECONDS",
    "WEATHER_TOOL_SCHEMA",
    "WeatherArgs",
    "build_default_registry",
    "fetch_url",
    "get_weather",
    "is_restricted_ip",
    "search_web",
    "send_email",
    "validate_public_url",
]
