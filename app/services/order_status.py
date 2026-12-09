"""The only place that changes an order's status. Customer payment, staff actions and
(later) payment webhooks all go through change_status(), so the rules live in one spot."""

import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models import Order, OrderStatusEvent
from app.models.enums import OrderStatus as S
from app.models.enums import StaffRole
from app.services.events import broker, cinema_channel, order_channel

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

# Payment states are set by the payment provider only, never by staff.
_PAYMENT_ONLY = frozenset({S.PAID, S.PAYMENT_FAILED})

# Which (from, to) steps each role may take. Managers may take any staff step.
_ROLE_STEPS: dict[StaffRole, frozenset[tuple[S, S]]] = {
    StaffRole.KITCHEN: frozenset(
        {
            (S.PAID, S.PREPARING),
            (S.PREPARING, S.READY),
            (S.PAID, S.CANCELLED),
            (S.PREPARING, S.CANCELLED),
        }
    ),
    StaffRole.RUNNER: frozenset(
        {
            (S.READY, S.DELIVERING),
            (S.READY, S.DELIVERED),
            (S.DELIVERING, S.DELIVERED),
        }
    ),
}


def staff_may(role: StaffRole, current: S, target: S) -> bool:
    if target in _PAYMENT_ONLY or target not in ALLOWED_TRANSITIONS[current]:
        return False
    if role is StaffRole.MANAGER:
        return True
    return (current, target) in _ROLE_STEPS[role]


def allowed_next_for(role: StaffRole, current: S) -> list[S]:
    return [t for t in S if staff_may(role, current, t)]


async def change_status(
    db: AsyncSession,
    order: Order,
    new_status: S,
    now: datetime,
    *,
    staff_id: uuid.UUID | None = None,
    cancel_reason: str | None = None,
) -> Order:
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
    if new_status is S.CANCELLED and cancel_reason:
        order.cancel_reason = cancel_reason.strip()[:200] or None
    db.add(OrderStatusEvent(order_id=order.id, status=new_status, staff_id=staff_id, created_at=now))
    await db.commit()

    # Publish only after commit, so listeners never see a status that was rolled back.
    await publish_order_changed(order)
    return order


async def publish_order_changed(order: Order) -> None:
    event = {"type": "order", "order_id": str(order.id), "status": order.status.value}
    await broker.publish(order_channel(order.id), event)
    await broker.publish(cinema_channel(order.cinema_id), event)
