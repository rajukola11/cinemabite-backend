import uuid
from datetime import datetime

from pydantic import Field

from app.models.enums import DeliveryMode, OrderingClosedReason
from app.schemas.common import InputModel, OutputModel


class CreateSessionRequest(InputModel):
    qr_token: str = Field(min_length=8, max_length=64, examples=["demo-s2-B12"])


class CinemaOut(OutputModel):
    id: uuid.UUID
    name: str
    currency: str
    timezone: str


class AuditoriumOut(OutputModel):
    id: uuid.UUID
    name: str


class SeatOut(OutputModel):
    id: uuid.UUID
    label: str
    row_label: str
    number: int


class ShowtimeOut(OutputModel):
    id: uuid.UUID
    movie_title: str
    starts_at: datetime
    ends_at: datetime


class OrderingStatusOut(OutputModel):
    open: bool
    # Set when open is false. The frontend shows a matching message per reason.
    reason: OrderingClosedReason | None
    opens_at: datetime | None
    closes_at: datetime | None
    delivery_mode: DeliveryMode


class SessionOut(OutputModel):
    cinema: CinemaOut
    auditorium: AuditoriumOut
    seat: SeatOut
    showtime: ShowtimeOut | None
    ordering: OrderingStatusOut
    expires_at: datetime | None


class CreateSessionResponse(SessionOut):
    # Null when there is no screening to order for (e.g. no showtime, not open yet).
    # Send it as `Authorization: Bearer <token>` when placing an order.
    session_token: str | None
