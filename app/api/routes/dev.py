"""Dev/test only (never mounted when ENV=prod). Stand-ins until Stripe and the
staff dashboard exist, so the customer frontend can be built end to end."""

import uuid

from fastapi import APIRouter

from app.api.deps import DbSession, Now
from app.core.errors import AppError
from app.models.enums import OrderStatus
from app.schemas.common import error_responses
from app.schemas.orders import DevStatusRequest, OrderOut
from app.services import order_status
from app.services import orders as order_service

router = APIRouter(prefix="/dev", tags=["dev"])


async def _load(db: DbSession, order_id: uuid.UUID):
    order = await order_service.load_order(db, order_id)
    if order is None:
        raise AppError(404, "order_not_found", "Order not found.")
    return order


@router.post("/orders/{order_id}/simulate-payment", response_model=OrderOut, responses=error_responses(404, 409))
async def simulate_payment(order_id: uuid.UUID, db: DbSession, now: Now) -> OrderOut:
    """Pretend the payment provider's webhook confirmed payment."""
    order = await _load(db, order_id)
    await order_status.change_status(db, order, OrderStatus.PAID, now)
    return order_service.order_out(await _load(db, order_id))


@router.post("/orders/{order_id}/status", response_model=OrderOut, responses=error_responses(404, 409))
async def set_status(order_id: uuid.UUID, body: DevStatusRequest, db: DbSession, now: Now) -> OrderOut:
    """Pretend staff moved the order (preparing, ready, delivering, delivered)."""
    order = await _load(db, order_id)
    await order_status.change_status(db, order, body.status, now)
    return order_service.order_out(await _load(db, order_id))
