import uuid
from collections import defaultdict
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from app.core.config import settings
from app.core.errors import AppError
from app.core.security import new_order_code, order_access_token
from app.models import Auditorium, Order, OrderIssue, OrderItem, OrderStatusEvent, Product, Seat
from app.models.enums import IssueStatus, OrderStatus
from app.schemas.orders import (
    MAX_QUANTITY_PER_LINE,
    CreateIssueRequest,
    CreateOrderRequest,
    OrderItemOut,
    OrderOut,
    StatusEventOut,
)
from app.services.events import broker, cinema_channel
from app.services.pricing import included_vat_cents
from app.services.sessions import SessionContext

MAX_OPEN_ISSUES_PER_ORDER = 3


async def load_order(db: AsyncSession, order_id: uuid.UUID) -> Order | None:
    stmt = (
        select(Order)
        .options(
            selectinload(Order.items),
            selectinload(Order.events),
            joinedload(Order.seat).joinedload(Seat.auditorium).joinedload(Auditorium.cinema),
            joinedload(Order.showtime),
        )
        .where(Order.id == order_id)
        .execution_options(populate_existing=True)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


def order_out(order: Order) -> OrderOut:
    auditorium = order.seat.auditorium
    return OrderOut(
        id=order.id,
        code=order.public_code,
        status=order.status,
        delivery_mode=order.delivery_mode,
        cinema_name=auditorium.cinema.name,
        auditorium_name=auditorium.name,
        seat_label=order.seat.label,
        movie_title=order.showtime.movie_title,
        items=[OrderItemOut.model_validate(i) for i in order.items],
        currency=order.currency,
        subtotal_cents=order.subtotal_cents,
        tip_cents=order.tip_cents,
        vat_cents=order.vat_cents,
        total_cents=order.total_cents,
        notes=order.notes,
        created_at=order.created_at,
        paid_at=order.paid_at,
        history=[StatusEventOut.model_validate(e) for e in order.events],
        payment_provider=order.payment_provider,
        refund_status=order.refund_status,
    )


def status_url(order: Order) -> str:
    return f"{settings.customer_app_url}/o/{order.id}?token={order_access_token(order.id)}"


async def _find_by_idempotency_key(db: AsyncSession, session_id: uuid.UUID, key: str) -> Order | None:
    stmt = select(Order).where(Order.session_id == session_id, Order.idempotency_key == key)
    order = (await db.execute(stmt)).scalar_one_or_none()
    return await load_order(db, order.id) if order else None


async def _build_items(db: AsyncSession, ctx: SessionContext, req: CreateOrderRequest) -> list[OrderItem]:
    # The same product + variant sent twice becomes one line.
    merged: dict[tuple[uuid.UUID, uuid.UUID | None], int] = defaultdict(int)
    for line in req.items:
        merged[(line.product_id, line.variant_id)] += line.quantity

    product_ids = {pid for pid, _ in merged}
    stmt = (
        select(Product)
        .options(selectinload(Product.variants), joinedload(Product.category))
        .where(Product.id.in_(product_ids), Product.cinema_id == ctx.cinema.id)
    )
    products = {p.id: p for p in (await db.execute(stmt)).scalars().all()}

    items: list[OrderItem] = []
    for (product_id, variant_id), quantity in merged.items():
        detail = {"product_id": str(product_id)}
        if quantity > MAX_QUANTITY_PER_LINE:
            raise AppError(422, "quantity_too_high", f"At most {MAX_QUANTITY_PER_LINE} of one item.", detail)

        product = products.get(product_id)
        if product is None:
            raise AppError(422, "product_not_found", "A product in your cart no longer exists.", detail)
        if not product.is_available or not product.category.is_active:
            raise AppError(409, "product_unavailable", f"{product.name} is sold out.", detail)

        variant = None
        if product.variants:
            if variant_id is None:
                raise AppError(422, "variant_required", f"Please choose an option for {product.name}.", detail)
            variant = next((v for v in product.variants if v.id == variant_id), None)
            if variant is None:
                raise AppError(422, "variant_invalid", f"Invalid option for {product.name}.", detail)
            if not variant.is_available:
                raise AppError(409, "product_unavailable", f"{product.name} ({variant.name}) is sold out.", detail)
        elif variant_id is not None:
            raise AppError(422, "variant_invalid", f"{product.name} has no options.", detail)

        unit_price = variant.price_cents if variant else product.price_cents
        line_total = unit_price * quantity
        items.append(
            OrderItem(
                product_id=product.id,
                variant_id=variant.id if variant else None,
                product_name=product.name,
                variant_name=variant.name if variant else None,
                unit_price_cents=unit_price,
                vat_rate_bp=product.vat_rate_bp,
                quantity=quantity,
                line_total_cents=line_total,
                vat_cents=included_vat_cents(line_total, product.vat_rate_bp),
            )
        )
    return items


async def create_order(
    db: AsyncSession, ctx: SessionContext, req: CreateOrderRequest, idempotency_key: str, now: datetime
) -> tuple[Order, bool]:
    """Returns (order, created). A retry with the same Idempotency-Key returns the
    original order instead of charging twice."""
    assert ctx.session is not None and ctx.showtime is not None

    existing = await _find_by_idempotency_key(db, ctx.session.id, idempotency_key)
    if existing:
        return existing, False

    if not ctx.ordering.open:
        assert ctx.ordering.reason is not None
        raise AppError(
            409, "ordering_closed", "Ordering is not available right now.", {"reason": ctx.ordering.reason.value}
        )

    items = await _build_items(db, ctx, req)
    subtotal = sum(i.line_total_cents for i in items)

    for _ in range(5):
        order = Order(
            public_code=new_order_code(),
            cinema_id=ctx.cinema.id,
            seat_id=ctx.seat.id,
            showtime_id=ctx.showtime.id,
            session_id=ctx.session.id,
            idempotency_key=idempotency_key,
            status=OrderStatus.PENDING_PAYMENT,
            delivery_mode=ctx.ordering.delivery_mode,
            currency=ctx.cinema.currency,
            subtotal_cents=subtotal,
            tip_cents=req.tip_cents,
            total_cents=subtotal + req.tip_cents,
            vat_cents=sum(i.vat_cents for i in items),
            notes=(req.notes or "").strip() or None,
            items=items,
            events=[OrderStatusEvent(status=OrderStatus.PENDING_PAYMENT, created_at=now)],
        )
        try:
            async with db.begin_nested():
                db.add(order)
            break
        except IntegrityError:
            # Either a concurrent double-submit with the same key, or a code collision.
            existing = await _find_by_idempotency_key(db, ctx.session.id, idempotency_key)
            if existing:
                return existing, False
            items = [_copy_item(i) for i in items]
    else:
        raise AppError(503, "order_code_unavailable", "Please try again.")

    await db.commit()
    loaded = await load_order(db, order.id)
    assert loaded is not None
    return loaded, True


def _copy_item(item: OrderItem) -> OrderItem:
    cols = (
        "product_id", "variant_id", "product_name", "variant_name",
        "unit_price_cents", "vat_rate_bp", "quantity", "line_total_cents", "vat_cents",
    )  # fmt: skip
    return OrderItem(**{c: getattr(item, c) for c in cols})


async def create_issue(db: AsyncSession, order: Order, req: CreateIssueRequest) -> OrderIssue:
    open_count = await db.scalar(
        select(func.count())
        .select_from(OrderIssue)
        .where(OrderIssue.order_id == order.id, OrderIssue.status == IssueStatus.OPEN)
    )
    if (open_count or 0) >= MAX_OPEN_ISSUES_PER_ORDER:
        raise AppError(429, "too_many_issues", "We already have your report. A member of staff will come to you.")

    issue = OrderIssue(order_id=order.id, kind=req.kind, description=req.description.strip())
    db.add(issue)
    await db.commit()
    await db.refresh(issue)
    # The staff board shows open issues on the order card.
    await broker.publish(cinema_channel(order.cinema_id), {"type": "order", "order_id": str(order.id)})
    return issue
