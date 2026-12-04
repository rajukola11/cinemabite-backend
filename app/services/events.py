"""Pushes order changes to open SSE connections.

Channels:
  order_id                      one order (customer status page)
  cinema_channel(cinema_id)     every order of a cinema (staff board)

In-process only: correct for one API process. Before running several workers or
servers, swap this for Redis pub/sub behind the same publish/subscribe interface.
"""

import asyncio
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator, Hashable
from contextlib import asynccontextmanager
from typing import Any


class OrderEventBroker:
    def __init__(self) -> None:
        self._subscribers: dict[Hashable, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)

    def publish(self, channel: Hashable, event: dict[str, Any]) -> None:
        for queue in list(self._subscribers.get(channel, ())):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                # A stalled client; it will resync from the snapshot on reconnect.
                pass

    @asynccontextmanager
    async def subscribe(self, channel: Hashable) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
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

    def subscriber_count(self, channel: Hashable) -> int:
        return len(self._subscribers.get(channel, ()))


def cinema_channel(cinema_id: uuid.UUID) -> tuple[str, uuid.UUID]:
    return ("cinema", cinema_id)


broker = OrderEventBroker()
