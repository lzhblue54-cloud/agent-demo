"""指数退避 + Full Jitter 重试策略单元测试。"""

from types import SimpleNamespace

import httpx2
import pytest
from openai import APIConnectionError, AuthenticationError, RateLimitError

from app.retry import (
    RetryPolicy,
    compute_backoff_delay,
    is_retryable_http_error,
    is_retryable_http_status,
    is_retryable_llm_error,
    retry_async,
)


@pytest.mark.asyncio
async def test_retry_async_succeeds_after_transient_429_and_connection_errors() -> None:
    req = httpx2.Request("POST", "https://api.deepseek.com/v1/chat/completions")
    attempts = 0
    recorded_delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        recorded_delays.append(delay)

    async def flaky_op() -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RateLimitError(
                "rate limit", response=httpx2.Response(429, request=req), body=None
            )
        if attempts == 2:
            raise APIConnectionError(message="reset", request=req)
        return "ok"

    result = await retry_async(
        flaky_op,
        policy=RetryPolicy(max_attempts=3, base_delay=0.5, max_delay=4.0),
        is_retryable=is_retryable_llm_error,
        sleep=fake_sleep,
        rng=lambda lo, hi: (lo + hi) / 2,
    )

    assert result == "ok"
    assert attempts == 3
    assert recorded_delays == [0.25, 0.5]


@pytest.mark.asyncio
async def test_retry_async_does_not_retry_401_authentication_error() -> None:
    req = httpx2.Request("POST", "https://api.deepseek.com/v1/chat/completions")
    attempts = 0

    async def fail_auth() -> str:
        nonlocal attempts
        attempts += 1
        raise AuthenticationError(
            "bad key", response=httpx2.Response(401, request=req), body=None
        )

    with pytest.raises(AuthenticationError):
        await retry_async(
            fail_auth,
            policy=RetryPolicy(max_attempts=3),
            is_retryable=is_retryable_llm_error,
            sleep=lambda _d: pytest.fail("should not sleep on non-retryable error"),  # type: ignore[arg-type, return-value]
        )

    assert attempts == 1


@pytest.mark.asyncio
async def test_retry_async_exhausts_max_attempts_with_full_jitter_bounds() -> None:
    req = httpx2.Request("POST", "https://api.deepseek.com/v1/chat/completions")
    sleeps: list[float] = []
    retries: list[int] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async def always_rate_limited() -> str:
        raise RateLimitError(
            "429", response=httpx2.Response(429, request=req), body=None
        )

    with pytest.raises(RateLimitError):
        await retry_async(
            always_rate_limited,
            policy=RetryPolicy(max_attempts=3, base_delay=1.0, max_delay=1.5),
            is_retryable=is_retryable_llm_error,
            sleep=fake_sleep,
            rng=lambda _lo, hi: hi,
            on_retry=lambda n, _exc, _d: retries.append(n),
        )

    assert retries == [1, 2]
    assert sleeps == [1.0, 1.5]
    assert compute_backoff_delay(2, base_delay=1.0, max_delay=3.0, rng=lambda _a, b: b) == 3.0
    assert is_retryable_http_status(429) is True
    assert is_retryable_http_status(503) is True
    assert is_retryable_http_status(404) is False
    assert is_retryable_http_error(SimpleNamespace()) is False  # type: ignore[arg-type]
