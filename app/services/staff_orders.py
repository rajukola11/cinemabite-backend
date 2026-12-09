import uuid
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from app.core.errors import AppError
from app.models import Order, OrderIssue, Seat, StaffUser
from app.models.enums import IssueStatus, OrderStatus
from app.schemas.staff import StaffIssueOut, StaffOrderItemOut, StaffOrderOut
from app.services import order_status, payments
from app.services.events import broker, cinema_channel

# What the board shows: everything paid and not finished.
ACTIVE_STATUSES = (OrderStatus.PAID, OrderStatus.PREPARING, OrderStatus.READY, OrderStatus.DELIVERING)
FINISHED_STATUSES = (OrderStatus.DELIVERED, OrderStatus.CANCELLED)
# Finished orders stay visible this long, so a mis-tap can be checked.
RECENT_WINDOW = timedelta(hours=3)


def _order_options():
    return (
        selectinload(Order.items),
        selectinload(Order.events),
        selectinload(Order.issues),
        joinedload(Order.seat).joinedload(Seat.auditorium),
        joinedload(Order.showtime),
    )


def staff_order_out(order: Order, staff: StaffUser) -> StaffOrderOut:
    status_changed_at = next(
        (e.created_at for e in reversed(order.events) if e.status == order.status), order.updated_at
    )
    return StaffOrderOut(
        id=order.id,
        code=order.public_code,
        status=order.status,
        delivery_mode=order.delivery_mode,
        auditorium_name=order.seat.auditorium.name,
        seat_label=order.seat.label,
        row_label=order.seat.row_label,
        seat_number=order.seat.number,
        movie_title=order.showtime.movie_title,
        showtime_ends_at=order.showtime.ends_at,
        items=[StaffOrderItemOut.model_validate(i) for i in order.items],
        item_count=sum(i.quantity for i in order.items),
        notes=order.notes,
        currency=order.currency,
        total_cents=order.total_cents,
        tip_cents=order.tip_cents,
        created_at=order.created_at,
        paid_at=order.paid_at,
        status_changed_at=status_changed_at,
        cancel_reason=order.cancel_reason,
        refund_status=order.refund_status,
        open_issues=[StaffIssueOut.model_validate(i) for i in order.issues if i.status == IssueStatus.OPEN],
        allowed_next=order_status.allowed_next_for(staff.role, order.status),
    )


async def list_orders(db: AsyncSession, staff: StaffUser, now: datetime, include_recent: bool) -> list[Order]:
    """Active orders, oldest paid first, plus (optionally) recently finished ones.
    Orders awaiting payment are hidden: nothing to prepare until it's paid.
    A finished order with an open issue is always included, however old: someone
    still has to deal with it."""
    has_open_issue = (
        select(OrderIssue.id).where(OrderIssue.order_id == Order.id, OrderIssue.status == IssueStatus.OPEN).exists()
    )
    cond = Order.status.in_(ACTIVE_STATUSES) | (Order.status.in_(FINISHED_STATUSES) & has_open_issue)
    if include_recent:
        cond = cond | (Order.status.in_(FINISHED_STATUSES) & (Order.updated_at >= now - RECENT_WINDOW))
    stmt = (
        select(Order)
        .options(*_order_options())
        .where(Order.cinema_id == staff.cinema_id, cond)
        .order_by(Order.paid_at.asc().nulls_last(), Order.created_at.asc())
    )
    return list((await db.execute(stmt)).scalars().all())


async def get_order(db: AsyncSession, staff: StaffUser, order_id: uuid.UUID) -> Order:
    stmt = (
        select(Order)
        .options(*_order_options())
        .where(Order.id == order_id, Order.cinema_id == staff.cinema_id)
        .execution_options(populate_existing=True)
    )
    order = (await db.execute(stmt)).scalar_one_or_none()
    # Another cinema's order looks the same as a missing one.
    if order is None or order.status is OrderStatus.PENDING_PAYMENT:
        raise AppError(404, "order_not_found", "Order not found.")
    return order


async def change_status(
    db: AsyncSession,
    staff: StaffUser,
    order_id: uuid.UUID,
    target: OrderStatus,
    expected: OrderStatus,
    cancel_reason: str | None,
    now: datetime,
) -> Order:
    order = await get_order(db, staff, order_id)
    if order.status is not expected:
        # Two people tapped at once, or the board was stale.
        raise AppError(
            409,
            "status_conflict",
            "This order was just updated by someone else.",
            {"current": order.status.value},
        )
    if not order_status.staff_may(staff.role, order.status, target):
        raise AppError(
            403,
            "action_not_allowed",
            f"Your role can't change an order from {order.status.value} to {target.value}.",
            {"role": staff.role.value, "from": order.status.value, "to": target.value},
        )
    if target is OrderStatus.CANCELLED and not (cancel_reason or "").strip():
        raise AppError(422, "cancel_reason_required", "Please give a reason for cancelling.")
    await order_status.change_status(db, order, target, now, staff_id=staff.id, cancel_reason=cancel_reason)
    if target is OrderStatus.CANCELLED:
        # Paid orders get their money back automatically. A failed refund is shown on the card.
        await payments.refund_if_paid(db, order, now)
    return await get_order(db, staff, order_id)


async def resolve_issue(db: AsyncSession, staff: StaffUser, issue_id: uuid.UUID, now: datetime) -> Order:
    stmt = select(OrderIssue).join(Order).where(OrderIssue.id == issue_id, Order.cinema_id == staff.cinema_id)
    issue = (await db.execute(stmt)).scalar_one_or_none()
    if issue is None:
        raise AppError(404, "issue_not_found", "Issue not found.")
    if issue.status is IssueStatus.OPEN:
        issue.status = IssueStatus.RESOLVED
        issue.resolved_at = now
        issue.resolved_by_id = staff.id
        await db.commit()
        await broker.publish(cinema_channel(staff.cinema_id), {"type": "order", "order_id": str(issue.order_id)})
    return await get_order(db, staff, issue.order_id)
