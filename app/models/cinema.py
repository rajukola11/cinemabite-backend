import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, Timestamps, UUIDPk, str_enum
from app.models.enums import DeliveryMode


class Cinema(UUIDPk, Timestamps, Base):
    __tablename__ = "cinemas"

    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(80), unique=True)
    timezone: Mapped[str] = mapped_column(String(64), default="Europe/Berlin")
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    # Master switch, e.g. kitchen closed.
    ordering_enabled: Mapped[bool] = mapped_column(default=True)
    # Ordering window relative to each showtime.
    order_open_minutes_before_start: Mapped[int] = mapped_column(default=30)
    order_close_minutes_before_end: Mapped[int] = mapped_column(default=20)

    auditoriums: Mapped[list["Auditorium"]] = relationship(back_populates="cinema")


class Auditorium(UUIDPk, Timestamps, Base):
    __tablename__ = "auditoriums"
    __table_args__ = (UniqueConstraint("cinema_id", "name"),)

    cinema_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cinemas.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(60))
    delivery_mode: Mapped[DeliveryMode] = mapped_column(str_enum(DeliveryMode), default=DeliveryMode.SEAT)
    # Temporary pause for this room (e.g. a quiet scene policy, staff shortage).
    ordering_paused: Mapped[bool] = mapped_column(default=False)

    cinema: Mapped[Cinema] = relationship(back_populates="auditoriums")
    seats: Mapped[list["Seat"]] = relationship(back_populates="auditorium")


class Seat(UUIDPk, Timestamps, Base):
    __tablename__ = "seats"
    __table_args__ = (UniqueConstraint("auditorium_id", "row_label", "number"),)

    auditorium_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("auditoriums.id", ondelete="CASCADE"), index=True)
    row_label: Mapped[str] = mapped_column(String(4))
    number: Mapped[int]
    # Overrides the auditorium's mode, e.g. seats that staff can't reach.
    delivery_mode: Mapped[DeliveryMode | None] = mapped_column(str_enum(DeliveryMode))
    is_active: Mapped[bool] = mapped_column(default=True)

    auditorium: Mapped[Auditorium] = relationship(back_populates="seats")

    @property
    def label(self) -> str:
        return f"{self.row_label}{self.number}"

    @property
    def effective_delivery_mode(self) -> DeliveryMode:
        return self.delivery_mode or self.auditorium.delivery_mode


class QrCode(UUIDPk, Timestamps, Base):
    """Separate from Seat so a code can be revoked and reprinted without touching the seat."""

    __tablename__ = "qr_codes"

    seat_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("seats.id", ondelete="CASCADE"), index=True)
    token: Mapped[str] = mapped_column(String(64), unique=True)
    is_active: Mapped[bool] = mapped_column(default=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    seat: Mapped[Seat] = relationship()


class Showtime(UUIDPk, Timestamps, Base):
    __tablename__ = "showtimes"
    __table_args__ = (
        CheckConstraint("ends_at > starts_at", name="ends_after_start"),
        Index("ix_showtimes_auditorium_starts", "auditorium_id", "starts_at"),
    )

    auditorium_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("auditoriums.id", ondelete="CASCADE"))
    movie_title: Mapped[str] = mapped_column(String(200))
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    auditorium: Mapped[Auditorium] = relationship()
