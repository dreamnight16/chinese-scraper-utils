"""异步速率限制器 — 请求间最小间隔 + 指数退避重试。"""

from __future__ import annotations

import asyncio
import functools
import random
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, NoReturn, ParamSpec, TypeVar

import httpx

from chinese_scraper_utils.errors import NetworkError, RateLimitError

# 与 _ai.py 中的 DeepSeekClient 保持一致
_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})

# 服务端可能要求长时间等待；封顶避免单个请求无限占住调用方队列。
_MAX_RETRY_AFTER = 60.0

_ResponseT = TypeVar("_ResponseT")
_P = ParamSpec("_P")


def _retry_after_seconds(response: Any) -> float | None:
    """解析 Retry-After（秒数或 HTTP-date），返回封顶后的秒数。"""
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    try:
        raw = headers.get("retry-after")
    except (AttributeError, TypeError):
        return None
    if raw is None:
        return None

    value = str(raw).strip()
    if not value:
        return None

    try:
        seconds = float(value)
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=UTC)
        seconds = (retry_at - datetime.now(UTC)).total_seconds()

    if seconds != seconds or seconds < 0:  # NaN 或已过期的 HTTP-date
        return None
    return min(seconds, _MAX_RETRY_AFTER)


def _retry_sleep(attempt: int, retry_after: float | None) -> float:
    if retry_after is not None:
        return retry_after
    return (2 ** attempt) * (0.5 + random.random())  # nosec B311


def _request_url(exc: BaseException) -> str:
    request = getattr(exc, "request", None)
    url = getattr(request, "url", None) if request is not None else None
    return str(url) if url else ""


def _response_url(response: Any) -> str:
    url = getattr(response, "url", None)
    return str(url) if url else ""


def _raise_exhausted(status: int, message: str, url: str, retry_after: float | None) -> NoReturn:
    if status == 429:
        raise RateLimitError(message, retry_after=retry_after)
    raise NetworkError(message, url=url)


class RateLimiter:
    """异步速率限制器，保证两次请求之间至少间隔 min_interval 秒。"""

    def __init__(self, min_interval: float = 2.0):
        if min_interval < 0:
            raise ValueError("min_interval must be >= 0")
        self.min_interval = min_interval
        self._last_request: float | None = None
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        """等待直到可以发起下一次请求。使用锁防止 TOCTOU 竞态。"""
        async with self._lock:
            if self._last_request is not None:
                elapsed = time.monotonic() - self._last_request
                if elapsed < self.min_interval:
                    await asyncio.sleep(self.min_interval - elapsed)
            self._last_request = time.monotonic()

    async def fetch_with_retry(
        self,
        fetch_fn: Callable[[], Awaitable[_ResponseT]],
        max_retries: int = 3,
    ) -> _ResponseT:
        """带指数退避 + jitter 的请求包装器。

        max_retries 是最大尝试次数，不是首次调用之外的重试次数。只重试
        429/500/502/503/504 状态和传输类异常；最终 429 抛 RateLimitError，
        最终 5xx 或传输异常抛 NetworkError。非重试状态（如 404）和非瞬态
        异常立即原样抛出，不消耗重试预算。

        fetch_fn: 无参异步函数，返回带 status_code 的响应对象。
        """
        if max_retries < 1:
            raise ValueError("max_retries must be >= 1")

        last_exc: BaseException | None = None
        for attempt in range(max_retries):
            await self.wait()
            try:
                response = await fetch_fn()
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status not in _RETRYABLE_STATUSES:
                    raise
                retry_after = _retry_after_seconds(exc.response)
                if attempt == max_retries - 1:
                    _raise_exhausted(status, str(exc), _request_url(exc), retry_after)
                await asyncio.sleep(_retry_sleep(attempt, retry_after))
                continue
            except (httpx.TransportError, ConnectionError, TimeoutError) as exc:
                last_exc = exc
                if attempt == max_retries - 1:
                    break
                await asyncio.sleep(_retry_sleep(attempt, None))
                continue

            response_status = getattr(response, "status_code", None)
            if response_status in _RETRYABLE_STATUSES:
                retry_after = _retry_after_seconds(response)
                if attempt == max_retries - 1:
                    _raise_exhausted(
                        response_status,
                        f"HTTP {response_status} after {max_retries} attempts",
                        _response_url(response),
                        retry_after,
                    )
                await asyncio.sleep(_retry_sleep(attempt, retry_after))
                continue
            return response

        if last_exc is None:
            raise RuntimeError("retry loop ended without a captured exception")
        if isinstance(last_exc, httpx.HTTPError):
            raise NetworkError(str(last_exc), url=_request_url(last_exc)) from last_exc
        raise last_exc

    def limit(self, func: Callable[_P, Awaitable[_ResponseT]]) -> Callable[_P, Awaitable[_ResponseT]]:
        """装饰器：为异步函数添加速率限制。

        Usage:
            limiter = RateLimiter(min_interval=1.0)

            @limiter.limit
            async def fetch(url: str) -> dict:
                ...
        """

        @functools.wraps(func)
        async def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _ResponseT:
            await self.wait()
            return await func(*args, **kwargs)

        return wrapper
