import asyncio
import json
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Header, Request, Response, status
from fastapi.responses import StreamingResponse

from app.api.deps import AuthorizedOrder, CurrentSession, DbSession, Now
from app.core.config import settings
from app.core.security import order_access_token
from app.db.session import SessionLocal
from app.models.enums import TERMINAL_STATUSES
from app.schemas.common import error_responses
from app.schemas.orders import CreateIssueRequest, CreateOrderRequest, CreateOrderResponse, IssueOut, OrderOut
from app.services import orders as order_service
from app.services import payments
from app.services.events import broker

router = APIRouter(tags=["orders"])

IdempotencyKey = Annotated[
    str,
    Header(
        alias="Idempotency-Key",
        min_length=8,
        max_length=64,
        description="A UUID generated once per checkout attempt. Resending it returns the same order.",
    ),
]


@router.post(
    "/orders",
    response_model=CreateOrderResponse,
    status_code=status.HTTP_201_CREATED,
    responses={200: {"description": "Replay of an earlier request with the same Idempotency-Key"}}
    | error_responses(401, 409, 422),
)
async def create_order(
    body: CreateOrderRequest,
    ctx: CurrentSession,
    idempotency_key: IdempotencyKey,
    db: DbSession,
    now: Now,
    response: Response,
) -> CreateOrderResponse:
    """Prices, VAT and totals are computed here from the database. The client only sends
    product IDs, variant IDs and quantities, never prices."""
    order, created = await order_service.create_order(db, ctx, body, idempotency_key, now)
    if not created:
        response.status_code = status.HTTP_200_OK
    payment = await payments.ensure_payment(db, order)
    return CreateOrderResponse(
        order=order_service.order_out(order),
        access_token=order_access_token(order.id),
        status_url=order_service.status_url(order),
        payment=payment,
    )


@router.get("/orders/{order_id}", response_model=OrderOut, responses=error_responses(404))
async def get_order(order: AuthorizedOrder) -> OrderOut:
    return order_service.order_out(order)


@router.get(
    "/orders/{order_id}/events",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}} | error_responses(404),
)
async def order_events(order: AuthorizedOrder, request: Request) -> StreamingResponse:
    """Server-sent events. Use `new EventSource(url + "?token=...")`.

    Every message is `event: order` with the full order JSON as `data`: first a
    snapshot, then one per status change. The stream closes once the order is
    delivered or cancelled. EventSource reconnects by itself; also refetch
    GET /orders/{id} when the tab returns to the foreground.
    """
    order_id = order.id

    async def stream() -> AsyncIterator[str]:
        # Subscribe before reading the snapshot, so no change can slip in between.
        async with broker.subscribe(order_id) as queue:
            yield "retry: 3000\n\n"
            current = await _snapshot(order_id)
            yield _sse(current)
            if current.status in TERMINAL_STATUSES:
                return
            while not await request.is_disconnected():
                try:
                    await asyncio.wait_for(queue.get(), timeout=settings.sse_ping_seconds)
                except TimeoutError:
                    yield ": ping\n\n"
                    continue
                current = await _snapshot(order_id)
                yield _sse(current)
                if current.status in TERMINAL_STATUSES:
                    return

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _snapshot(order_id) -> OrderOut:
    # A short-lived DB session per message, so an open stream doesn't hold a connection.
    async with SessionLocal() as db:
        order = await order_service.load_order(db, order_id)
        assert order is not None
        return order_service.order_out(order)


def _sse(order: OrderOut) -> str:
    return f"event: order\ndata: {json.dumps(order.model_dump(mode='json'))}\n\n"


@router.post(
    "/orders/{order_id}/issues",
    response_model=IssueOut,
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(404, 422, 429),
)
async def create_issue(body: CreateIssueRequest, order: AuthorizedOrder, db: DbSession) -> IssueOut:
    issue = await order_service.create_issue(db, order, body)
    return IssueOut.model_validate(issue)
