"""Pushes order changes to open SSE connections.

Channels (strings):
  order_channel(order_id)       one order (guest status page)
  cinema_channel(cinema_id)     every order of a cinema (staff board)

Two backends, same interface:
- LocalBroker: in-process. Fine for development and tests, or a single API worker.
- RedisBroker (REDIS_URL set): every worker publishes to Redis and runs ONE listener
  connection that receives all CinemaBite events and hands them to its local subscribers.
  So any worker can serve any page, and 500 open pages still use one Redis connection
  per worker.

Events can be lost (Redis restart, network blip). That's acceptable: pages refetch
the full state when they reconnect or come back to the foreground.
"""

import asyncio
import json
import logging
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

from app.core.config import settings

log = logging.getLogger(__name__)
PREFIX = "cb:"


def order_channel(order_id: uuid.UUID) -> str:
    return f"order:{order_id}"


def cinema_channel(cinema_id: uuid.UUID) -> str:
    return f"cinema:{cinema_id}"


class LocalBroker:
    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)

    def deliver(self, channel: str, event: dict[str, Any]) -> None:
        for queue in list(self._subscribers.get(channel, ())):
            with suppress(asyncio.QueueFull):  # a stalled client resyncs on reconnect
                queue.put_nowait(event)

    async def publish(self, channel: str, event: dict[str, Any]) -> None:
        self.deliver(channel, event)

    @asynccontextmanager
    async def subscribe(self, channel: str) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._subscribers[channel].add(queue)
        try:
            yield queue
        finally:
            subs = self._subscribers.get(channel)
            if subs is not None:
                subs.discard(queue)
                if not subs:
                    del self._subscribers[channel]

    def subscriber_count(self, channel: str) -> int:
        return len(self._subscribers.get(channel, ()))

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def ping(self) -> bool:
        return True


class RedisBroker(LocalBroker):
    def __init__(self, url: str) -> None:
        super().__init__()
        self._url = url
        self._redis = None
        self._task: asyncio.Task | None = None
        self.listening = asyncio.Event()

    async def start(self) -> None:
        import redis.asyncio as aioredis

        self._redis = aioredis.from_url(self._url, decode_responses=True)
        self._task = asyncio.create_task(self._listen(), name="redis-broker-listener")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
        if self._redis:
            await self._redis.aclose()

    async def ping(self) -> bool:
        try:
            return bool(await self._redis.ping())
        except Exception:
            return False

    async def publish(self, channel: str, event: dict[str, Any]) -> None:
        try:
            await self._redis.publish(PREFIX + channel, json.dumps(event))
        except Exception:
            # The order change is already committed. Pages catch up when they reconnect.
            log.exception("Redis publish failed; delivering locally only")
            self.deliver(channel, event)

    async def _listen(self) -> None:
        delay = 1.0
        while True:
            pubsub = self._redis.pubsub()
            try:
                await pubsub.psubscribe(PREFIX + "*")
                self.listening.set()
                delay = 1.0
                async for message in pubsub.listen():
                    if message["type"] != "pmessage":
                        continue
                    channel = message["channel"].removeprefix(PREFIX)
                    try:
                        self.deliver(channel, json.loads(message["data"]))
                    except ValueError:
                        log.warning("Ignoring malformed event on %s", channel)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.listening.clear()
                log.exception("Redis listener lost; reconnecting in %.0fs", delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)
            finally:
                with suppress(Exception):
                    await pubsub.aclose()


def make_broker() -> LocalBroker:
    return RedisBroker(settings.redis_url) if settings.redis_url else LocalBroker()


broker = make_broker()
