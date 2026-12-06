"""Screens (auditoriums), seats and their QR codes."""

import uuid
from datetime import datetime

import segno
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import AppError
from app.core.security import new_token
from app.models import Auditorium, Cinema, QrCode, Seat
from app.schemas.manager import AuditoriumIn, AuditoriumOut, AuditoriumPatch, QrCodeOut, SeatPatch, SeatsCreate


def qr_url(token: str) -> str:
    return f"{settings.customer_app_url}/s/{token}"


def qr_svg(url: str) -> str:
    """Scalable SVG: `omitsize` emits a viewBox instead of a fixed width/height, so the code
    shrinks to the sticker size instead of being cropped. Border 4 = the quiet zone the QR
    spec requires; error level M survives a scratched or slightly dirty sticker."""
    return segno.make(url, error="m").svg_inline(border=4, omitsize=True, dark="#000", light="#fff")


def new_qr_token() -> str:
    # 12 random bytes -> 16 URL-safe characters: unguessable, still a short QR code.
    return new_token(12)


async def _auditorium(db: AsyncSession, cinema_id: uuid.UUID, auditorium_id: uuid.UUID) -> Auditorium:
    aud = await db.get(Auditorium, auditorium_id)
    if aud is None or aud.cinema_id != cinema_id:
        raise AppError(404, "auditorium_not_found", "Screen not found.")
    return aud


async def _seat(db: AsyncSession, cinema_id: uuid.UUID, seat_id: uuid.UUID) -> Seat:
    stmt = select(Seat).join(Auditorium).where(Seat.id == seat_id, Auditorium.cinema_id == cinema_id)
    seat = (await db.execute(stmt)).scalar_one_or_none()
    if seat is None:
        raise AppError(404, "seat_not_found", "Seat not found.")
    return seat


# ---------- screens ----------


async def list_auditoriums(db: AsyncSession, cinema_id: uuid.UUID) -> list[AuditoriumOut]:
    counts = (
        select(
            Seat.auditorium_id,
            func.count().label("total"),
            func.count().filter(Seat.is_active).label("active"),
        )
        .group_by(Seat.auditorium_id)
        .subquery()
    )
    stmt = (
        select(Auditorium, counts.c.total, counts.c.active)
        .outerjoin(counts, counts.c.auditorium_id == Auditorium.id)
        .where(Auditorium.cinema_id == cinema_id)
        .order_by(Auditorium.name)
    )
    return [
        AuditoriumOut(
            id=a.id,
            name=a.name,
            delivery_mode=a.delivery_mode,
            ordering_paused=a.ordering_paused,
            seat_count=total or 0,
            active_seat_count=active or 0,
        )
        for a, total, active in (await db.execute(stmt)).all()
    ]


async def _auditorium_out(db: AsyncSession, cinema_id: uuid.UUID, auditorium_id: uuid.UUID) -> AuditoriumOut:
    return next(a for a in await list_auditoriums(db, cinema_id) if a.id == auditorium_id)


async def create_auditorium(db: AsyncSession, cinema_id: uuid.UUID, body: AuditoriumIn) -> AuditoriumOut:
    aud = Auditorium(cinema_id=cinema_id, name=body.name.strip(), delivery_mode=body.delivery_mode)
    db.add(aud)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise AppError(409, "auditorium_name_taken", f"There's already a screen called {body.name!r}.") from None
    return await _auditorium_out(db, cinema_id, aud.id)


async def update_auditorium(
    db: AsyncSession, cinema_id: uuid.UUID, auditorium_id: uuid.UUID, body: AuditoriumPatch
) -> AuditoriumOut:
    aud = await _auditorium(db, cinema_id, auditorium_id)
    if body.name is not None:
        aud.name = body.name.strip()
    if body.delivery_mode is not None:
        aud.delivery_mode = body.delivery_mode
    if body.ordering_paused is not None:
        aud.ordering_paused = body.ordering_paused
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise AppError(409, "auditorium_name_taken", "Another screen already has that name.") from None
    return await _auditorium_out(db, cinema_id, auditorium_id)


