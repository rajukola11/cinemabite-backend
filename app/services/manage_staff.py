import uuid
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.passwords import hash_password
from app.models import StaffSession, StaffUser
from app.schemas.manager import StaffCreate, StaffPatch
from app.services.staff_auth import normalize_email


async def _member(db: AsyncSession, cinema_id: uuid.UUID, staff_id: uuid.UUID) -> StaffUser:
    user = await db.get(StaffUser, staff_id)
    if user is None or user.cinema_id != cinema_id:
        raise AppError(404, "staff_not_found", "Staff member not found.")
    return user


async def _revoke_sessions(db: AsyncSession, staff_id: uuid.UUID, now: datetime) -> None:
    await db.execute(
        update(StaffSession)
        .where(StaffSession.staff_id == staff_id, StaffSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )


async def list_staff(db: AsyncSession, cinema_id: uuid.UUID) -> list[StaffUser]:
    stmt = (
        select(StaffUser).where(StaffUser.cinema_id == cinema_id).order_by(StaffUser.is_active.desc(), StaffUser.name)
    )
    return list((await db.execute(stmt)).scalars().all())


async def create_staff(db: AsyncSession, cinema_id: uuid.UUID, body: StaffCreate) -> StaffUser:
    email = normalize_email(body.email)
    if await db.scalar(select(StaffUser.id).where(StaffUser.email == email)):
        raise AppError(409, "email_taken", "An account with this email already exists.")
    user = StaffUser(
        cinema_id=cinema_id,
        email=email,
        name=body.name.strip(),
        role=body.role,
        password_hash=hash_password(body.password),
    )
    db.add(user)
    await db.commit()
    return user


async def update_staff(
    db: AsyncSession, me: StaffUser, staff_id: uuid.UUID, body: StaffPatch, now: datetime
) -> StaffUser:
    user = await _member(db, me.cinema_id, staff_id)
    if user.id == me.id and ((body.role is not None and body.role != user.role) or body.is_active is False):
        # Otherwise a manager could lock the cinema out of its own settings.
        raise AppError(409, "cannot_change_self", "You can't change your own role or deactivate yourself.")
    if body.name is not None:
        user.name = body.name.strip()
    if body.role is not None:
        user.role = body.role
    if body.is_active is not None:
        user.is_active = body.is_active
        if not body.is_active:
            await _revoke_sessions(db, user.id, now)  # signs them out everywhere, now
    await db.commit()
    return user


async def set_password(db: AsyncSession, me: StaffUser, staff_id: uuid.UUID, password: str, now: datetime) -> None:
    user = await _member(db, me.cinema_id, staff_id)
    user.password_hash = hash_password(password)
    if user.id != me.id:
        await _revoke_sessions(db, user.id, now)
    await db.commit()
