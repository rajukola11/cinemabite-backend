"""Rate limits, the Redis event broker and Redis counters (with a real Redis if one is running)."""

import asyncio
import uuid

import pytest

from app.core.config import Settings
from app.core.ratelimit import RedisCounter
from app.seed import qr_token
from app.services.events import RedisBroker, order_channel

API = "/api/v1"
REDIS_URL = "redis://localhost:6379/15"


async def redis_available() -> bool:
    try:
        import redis.asyncio as aioredis

        r = aioredis.from_url(REDIS_URL)
        await r.ping()
        await r.aclose()
        return True
    except Exception:
        return False


# ---------- rate limits (in-memory backend in tests) ----------


async def test_qr_scans_limited_per_address(client, seeded):
    for _ in range(60):
        r = await client.post(f"{API}/sessions", json={"qr_token": qr_token(2, "B12")})
        assert r.status_code == 200
    r = await client.post(f"{API}/sessions", json={"qr_token": qr_token(2, "B12")})
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "rate_limited"
    assert 1 <= r.json()["error"]["details"]["retry_after"] <= 60


async def test_orders_limited_per_session(client, seeded):
    s = (await client.post(f"{API}/sessions", json={"qr_token": qr_token(2, "B12")})).json()
    headers = {"Authorization": f"Bearer {s['session_token']}"}
    body = {"items": [{"product_id": str(seeded.products["water"].id), "quantity": 1}]}
    codes = [
        (
            await client.post(f"{API}/orders", json=body, headers=headers | {"Idempotency-Key": str(uuid.uuid4())})
        ).status_code
        for _ in range(11)
    ]
    assert codes[:10] == [201] * 10
    assert codes[10] == 429


async def test_staff_login_limited_per_address(client, seeded):
    for i in range(30):
        await client.post(f"{API}/staff/auth/login", json={"email": f"x{i}@x.de", "password": "nope"})
    r = await client.post(f"{API}/staff/auth/login", json={"email": "y@x.de", "password": "nope"})
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "rate_limited"


def test_prod_requires_redis():
    with pytest.raises(ValueError, match="REDIS_URL"):
        Settings(_env_file=None, env="prod", secret_key="x" * 40, payment_provider="dev")


# ---------- Redis ----------


async def test_redis_broker_crosses_workers():
    """Two brokers = two API workers. A change published by one reaches a page held open by the other."""
    if not await redis_available():
        pytest.skip("no Redis on localhost:6379")
    worker_a, worker_b = RedisBroker(REDIS_URL), RedisBroker(REDIS_URL)
    await worker_a.start()
    await worker_b.start()
    try:
        await asyncio.wait_for(worker_b.listening.wait(), 5)
        channel = order_channel(uuid.uuid4())
        async with worker_b.subscribe(channel) as queue:
            await worker_a.publish(channel, {"type": "order", "status": "paid"})
            event = await asyncio.wait_for(queue.get(), 5)
        assert event == {"type": "order", "status": "paid"}
    finally:
        await worker_a.stop()
        await worker_b.stop()


async def test_redis_counter_window():
    if not await redis_available():
        pytest.skip("no Redis on localhost:6379")
    c = RedisCounter(REDIS_URL)
    key = f"test:{uuid.uuid4()}"
    assert (await c.incr(key, 60))[0] == 1
    count, ttl = await c.incr(key, 60)
    assert count == 2 and 1 <= ttl <= 60
    assert (await c.get(key))[0] == 2
    await c.reset(key)
    assert (await c.get(key)) == (0, 0)
