"""Tests for _rate_limit.py — RateLimiter."""

import asyncio
import time
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from chinese_scraper_utils import RateLimiter
from chinese_scraper_utils.errors import NetworkError, RateLimitError


class FakeResponse:
    def __init__(self, status_code: int, headers: dict[str, str] | None = None, url: str = ""):
        self.status_code = status_code
        self.headers = httpx.Headers(headers or {})
        self.url = url


def _status_error(status: int, headers: dict[str, str] | None = None) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://example.com/api")
    response = httpx.Response(status, request=request, headers=headers or {})
    return httpx.HTTPStatusError(f"HTTP {status}", request=request, response=response)


class TestRateLimiterWait:
    def test_wait_enforces_interval(self):
        limiter = RateLimiter(min_interval=0.1)
        t0 = time.monotonic()
        asyncio.run(limiter.wait())
        t1 = time.monotonic()
        assert t1 - t0 < 0.05  # first call should be instant

        asyncio.run(limiter.wait())
        t2 = time.monotonic()
        assert t2 - t1 >= 0.09  # second call should wait ~0.1s

    def test_wait_concurrent_safety(self):
        """TOCTOU regression: two concurrent waits should each get their own slot."""
        limiter = RateLimiter(min_interval=0.05)

        async def concurrent_waits():
            t0 = time.monotonic()
            await asyncio.gather(
                limiter.wait(),
                limiter.wait(),
            )
            elapsed = time.monotonic() - t0
            # 两个等待串行执行应该至少 0.05s 间隔
            assert elapsed >= 0.04

        asyncio.run(concurrent_waits())

    def test_default_interval(self):
        limiter = RateLimiter()
        assert limiter.min_interval == 2.0

    def test_negative_interval_rejected(self):
        with pytest.raises(ValueError, match="min_interval"):
            RateLimiter(min_interval=-0.1)


class TestFetchWithRetry:
    def test_successful_fetch(self):
        limiter = RateLimiter(min_interval=0.01)

        async def fetch():
            return FakeResponse(200)

        resp = asyncio.run(limiter.fetch_with_retry(fetch))
        assert resp.status_code == 200

    def test_retry_on_429(self):
        limiter = RateLimiter(min_interval=0.01)
        call_count = [0]

        async def fetch():
            call_count[0] += 1
            return FakeResponse(429 if call_count[0] < 2 else 200)

        with patch("chinese_scraper_utils._rate_limit.asyncio.sleep", new_callable=AsyncMock):
            resp = asyncio.run(limiter.fetch_with_retry(fetch, max_retries=3))
        assert resp.status_code == 200
        assert call_count[0] == 2

    def test_retry_on_exception(self):
        limiter = RateLimiter(min_interval=0.01)
        call_count = [0]

        async def fetch():
            call_count[0] += 1
            if call_count[0] < 2:
                raise ConnectionError("fail")
            return FakeResponse(200)

        with patch("chinese_scraper_utils._rate_limit.asyncio.sleep", new_callable=AsyncMock):
            resp = asyncio.run(limiter.fetch_with_retry(fetch, max_retries=3))
        assert resp.status_code == 200
        assert call_count[0] == 2

    def test_max_retries_exceeded(self):
        limiter = RateLimiter(min_interval=0.01)

        async def fetch():
            raise ConnectionError("always fails")

        with (
            patch("chinese_scraper_utils._rate_limit.asyncio.sleep", new_callable=AsyncMock),
            pytest.raises(ConnectionError),
        ):
            asyncio.run(limiter.fetch_with_retry(fetch, max_retries=2))

    def test_max_retries_is_attempt_count(self):
        limiter = RateLimiter(min_interval=0.01)
        call_count = [0]

        async def fetch():
            call_count[0] += 1
            raise ConnectionError("always fails")

        with (
            patch("chinese_scraper_utils._rate_limit.asyncio.sleep", new_callable=AsyncMock),
            pytest.raises(ConnectionError),
        ):
            asyncio.run(limiter.fetch_with_retry(fetch, max_retries=1))
        assert call_count[0] == 1

    def test_max_retries_must_be_positive(self):
        limiter = RateLimiter(min_interval=0.01)

        async def fetch():
            return FakeResponse(200)

        with pytest.raises(ValueError, match="max_retries"):
            asyncio.run(limiter.fetch_with_retry(fetch, max_retries=0))

    def test_non_retryable_response_returned(self):
        limiter = RateLimiter(min_interval=0.01)
        call_count = [0]

        async def fetch():
            call_count[0] += 1
            return FakeResponse(404)

        resp = asyncio.run(limiter.fetch_with_retry(fetch, max_retries=3))
        assert resp.status_code == 404
        assert call_count[0] == 1

    def test_non_transient_exception_not_retried(self):
        limiter = RateLimiter(min_interval=0.01)
        call_count = [0]

        async def fetch():
            call_count[0] += 1
            raise ValueError("bad input")

        with pytest.raises(ValueError, match="bad input"):
            asyncio.run(limiter.fetch_with_retry(fetch, max_retries=3))
        assert call_count[0] == 1

    def test_retry_after_seconds_controls_sleep(self):
        limiter = RateLimiter(min_interval=0.0)
        call_count = [0]

        async def fetch():
            call_count[0] += 1
            if call_count[0] == 1:
                return FakeResponse(429, headers={"Retry-After": "2"})
            return FakeResponse(200)

        with patch("chinese_scraper_utils._rate_limit.asyncio.sleep", new_callable=AsyncMock) as sleep:
            resp = asyncio.run(limiter.fetch_with_retry(fetch, max_retries=2))
        assert resp.status_code == 200
        assert sleep.await_args.args[0] == 2.0

    def test_retry_after_http_date_controls_sleep(self):
        limiter = RateLimiter(min_interval=0.0)
        call_count = [0]
        retry_at = format_datetime(datetime.now(UTC) + timedelta(seconds=30), usegmt=True)

        async def fetch():
            call_count[0] += 1
            if call_count[0] == 1:
                return FakeResponse(429, headers={"Retry-After": retry_at})
            return FakeResponse(200)

        with patch("chinese_scraper_utils._rate_limit.asyncio.sleep", new_callable=AsyncMock) as sleep:
            asyncio.run(limiter.fetch_with_retry(fetch, max_retries=2))
        assert 20.0 <= sleep.await_args.args[0] <= 30.0

    def test_invalid_retry_after_falls_back_to_backoff(self):
        limiter = RateLimiter(min_interval=0.0)
        call_count = [0]

        async def fetch():
            call_count[0] += 1
            if call_count[0] == 1:
                return FakeResponse(429, headers={"Retry-After": "not-a-date"})
            return FakeResponse(200)

        with patch("chinese_scraper_utils._rate_limit.asyncio.sleep", new_callable=AsyncMock) as sleep:
            asyncio.run(limiter.fetch_with_retry(fetch, max_retries=2))
        assert 0.5 <= sleep.await_args.args[0] < 1.5

    def test_retry_after_capped_at_sixty_seconds(self):
        limiter = RateLimiter(min_interval=0.0)
        call_count = [0]

        async def fetch():
            call_count[0] += 1
            if call_count[0] == 1:
                return FakeResponse(429, headers={"Retry-After": "120"})
            return FakeResponse(200)

        with patch("chinese_scraper_utils._rate_limit.asyncio.sleep", new_callable=AsyncMock) as sleep:
            asyncio.run(limiter.fetch_with_retry(fetch, max_retries=2))
        assert sleep.await_args.args[0] == 60.0


