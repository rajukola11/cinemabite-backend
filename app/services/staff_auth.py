from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.core.config import settings
from app.core.errors import AppError
from app.core.passwords import hash_password, needs_rehash, verify_password
from app.core.security import hash_token, new_token
from app.models import StaffSession, StaffUser


def normalize_email(email: str) -> str:
    return email.strip().lower()


async def login(db: AsyncSession, email: str, password: str, now: datetime) -> tuple[StaffUser, StaffSession, str]:
    stmt = select(StaffUser).options(joinedload(StaffUser.cinema)).where(StaffUser.email == normalize_email(email))
    user = (await db.execute(stmt)).scalar_one_or_none()

    # Same error for unknown email, wrong password and inactive account.
    ok = verify_password(user.password_hash if user else None, password)
    if not ok or user is None or not user.is_active:
        raise AppError(401, "invalid_credentials", "Email or password is wrong.")

    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    user.last_login_at = now

    token = new_token()
    session = StaffSession(
        token_hash=hash_token(token),
        staff_id=user.id,
        expires_at=now + timedelta(hours=settings.staff_session_hours),
    )
    db.add(session)
    await db.commit()
    return user, session, token


async def load_staff(db: AsyncSession, token: str, now: datetime) -> tuple[StaffUser, StaffSession]:
    stmt = (
        select(StaffSession)
        .options(joinedload(StaffSession.staff).joinedload(StaffUser.cinema))
        .where(StaffSession.token_hash == hash_token(token))
    )
    session = (await db.execute(stmt)).scalar_one_or_none()
    if session is None or session.revoked_at is not None or session.expires_at <= now:
        raise AppError(401, "staff_session_invalid", "Please sign in again.")
    if not session.staff.is_active:
        raise AppError(401, "staff_session_invalid", "Please sign in again.")
    return session.staff, session


async def logout(db: AsyncSession, session: StaffSession, now: datetime) -> None:
    session.revoked_at = now
    await db.commit()
