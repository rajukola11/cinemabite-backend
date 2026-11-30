from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.core.config import settings
from app.core.errors import AppError
from app.core.security import hash_token, new_token
from app.models import Auditorium, Cinema, OrderingSession, QrCode, Seat, Showtime
from app.services import ordering_window
from app.services.ordering_window import OrderingState


@dataclass
class SessionContext:
    cinema: Cinema
    auditorium: Auditorium
    seat: Seat
    showtime: Showtime | None
    ordering: OrderingState
    session: OrderingSession | None = None


def _seat_with_parents():
    return joinedload(QrCode.seat).joinedload(Seat.auditorium).joinedload(Auditorium.cinema)


async def start_session(db: AsyncSession, qr_token: str, now: datetime) -> tuple[SessionContext, str | None]:
    qr = (
        await db.execute(select(QrCode).options(_seat_with_parents()).where(QrCode.token == qr_token))
    ).scalar_one_or_none()
    if qr is None or not qr.is_active or not qr.seat.is_active:
        raise AppError(404, "qr_invalid", "This QR code is not valid. Please ask a member of staff.")

    seat = qr.seat
    auditorium = seat.auditorium
    cinema = auditorium.cinema
    showtime = await ordering_window.find_showtime(db, auditorium.id, now)
    state = ordering_window.evaluate(cinema, auditorium, seat, showtime, now)
    ctx = SessionContext(cinema, auditorium, seat, showtime, state)

    if not state.session_allowed:
        return ctx, None

    assert showtime is not None
    token = new_token()
    ctx.session = OrderingSession(
        token_hash=hash_token(token),
        seat_id=seat.id,
        showtime_id=showtime.id,
        expires_at=showtime.ends_at + timedelta(minutes=settings.session_grace_minutes),
    )
    db.add(ctx.session)
    await db.commit()
    return ctx, token


async def load_session(db: AsyncSession, token: str, now: datetime) -> SessionContext:
    stmt = (
        select(OrderingSession)
        .options(
            joinedload(OrderingSession.seat).joinedload(Seat.auditorium).joinedload(Auditorium.cinema),
            joinedload(OrderingSession.showtime),
        )
        .where(OrderingSession.token_hash == hash_token(token))
    )
    session = (await db.execute(stmt)).scalar_one_or_none()
    if session is None:
        raise AppError(401, "session_invalid", "Please scan the QR code on your seat again.")
    if session.expires_at <= now:
        raise AppError(401, "session_expired", "This ordering session has ended. Please scan the QR code again.")

    seat = session.seat
    auditorium = seat.auditorium
    cinema = auditorium.cinema
    state = ordering_window.evaluate(cinema, auditorium, seat, session.showtime, now)
    return SessionContext(cinema, auditorium, seat, session.showtime, state, session)
