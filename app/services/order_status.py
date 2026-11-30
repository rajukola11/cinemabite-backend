"""The only place that changes an order's status. Staff endpoints and payment
webhooks will call change_status() too, so the rules live in one spot."""

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models import Order, OrderStatusEvent
from app.models.enums import OrderStatus as S
from app.services.events import broker

ALLOWED_TRANSITIONS: dict[S, frozenset[S]] = {
    S.PENDING_PAYMENT: frozenset({S.PAID, S.PAYMENT_FAILED, S.CANCELLED}),
    S.PAYMENT_FAILED: frozenset({S.PAID, S.CANCELLED}),
    S.PAID: frozenset({S.PREPARING, S.CANCELLED}),
    S.PREPARING: frozenset({S.READY, S.CANCELLED}),
    S.READY: frozenset({S.DELIVERING, S.DELIVERED, S.CANCELLED}),  # DELIVERED directly for pickup
    S.DELIVERING: frozenset({S.DELIVERED}),
    S.DELIVERED: frozenset(),
    S.CANCELLED: frozenset(),
}


async def change_status(db: AsyncSession, order: Order, new_status: S, now: datetime) -> Order:
    if new_status not in ALLOWED_TRANSITIONS[order.status]:
        raise AppError(
            409,
            "invalid_status_transition",
            f"Cannot change order from {order.status.value} to {new_status.value}.",
            {"from": order.status.value, "to": new_status.value},
        )
    order.status = new_status
    if new_status is S.PAID:
        order.paid_at = now
    db.add(OrderStatusEvent(order_id=order.id, status=new_status, created_at=now))
    await db.commit()

    # Publish only after commit, so listeners never see a status that was rolled back.
    broker.publish(order.id, {"type": "status", "status": new_status.value, "at": now.isoformat()})
    return order
