import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, Timestamps, UUIDPk, str_enum
from app.models.cinema import Cinema, Seat, Showtime
from app.models.enums import DeliveryMode, IssueKind, IssueStatus, OrderStatus


class OrderingSession(UUIDPk, Timestamps, Base):
    """Created when a customer scans a seat QR code during a showtime's ordering window.
    Binds the phone to one seat for one screening, so a photographed QR code stops
    working once that screening is over."""

    __tablename__ = "ordering_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    seat_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("seats.id", ondelete="CASCADE"), index=True)
    showtime_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("showtimes.id", ondelete="CASCADE"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    seat: Mapped[Seat] = relationship()
    showtime: Mapped[Showtime] = relationship()


class Order(UUIDPk, Timestamps, Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("session_id", "idempotency_key"),
        UniqueConstraint("cinema_id", "public_code"),
        Index("ix_orders_cinema_status_created", "cinema_id", "status", "created_at"),
        CheckConstraint("total_cents = subtotal_cents + tip_cents", name="total_matches"),
    )

    # Short code staff and customers read aloud, e.g. "K7QM2".
    public_code: Mapped[str] = mapped_column(String(8))
    cinema_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cinemas.id", ondelete="RESTRICT"))
    seat_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("seats.id", ondelete="RESTRICT"), index=True)
    showtime_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("showtimes.id", ondelete="RESTRICT"), index=True)
    session_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ordering_sessions.id", ondelete="RESTRICT"))
    idempotency_key: Mapped[str] = mapped_column(String(64))

    status: Mapped[OrderStatus] = mapped_column(str_enum(OrderStatus), default=OrderStatus.PENDING_PAYMENT)
    delivery_mode: Mapped[DeliveryMode] = mapped_column(str_enum(DeliveryMode))
    currency: Mapped[str] = mapped_column(String(3))
    # All amounts gross, in cents. vat_cents is the VAT contained in subtotal_cents.
    subtotal_cents: Mapped[int]
    tip_cents: Mapped[int] = mapped_column(default=0)
    total_cents: Mapped[int]
    vat_cents: Mapped[int]
    notes: Mapped[str | None] = mapped_column(Text)

    cancel_reason: Mapped[str | None] = mapped_column(String(200))

    payment_provider: Mapped[str | None] = mapped_column(String(20))
    payment_reference: Mapped[str | None] = mapped_column(String(255), unique=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Set when a paid order is cancelled. "pending" / "succeeded" / "failed" (Stripe's refund states).
    refund_status: Mapped[str | None] = mapped_column(String(20))
    refund_reference: Mapped[str | None] = mapped_column(String(255), unique=True)
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    cinema: Mapped[Cinema] = relationship()
    seat: Mapped[Seat] = relationship()
    showtime: Mapped[Showtime] = relationship()
    items: Mapped[list["OrderItem"]] = relationship(back_populates="order", cascade="all, delete-orphan")
    events: Mapped[list["OrderStatusEvent"]] = relationship(
        back_populates="order", cascade="all, delete-orphan", order_by="OrderStatusEvent.created_at"
    )
    issues: Mapped[list["OrderIssue"]] = relationship(back_populates="order", cascade="all, delete-orphan")


class OrderItem(UUIDPk, Base):
    """Names and prices are copied at order time, so later menu edits don't rewrite history."""

    __tablename__ = "order_items"
    __table_args__ = (CheckConstraint("quantity > 0", name="quantity_positive"),)

    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    product_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("products.id", ondelete="SET NULL"))
    variant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("product_variants.id", ondelete="SET NULL"))
    product_name: Mapped[str] = mapped_column(String(120))
    variant_name: Mapped[str | None] = mapped_column(String(60))
    unit_price_cents: Mapped[int]
    vat_rate_bp: Mapped[int]
    quantity: Mapped[int]
    line_total_cents: Mapped[int]
    vat_cents: Mapped[int]

    order: Mapped[Order] = relationship(back_populates="items")


class OrderStatusEvent(UUIDPk, Base):
    __tablename__ = "order_status_events"

    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    status: Mapped[OrderStatus] = mapped_column(str_enum(OrderStatus))
    # Who made the change: a staff member, or None for the customer/payment provider.
    staff_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("staff_users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    order: Mapped[Order] = relationship(back_populates="events")


class OrderIssue(UUIDPk, Timestamps, Base):
    __tablename__ = "order_issues"

    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    kind: Mapped[IssueKind] = mapped_column(str_enum(IssueKind))
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[IssueStatus] = mapped_column(str_enum(IssueStatus), default=IssueStatus.OPEN)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("staff_users.id", ondelete="SET NULL"))

    order: Mapped[Order] = relationship(back_populates="issues")
