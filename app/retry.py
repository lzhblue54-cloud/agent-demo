"""指数退避 + Full Jitter 重试策略：严格区分瞬时可重试故障与副作用/鉴权异常。"""

import asyncio
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    InternalServerError,
    RateLimitError,
)


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """退避重试配置（max_attempts 包含首次请求）。"""

    max_attempts: int = 3
    base_delay: float = 0.5
    max_delay: float = 8.0


def is_retryable_llm_error(exc: Exception) -> bool:
    """仅对 429 / 5xx / 建连与超时异常重试；401 鉴权或 400 参数错立即失败。"""
    if isinstance(exc, AuthenticationError):
        return False
    if isinstance(
        exc,
        (RateLimitError, APIConnectionError, APITimeoutError, InternalServerError),
    ):
        return True
    if isinstance(exc, APIStatusError):
        status = getattr(exc, "status_code", 0)
        return status == 429 or status >= 500
    return False


def is_retryable_http_error(exc: Exception) -> bool:
    """判断只读 HTTP 网络层异常是否可重试。"""
    return isinstance(
        exc,
        (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError),
    )


def is_retryable_http_status(status_code: int) -> bool:
    """判断 HTTP 状态码是否属于瞬时限流或服务端错误（429 / 5xx）。"""
    return status_code == 429 or 500 <= status_code < 600


def compute_backoff_delay(
    attempt: int,
    *,
    base_delay: float,
    max_delay: float,
    rng: Callable[[float, float], float] = random.uniform,
) -> float:
    """按 Full Jitter 计算第 attempt 次重试前的随机等待秒数。"""
    ceiling = min(max_delay, base_delay * (2**attempt))
    if ceiling <= 0:
        return 0.0
    return max(0.0, float(rng(0.0, ceiling)))


async def retry_async[T](
    operation: Callable[[], Awaitable[T]],
    *,
    policy: RetryPolicy | None = None,
    is_retryable: Callable[[Exception], bool],
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    rng: Callable[[float, float], float] = random.uniform,
    on_retry: Callable[[int, Exception, float], None] | None = None,
) -> T:
    """执行异步操作，并在命中可重试异常时按指数退避 + 抖动重试。"""
    cfg = policy or RetryPolicy()
    attempts = max(1, cfg.max_attempts)

    for attempt in range(attempts):
        try:
            return await operation()
        except Exception as exc:
            if attempt >= attempts - 1 or not is_retryable(exc):
                raise
            delay = compute_backoff_delay(
                attempt,
                base_delay=cfg.base_delay,
                max_delay=cfg.max_delay,
                rng=rng,
            )
            if on_retry is not None:
                on_retry(attempt + 1, exc, delay)
            await sleep(delay)

    raise AssertionError("unreachable")  # pragma: no cover


async def request_with_retry(
    request_fn: Callable[[], Awaitable[httpx.Response]],
    *,
    policy: RetryPolicy | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    rng: Callable[[float, float], float] = random.uniform,
    on_retry: Callable[[int, Exception | int, float], None] | None = None,
) -> httpx.Response:
    """针对只读 HTTP 请求的重试封装，同时处理瞬时网络异常与 429/5xx 状态码。"""
    cfg = policy or RetryPolicy()
    attempts = max(1, cfg.max_attempts)

    for attempt in range(attempts):
        try:
            response = await request_fn()
        except Exception as exc:
            if attempt >= attempts - 1 or not is_retryable_http_error(exc):
                raise
            delay = compute_backoff_delay(
                attempt,
                base_delay=cfg.base_delay,
                max_delay=cfg.max_delay,
                rng=rng,
            )
            if on_retry is not None:
                on_retry(attempt + 1, exc, delay)
            await sleep(delay)
            continue

        if is_retryable_http_status(response.status_code) and attempt < attempts - 1:
            delay = compute_backoff_delay(
                attempt,
                base_delay=cfg.base_delay,
                max_delay=cfg.max_delay,
                rng=rng,
            )
            if on_retry is not None:
                on_retry(attempt + 1, response.status_code, delay)
            await sleep(delay)
            continue

        return response

    raise AssertionError("unreachable")  # pragma: no cover
