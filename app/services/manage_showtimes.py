import uuid
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.core.errors import AppError
from app.models import Auditorium, Cinema, Order, Showtime
from app.schemas.manager import ShowtimeIn, ShowtimeOut, ShowtimePatch, _validate_window


async def _showtime(db: AsyncSession, cinema_id: uuid.UUID, showtime_id: uuid.UUID) -> Showtime:
    stmt = (
        select(Showtime)
        .options(joinedload(Showtime.auditorium))
        .join(Auditorium)
        .where(Showtime.id == showtime_id, Auditorium.cinema_id == cinema_id)
    )
    st = (await db.execute(stmt)).scalar_one_or_none()
    if st is None:
        raise AppError(404, "showtime_not_found", "Screening not found.")
    return st


async def _check_overlap(
    db: AsyncSession, auditorium_id: uuid.UUID, starts_at: datetime, ends_at: datetime, exclude: uuid.UUID | None
) -> None:
    stmt = select(Showtime).where(
        Showtime.auditorium_id == auditorium_id,
        Showtime.starts_at < ends_at,
        Showtime.ends_at > starts_at,
    )
    if exclude is not None:
        stmt = stmt.where(Showtime.id != exclude)
    clash = (await db.execute(stmt.limit(1))).scalar_one_or_none()
    if clash is not None:
        raise AppError(
            409,
            "showtime_overlap",
            f"Overlaps with “{clash.movie_title}” in the same screen.",
            {
                "showtime_id": str(clash.id),
                "starts_at": clash.starts_at.isoformat(),
                "ends_at": clash.ends_at.isoformat(),
            },
        )


async def list_showtimes(db: AsyncSession, cinema: Cinema, day: date, days: int) -> list[ShowtimeOut]:
    """Screenings starting on `day` (cinema's local date) and the following days-1 days."""
    tz = ZoneInfo(cinema.timezone)
    start = datetime.combine(day, time.min, tzinfo=tz)
    end = datetime.combine(day + timedelta(days=days), time.min, tzinfo=tz)
    order_count = select(func.count()).select_from(Order).where(Order.showtime_id == Showtime.id).scalar_subquery()
    stmt = (
        select(Showtime, order_count)
        .options(joinedload(Showtime.auditorium))
        .join(Auditorium)
        .where(Auditorium.cinema_id == cinema.id, Showtime.starts_at >= start, Showtime.starts_at < end)
        .order_by(Showtime.starts_at, Auditorium.name)
    )
    return [_out(st, n) for st, n in (await db.execute(stmt)).all()]


def _out(st: Showtime, order_count: int) -> ShowtimeOut:
    return ShowtimeOut(
        id=st.id,
        auditorium_id=st.auditorium_id,
        auditorium_name=st.auditorium.name,
        movie_title=st.movie_title,
        starts_at=st.starts_at,
        ends_at=st.ends_at,
        order_count=order_count,
    )


async def create_showtimes(db: AsyncSession, cinema: Cinema, body: ShowtimeIn) -> list[ShowtimeOut]:
    aud = await db.get(Auditorium, body.auditorium_id)
    if aud is None or aud.cinema_id != cinema.id:
        raise AppError(404, "auditorium_not_found", "Screen not found.")

    # Repeat at the same local clock time, so a daily 20:00 show stays at 20:00 across a DST change.
    tz = ZoneInfo(cinema.timezone)
    local_start = body.starts_at.astimezone(tz)
    duration = body.ends_at - body.starts_at
    created: list[Showtime] = []
    for offset in range(body.repeat_days + 1):
        naive = local_start.replace(tzinfo=None) + timedelta(days=offset)
        starts_at = naive.replace(tzinfo=tz)
        ends_at = starts_at + duration
        await _check_overlap(db, aud.id, starts_at, ends_at, exclude=None)
        st = Showtime(auditorium_id=aud.id, movie_title=body.movie_title.strip(), starts_at=starts_at, ends_at=ends_at)
        db.add(st)
        await db.flush()  # so the next day's overlap check sees this one
        created.append(st)
    await db.commit()  # all or nothing: an overlap on any day creates none
    for st in created:
        st.auditorium = aud
    return [_out(st, 0) for st in created]


async def update_showtime(db: AsyncSession, cinema: Cinema, showtime_id: uuid.UUID, body: ShowtimePatch) -> ShowtimeOut:
    st = await _showtime(db, cinema.id, showtime_id)
    starts_at = body.starts_at or st.starts_at
    ends_at = body.ends_at or st.ends_at
    try:
        _validate_window(starts_at, ends_at)
    except ValueError as e:
        raise AppError(422, "invalid_times", str(e)) from None
    await _check_overlap(db, st.auditorium_id, starts_at, ends_at, exclude=st.id)
    st.starts_at, st.ends_at = starts_at, ends_at
    if body.movie_title is not None:
        st.movie_title = body.movie_title.strip()
    await db.commit()
    n = await db.scalar(select(func.count()).select_from(Order).where(Order.showtime_id == st.id))
    return _out(st, n or 0)


async def delete_showtime(db: AsyncSession, cinema: Cinema, showtime_id: uuid.UUID) -> None:
    st = await _showtime(db, cinema.id, showtime_id)
    n = await db.scalar(select(func.count()).select_from(Order).where(Order.showtime_id == st.id))
    if n:
        raise AppError(409, "showtime_has_orders", f"This screening already has {n} orders and can't be deleted.")
    await db.delete(st)
    await db.commit()
