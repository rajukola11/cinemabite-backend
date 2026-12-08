import uuid
from datetime import datetime

from pydantic import Field

from app.models.enums import DeliveryMode, IssueKind, IssueStatus, OrderStatus, StaffRole
from app.schemas.common import InputModel, OutputModel


class LoginRequest(InputModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=200)


class StaffCinemaOut(OutputModel):
    id: uuid.UUID
    name: str
    timezone: str
    currency: str


class StaffOut(OutputModel):
    id: uuid.UUID
    name: str
    email: str
    role: StaffRole
    cinema: StaffCinemaOut


class LoginResponse(OutputModel):
    # Send as `Authorization: Bearer <token>`.
    token: str
    expires_at: datetime
    staff: StaffOut


class StaffOrderItemOut(OutputModel):
    product_name: str
    variant_name: str | None
    quantity: int


class StaffIssueOut(OutputModel):
    id: uuid.UUID
    kind: IssueKind
    description: str
    status: IssueStatus
    created_at: datetime


class StaffOrderOut(OutputModel):
    id: uuid.UUID
    code: str
    status: OrderStatus
    delivery_mode: DeliveryMode
    auditorium_name: str
    seat_label: str
    row_label: str
    seat_number: int
    movie_title: str
    showtime_ends_at: datetime
    items: list[StaffOrderItemOut]
    item_count: int
    notes: str | None
    currency: str
    total_cents: int
    tip_cents: int
    created_at: datetime
    paid_at: datetime | None
    # When the order entered its current status (for "waiting 6 min" timers).
    status_changed_at: datetime
    cancel_reason: str | None
    # For cancelled paid orders: "pending", "succeeded" or "failed" (refund it by hand in Stripe).
    refund_status: str | None
    open_issues: list[StaffIssueOut]
    # Status changes this staff member may make next. The board shows buttons for these.
    allowed_next: list[OrderStatus]


class StaffOrderList(OutputModel):
    orders: list[StaffOrderOut]
    server_time: datetime


class StaffStatusRequest(InputModel):
    status: OrderStatus
    # The status the staff member saw. If someone else changed the order meanwhile,
    # the request fails with 409 status_conflict instead of skipping a step.
    expected_status: OrderStatus
    cancel_reason: str | None = Field(default=None, max_length=200)
