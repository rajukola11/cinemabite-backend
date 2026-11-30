"""Pushes order status changes to open SSE connections.

In-process only: correct for one API process. Before running several workers or
servers, swap this for Redis pub/sub behind the same publish/subscribe interface.
"""

import asyncio
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any


class OrderEventBroker:
    def __init__(self) -> None:
        self._subscribers: dict[uuid.UUID, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)

    def publish(self, order_id: uuid.UUID, event: dict[str, Any]) -> None:
        for queue in list(self._subscribers.get(order_id, ())):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                # A stalled client; it will resync from the snapshot on reconnect.
                pass

    @asynccontextmanager
    async def subscribe(self, order_id: uuid.UUID) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._subscribers[order_id].add(queue)
        try:
            yield queue
        finally:
            subs = self._subscribers.get(order_id)
            if subs is not None:
                subs.discard(queue)
                if not subs:
                    del self._subscribers[order_id]

    def subscriber_count(self, order_id: uuid.UUID) -> int:
        return len(self._subscribers.get(order_id, ()))


broker = OrderEventBroker()
