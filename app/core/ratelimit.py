"""Fixed-window counters for rate limits and failed-login lockouts.

Redis (REDIS_URL) shares counts across workers and survives restarts; without it the
counts live in this process. Limits fail open: if Redis is down, requests go through
(ordering food matters more than throttling), and the error is logged.
"""

import logging
import math
import time
from collections import defaultdict

from fastapi import Request

from app.core.config import settings
from app.core.errors import AppError

log = logging.getLogger(__name__)


class MemoryCounter:
    def __init__(self) -> None:
        self._counts: dict[str, tuple[int, float]] = defaultdict(lambda: (0, 0.0))

    async def incr(self, key: str, window: int) -> tuple[int, int]:
        """Add one hit; returns (count in the current window, seconds until it resets)."""
        now = time.monotonic()
        count, expires = self._counts[key]
        if now >= expires:
            count, expires = 0, now + window
        count += 1
        self._counts[key] = (count, expires)
        return count, max(1, math.ceil(expires - now))

    async def get(self, key: str) -> tuple[int, int]:
        count, expires = self._counts.get(key, (0, 0.0))
        remaining = expires - time.monotonic()
        return (count, max(1, math.ceil(remaining))) if remaining > 0 else (0, 0)

    async def reset(self, key: str) -> None:
        self._counts.pop(key, None)

    def clear(self) -> None:
        self._counts.clear()


class RedisCounter:
    def __init__(self, url: str) -> None:
        import redis.asyncio as aioredis

        self._redis = aioredis.from_url(url, decode_responses=True)

    async def incr(self, key: str, window: int) -> tuple[int, int]:
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.incr("rl:" + key)
            pipe.expire("rl:" + key, window, nx=True)  # start the window on the first hit only
            pipe.ttl("rl:" + key)
            count, _, ttl = await pipe.execute()
        return int(count), max(1, int(ttl))

    async def get(self, key: str) -> tuple[int, int]:
        async with self._redis.pipeline(transaction=False) as pipe:
            pipe.get("rl:" + key)
            pipe.ttl("rl:" + key)
            count, ttl = await pipe.execute()
        return (int(count), max(1, int(ttl))) if count else (0, 0)

    async def reset(self, key: str) -> None:
        await self._redis.delete("rl:" + key)

    def clear(self) -> None:  # tests only
        pass


counter: MemoryCounter | RedisCounter = RedisCounter(settings.redis_url) if settings.redis_url else MemoryCounter()


def client_ip(request: Request) -> str:
    """The real client address. Behind Caddy this is correct because uvicorn runs with
    --proxy-headers (see Dockerfile); the API is never exposed directly."""
    return request.client.host if request.client else "unknown"


async def limit(key: str, max_hits: int, window: int) -> None:
    """Count one hit; 429 when over the limit."""
    if not settings.rate_limits_enabled:
        return
    try:
        count, retry_after = await counter.incr(key, window)
    except Exception:
        log.exception("Rate limiter unavailable; allowing request")
        return
    if count > max_hits:
        raise AppError(
            429,
            "rate_limited",
            "Too many requests. Please wait a moment and try again.",
            {"retry_after": retry_after},
        )


# ---------- failed staff logins: 10 per email per 15 minutes ----------

LOGIN_MAX_FAILURES = 10
LOGIN_WINDOW = 15 * 60


async def login_blocked(email: str) -> bool:
    try:
        count, _ = await counter.get(f"login-fail:{email}")
    except Exception:
        log.exception("Rate limiter unavailable; allowing login attempt")
        return False
    return count >= LOGIN_MAX_FAILURES


async def login_failed(email: str) -> None:
    try:
        await counter.incr(f"login-fail:{email}", LOGIN_WINDOW)
    except Exception:
        log.exception("Rate limiter unavailable")


async def login_succeeded(email: str) -> None:
    try:
        await counter.reset(f"login-fail:{email}")
    except Exception:
        log.exception("Rate limiter unavailable")
