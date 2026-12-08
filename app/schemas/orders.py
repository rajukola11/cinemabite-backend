import uuid
from datetime import datetime

from pydantic import Field

from app.models.enums import DeliveryMode, IssueKind, IssueStatus, OrderStatus
from app.schemas.common import InputModel, OutputModel

MAX_QUANTITY_PER_LINE = 20
MAX_LINES = 30
MAX_TIP_CENTS = 5000


class OrderItemIn(InputModel):
    product_id: uuid.UUID
    variant_id: uuid.UUID | None = None
    quantity: int = Field(ge=1, le=MAX_QUANTITY_PER_LINE)


class CreateOrderRequest(InputModel):
    items: list[OrderItemIn] = Field(min_length=1, max_length=MAX_LINES)
    tip_cents: int = Field(default=0, ge=0, le=MAX_TIP_CENTS)
    notes: str | None = Field(default=None, max_length=300)


class OrderItemOut(OutputModel):
    product_id: uuid.UUID | None
    variant_id: uuid.UUID | None
    product_name: str
    variant_name: str | None
    quantity: int
    unit_price_cents: int
    line_total_cents: int


class StatusEventOut(OutputModel):
    status: OrderStatus
    created_at: datetime


class OrderOut(OutputModel):
    id: uuid.UUID
    code: str
    status: OrderStatus
    delivery_mode: DeliveryMode
    cinema_name: str
    auditorium_name: str
    seat_label: str
    movie_title: str
    items: list[OrderItemOut]
    currency: str
    subtotal_cents: int
    tip_cents: int
    vat_cents: int
    total_cents: int
    notes: str | None
    created_at: datetime
    paid_at: datetime | None
    history: list[StatusEventOut]
    # "dev" or "stripe". With "stripe", an unpaid order is paid on /o/{id}/pay.
    payment_provider: str | None
    # Set when a paid order was cancelled: "pending", "succeeded" or "failed".
    refund_status: str | None


class PaymentOut(OutputModel):
    provider: str
    # Stripe: the PaymentIntent client secret for the Payment Element. Null for the dev provider.
    client_secret: str | None
    # Stripe: the publishable key to load Stripe.js with. Null for the dev provider.
    publishable_key: str | None = None
    amount_cents: int
    currency: str


class CreateOrderResponse(OutputModel):
    order: OrderOut
    # Keep this: it's the only way to read the order again. Send as X-Order-Token or ?token=.
    access_token: str
    # Link for the order status page; survives the tab being closed.
    status_url: str
    payment: PaymentOut


class CreateIssueRequest(InputModel):
    kind: IssueKind
    description: str = Field(default="", max_length=1000)


class IssueOut(OutputModel):
    id: uuid.UUID
    kind: IssueKind
    status: IssueStatus
    description: str
    created_at: datetime


class DevStatusRequest(InputModel):
    status: OrderStatus