# ---------- seats ----------


def _seat_order(seat: Seat) -> tuple[int, str, int]:
    # "A" < "B" < … < "Z" < "AA"; numbers numerically.
    return (len(seat.row_label), seat.row_label, seat.number)


async def list_seats(db: AsyncSession, cinema_id: uuid.UUID, auditorium_id: uuid.UUID) -> list[Seat]:
    await _auditorium(db, cinema_id, auditorium_id)
    seats = (await db.execute(select(Seat).where(Seat.auditorium_id == auditorium_id))).scalars().all()
    return sorted(seats, key=_seat_order)


async def create_seats(
    db: AsyncSession, cinema_id: uuid.UUID, auditorium_id: uuid.UUID, body: SeatsCreate
) -> tuple[int, int, list[Seat]]:
    """Adds rows × seats. Seats that already exist are left alone, so this can be re-run
    to extend a row or add rows."""
    await _auditorium(db, cinema_id, auditorium_id)
    existing = {
        (s.row_label, s.number)
        for s in (await db.execute(select(Seat).where(Seat.auditorium_id == auditorium_id))).scalars()
    }
    created = skipped = 0
    for row in body.rows:
        for number in range(body.first_number, body.first_number + body.seats_per_row):
            if (row, number) in existing:
                skipped += 1
                continue
            seat = Seat(auditorium_id=auditorium_id, row_label=row, number=number)
            db.add(seat)
            db.add(QrCode(seat=seat, token=new_qr_token()))
            created += 1
    await db.commit()
    return created, skipped, await list_seats(db, cinema_id, auditorium_id)


async def update_seat(db: AsyncSession, cinema_id: uuid.UUID, seat_id: uuid.UUID, body: SeatPatch) -> Seat:
    seat = await _seat(db, cinema_id, seat_id)
    if body.is_active is not None:
        seat.is_active = body.is_active
    if "delivery_mode" in body.model_fields_set:
        seat.delivery_mode = body.delivery_mode  # None clears the override
    await db.commit()
    return seat


# ---------- QR codes ----------


def _qr_out(seat: Seat, qr: QrCode) -> QrCodeOut:
    url = qr_url(qr.token)
    return QrCodeOut(
        seat_id=seat.id, seat_label=seat.label, row_label=seat.row_label, number=seat.number, url=url, svg=qr_svg(url)
    )


async def qr_sheet(
    db: AsyncSession, cinema_id: uuid.UUID, auditorium_id: uuid.UUID
) -> tuple[Cinema, Auditorium, list[QrCodeOut]]:
    aud = await _auditorium(db, cinema_id, auditorium_id)
    cinema = await db.get(Cinema, cinema_id)
    stmt = (
        select(Seat, QrCode)
        .join(QrCode, QrCode.seat_id == Seat.id)
        .where(Seat.auditorium_id == auditorium_id, Seat.is_active.is_(True), QrCode.is_active.is_(True))
    )
    rows = sorted((await db.execute(stmt)).all(), key=lambda r: _seat_order(r[0]))
    return cinema, aud, [_qr_out(seat, qr) for seat, qr in rows]


async def rotate_qr(db: AsyncSession, cinema_id: uuid.UUID, seat_id: uuid.UUID, now: datetime) -> QrCodeOut:
    """Replace a seat's QR code (sticker stolen, damaged, or being misused). The old one stops working."""
    seat = await _seat(db, cinema_id, seat_id)
    old = (await db.execute(select(QrCode).where(QrCode.seat_id == seat.id, QrCode.is_active.is_(True)))).scalars()
    for qr in old:
        qr.is_active = False
        qr.revoked_at = now
    qr = QrCode(seat_id=seat.id, token=new_qr_token())
    db.add(qr)
    await db.commit()
    return _qr_out(seat, qr)
