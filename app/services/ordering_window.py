"""Decides whether a seat can order right now."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Auditorium, Cinema, Seat, Showtime
from app.models.enums import DeliveryMode, OrderingClosedReason

# How far ahead to look for the next screening when nothing is running.
LOOKAHEAD = timedelta(hours=12)


@dataclass(frozen=True)
class OrderingState:
    open: bool
    reason: OrderingClosedReason | None
    opens_at: datetime | None
    closes_at: datetime | None
    delivery_mode: DeliveryMode

    @property
    def session_allowed(self) -> bool:
        """A session is issued once the window has started and before the film ends,
        even while ordering is paused, so the page can resume without a rescan."""
        return self.reason not in (OrderingClosedReason.NO_SHOWTIME, OrderingClosedReason.NOT_OPEN_YET)


def evaluate(
    cinema: Cinema, auditorium: Auditorium, seat: Seat, showtime: Showtime | None, now: datetime
) -> OrderingState:
    mode = seat.delivery_mode or auditorium.delivery_mode

    if showtime is None:
        return OrderingState(False, OrderingClosedReason.NO_SHOWTIME, None, None, mode)

    opens_at = showtime.starts_at - timedelta(minutes=cinema.order_open_minutes_before_start)
    closes_at = showtime.ends_at - timedelta(minutes=cinema.order_close_minutes_before_end)

    def closed(reason: OrderingClosedReason) -> OrderingState:
        return OrderingState(False, reason, opens_at, closes_at, mode)

    if now < opens_at:
        return closed(OrderingClosedReason.NOT_OPEN_YET)
    if now >= closes_at:
        return closed(OrderingClosedReason.CLOSED_FOR_SHOWTIME)
    if not cinema.ordering_enabled:
        return closed(OrderingClosedReason.ORDERING_DISABLED)
    if auditorium.ordering_paused:
        return closed(OrderingClosedReason.ORDERING_PAUSED)
    return OrderingState(True, None, opens_at, closes_at, mode)


async def find_showtime(db: AsyncSession, auditorium_id, now: datetime) -> Showtime | None:
    """The screening that is running, or else the next one within LOOKAHEAD.
    The earliest not-yet-ended showtime wins, so the current film beats the next one."""
    stmt = (
        select(Showtime)
        .where(
            Showtime.auditorium_id == auditorium_id,
            Showtime.ends_at > now,
            Showtime.starts_at < now + LOOKAHEAD,
        )
        .order_by(Showtime.starts_at)
        .limit(1)
    )
    return (await db.execute(stmt)).scalar_one_or_none()
