import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, Timestamps, UUIDPk, str_enum
from app.models.cinema import Cinema
from app.models.enums import StaffRole


class StaffUser(UUIDPk, Timestamps, Base):
    """A cinema employee. Each account belongs to exactly one cinema."""

    __tablename__ = "staff_users"

    cinema_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cinemas.id", ondelete="CASCADE"), index=True)
    # Stored lower-cased; unique across the platform so login needs no cinema picker.
    email: Mapped[str] = mapped_column(String(254), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    role: Mapped[StaffRole] = mapped_column(str_enum(StaffRole))
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(default=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    cinema: Mapped[Cinema] = relationship()


class StaffSession(UUIDPk, Timestamps, Base):
    """Opaque bearer token, stored hashed. Revocable (logout, deactivating a user),
    unlike a stateless JWT."""

    __tablename__ = "staff_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    staff_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("staff_users.id", ondelete="CASCADE"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    staff: Mapped[StaffUser] = relationship()
