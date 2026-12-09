import asyncio
import json
import uuid
from collections.abc import AsyncIterator

from fastapi import APIRouter, Request, Response, status
from fastapi.responses import StreamingResponse

from app.api.deps import CurrentStaff, DbSession, Now
from app.core.clock import utcnow
from app.core.config import settings
from app.core.errors import AppError
from app.core.ratelimit import client_ip, limit, login_blocked, login_failed, login_succeeded
from app.db.session import SessionLocal
from app.models import StaffUser
from app.schemas.common import error_responses
from app.schemas.staff import (
    LoginRequest,
    LoginResponse,
    StaffCinemaOut,
    StaffOrderList,
    StaffOrderOut,
    StaffOut,
    StaffStatusRequest,
)
from app.services import staff_auth, staff_orders
from app.services.events import broker, cinema_channel

router = APIRouter(prefix="/staff", tags=["staff"])


def _staff_out(staff: StaffUser) -> StaffOut:
    return StaffOut(
        id=staff.id,
        name=staff.name,
        email=staff.email,
        role=staff.role,
        cinema=StaffCinemaOut.model_validate(staff.cinema),
    )


# ---------- auth ----------


@router.post("/auth/login", response_model=LoginResponse, responses=error_responses(401, 429))
async def login(body: LoginRequest, request: Request, db: DbSession, now: Now) -> LoginResponse:
    # Per address (password spraying across many emails) and per email (guessing one password).
    await limit(f"login-ip:{client_ip(request)}", max_hits=30, window=15 * 60)
    key = staff_auth.normalize_email(body.email)
    if await login_blocked(key):
        raise AppError(429, "too_many_attempts", "Too many failed sign-ins. Please wait 15 minutes.")
    try:
        user, session, token = await staff_auth.login(db, body.email, body.password, now)
    except AppError:
        await login_failed(key)
        raise
    await login_succeeded(key)
    return LoginResponse(token=token, expires_at=session.expires_at, staff=_staff_out(user))


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses(401))
async def logout(ctx: CurrentStaff, db: DbSession, now: Now) -> Response:
    await staff_auth.logout(db, ctx.session, now)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me", response_model=StaffOut, responses=error_responses(401))
async def me(ctx: CurrentStaff) -> StaffOut:
    return _staff_out(ctx.staff)


# ---------- orders ----------


@router.get("/orders", response_model=StaffOrderList, responses=error_responses(401))
async def list_orders(ctx: CurrentStaff, db: DbSession, now: Now, include_recent: bool = True) -> StaffOrderList:
    """Paid and unfinished orders of the staff member's cinema, oldest first.
    `include_recent` adds orders delivered or cancelled in the last 3 hours."""
    orders = await staff_orders.list_orders(db, ctx.staff, now, include_recent)
    return StaffOrderList(orders=[staff_orders.staff_order_out(o, ctx.staff) for o in orders], server_time=now)


@router.post(
    "/orders/{order_id}/status",
    response_model=StaffOrderOut,
    responses=error_responses(401, 403, 404, 409, 422),
)
async def change_status(
    order_id: uuid.UUID, body: StaffStatusRequest, ctx: CurrentStaff, db: DbSession, now: Now
) -> StaffOrderOut:
    """Kitchen: paid → preparing → ready (or cancel). Runner: ready → delivering → delivered.
    Manager: any staff step. `expected_status` guards against two people tapping at once."""
    order = await staff_orders.change_status(
        db, ctx.staff, order_id, body.status, body.expected_status, body.cancel_reason, now
    )
    return staff_orders.staff_order_out(order, ctx.staff)


@router.post("/issues/{issue_id}/resolve", response_model=StaffOrderOut, responses=error_responses(401, 404))
async def resolve_issue(issue_id: uuid.UUID, ctx: CurrentStaff, db: DbSession, now: Now) -> StaffOrderOut:
    order = await staff_orders.resolve_issue(db, ctx.staff, issue_id, now)
    return staff_orders.staff_order_out(order, ctx.staff)


@router.get(
    "/orders/events",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}} | error_responses(401),
)
async def order_events(ctx: CurrentStaff, request: Request, now: Now, db: DbSession) -> StreamingResponse:
    """Live feed for the board. Authenticated with the Authorization header, so read it
    with fetch() rather than EventSource (which can't send headers).

    - `event: snapshot` — `{"orders": [...], "server_time": ...}`, same as GET /staff/orders
    - `event: order` — one StaffOrderOut, whenever an order is paid, changes status or gets an issue

    The stream ends when the staff session expires; sign in again and reconnect.
    """
    staff_id, cinema_id = ctx.staff.id, ctx.staff.cinema_id
    expires_at = ctx.session.expires_at
    # Release the request's DB connection before streaming (see orders.order_events).
    await db.close()

    async def stream() -> AsyncIterator[str]:
        async with broker.subscribe(cinema_channel(cinema_id)) as queue:
            yield "retry: 3000\n\n"
            async with SessionLocal() as db:
                staff = await db.get(StaffUser, staff_id)
                orders = await staff_orders.list_orders(db, staff, now, include_recent=True)
                snapshot = StaffOrderList(
                    orders=[staff_orders.staff_order_out(o, staff) for o in orders], server_time=now
                )
            yield _sse("snapshot", snapshot.model_dump(mode="json"))

            while not await request.is_disconnected():
                if utcnow() >= expires_at:
                    return
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=settings.sse_ping_seconds)
                except TimeoutError:
                    yield ": ping\n\n"
                    continue
                out = await _load_for_staff(staff_id, uuid.UUID(event["order_id"]))
                if out is not None:
                    yield _sse("order", out.model_dump(mode="json"))

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _load_for_staff(staff_id: uuid.UUID, order_id: uuid.UUID) -> StaffOrderOut | None:
    async with SessionLocal() as db:
        staff = await db.get(StaffUser, staff_id)
        if staff is None or not staff.is_active:
            return None
        try:
            order = await staff_orders.get_order(db, staff, order_id)
        except AppError:
            return None  # e.g. still pending payment
        return staff_orders.staff_order_out(order, staff)


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"