class TestFetchWithRetryErrors:
    def test_raises_rate_limit_error_on_429(self):
        limiter = RateLimiter(min_interval=0.01)

        async def fetch():
            return FakeResponse(429)

        with (
            patch("chinese_scraper_utils._rate_limit.asyncio.sleep", new_callable=AsyncMock),
            pytest.raises(RateLimitError),
        ):
            asyncio.run(limiter.fetch_with_retry(fetch, max_retries=2))

    def test_429_exhaustion_reports_retry_after(self):
        limiter = RateLimiter(min_interval=0.01)

        async def fetch():
            return FakeResponse(429, headers={"Retry-After": "7"})

        with pytest.raises(RateLimitError) as info:
            asyncio.run(limiter.fetch_with_retry(fetch, max_retries=1))
        assert info.value.retry_after == 7.0

    def test_5xx_exhaustion_raises_network_error(self):
        limiter = RateLimiter(min_interval=0.01)

        async def fetch():
            return FakeResponse(500, url="https://example.com/api")

        with (
            patch("chinese_scraper_utils._rate_limit.asyncio.sleep", new_callable=AsyncMock),
            pytest.raises(NetworkError) as info,
        ):
            asyncio.run(limiter.fetch_with_retry(fetch, max_retries=2))
        assert "HTTP 500" in str(info.value)
        assert info.value.url == "https://example.com/api"

    def test_raises_network_error_on_http_error(self):
        limiter = RateLimiter(min_interval=0.01)
        request = httpx.Request("GET", "https://example.com/api")

        async def fetch():
            raise httpx.ConnectError("connection refused", request=request)

        with (
            patch("chinese_scraper_utils._rate_limit.asyncio.sleep", new_callable=AsyncMock),
            pytest.raises(NetworkError) as info,
        ):
            asyncio.run(limiter.fetch_with_retry(fetch, max_retries=2))
        assert info.value.url == "https://example.com/api"

    def test_retryable_status_exception_is_retried(self):
        limiter = RateLimiter(min_interval=0.0)
        call_count = [0]

        async def fetch():
            call_count[0] += 1
            if call_count[0] == 1:
                raise _status_error(503, headers={"Retry-After": "1"})
            return FakeResponse(200)

        with patch("chinese_scraper_utils._rate_limit.asyncio.sleep", new_callable=AsyncMock) as sleep:
            resp = asyncio.run(limiter.fetch_with_retry(fetch, max_retries=2))
        assert resp.status_code == 200
        assert sleep.await_args.args[0] == 1.0

    def test_non_retryable_status_exception_not_retried(self):
        limiter = RateLimiter(min_interval=0.01)
        call_count = [0]
        error = _status_error(404)

        async def fetch():
            call_count[0] += 1
            raise error

        with pytest.raises(httpx.HTTPStatusError) as info:
            asyncio.run(limiter.fetch_with_retry(fetch, max_retries=3))
        assert info.value is error
        assert call_count[0] == 1

    def test_builtin_timeout_error_propagates_unchanged(self):
        limiter = RateLimiter(min_interval=0.01)

        async def fetch():
            raise TimeoutError("slow")

        with (
            patch("chinese_scraper_utils._rate_limit.asyncio.sleep", new_callable=AsyncMock),
            pytest.raises(TimeoutError, match="slow"),
        ):
            asyncio.run(limiter.fetch_with_retry(fetch, max_retries=2))


class TestRateLimitDecorator:
    def test_decorator_works(self):
        limiter = RateLimiter(min_interval=0.01)

        @limiter.limit
        async def fetch(x):
            return x * 2

        result = asyncio.run(fetch(5))
        assert result == 10

    def test_decorator_preserves_name(self):
        limiter = RateLimiter(min_interval=0.01)

        @limiter.limit
        async def my_func():
            pass

        assert my_func.__name__ == "my_func"
