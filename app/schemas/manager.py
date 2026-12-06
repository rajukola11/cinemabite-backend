import uuid
from datetime import datetime

from pydantic import AwareDatetime, Field, field_validator, model_validator

from app.core.passwords import MIN_PASSWORD_LENGTH
from app.models.enums import Allergen, DeliveryMode, StaffRole
from app.schemas.common import InputModel, OutputModel

# ---------- cinema settings ----------


class CinemaSettingsOut(OutputModel):
    id: uuid.UUID
    name: str
    slug: str
    timezone: str
    currency: str
    ordering_enabled: bool
    order_open_minutes_before_start: int
    order_close_minutes_before_end: int


class CinemaSettingsPatch(InputModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    # False = kitchen closed: no new orders anywhere in the cinema.
    ordering_enabled: bool | None = None
    order_open_minutes_before_start: int | None = Field(default=None, ge=0, le=180)
    order_close_minutes_before_end: int | None = Field(default=None, ge=0, le=180)


# ---------- menu ----------


class VariantIn(InputModel):
    # Set to keep (and update) an existing variant; omit to create a new one.
    id: uuid.UUID | None = None
    name: str = Field(min_length=1, max_length=60)
    price_cents: int = Field(ge=0, le=100_000)
    is_available: bool = True


class ProductIn(InputModel):
    category_id: uuid.UUID
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    image_url: str | None = Field(default=None, max_length=500)
    # Gross price incl. VAT. Ignored when variants are given (their prices apply).
    price_cents: int = Field(default=0, ge=0, le=100_000)
    vat_rate_bp: int = Field(default=1900, ge=0, le=10_000)
    allergens: list[Allergen] = Field(default_factory=list)
    is_available: bool = True
    sort_order: int = 0
    variants: list[VariantIn] = Field(default_factory=list, max_length=10)

    @field_validator("image_url")
    @classmethod
    def _https_only(cls, v: str | None) -> str | None:
        if v and not v.startswith("https://"):
            raise ValueError("image_url must start with https://")
        return v or None

    @field_validator("allergens")
    @classmethod
    def _unique_allergens(cls, v: list[Allergen]) -> list[Allergen]:
        return list(dict.fromkeys(v))

    @model_validator(mode="after")
    def _variant_names_unique(self) -> "ProductIn":
        names = [v.name.strip().lower() for v in self.variants]
        if len(names) != len(set(names)):
            raise ValueError("Variant names must be unique")
        return self


class AvailabilityPatch(InputModel):
    is_available: bool


class VariantOut(OutputModel):
    id: uuid.UUID
    name: str
    price_cents: int
    is_available: bool
    sort_order: int


class ManagerProductOut(OutputModel):
    id: uuid.UUID
    category_id: uuid.UUID
    name: str
    description: str
    image_url: str | None
    price_cents: int
    vat_rate_bp: int
    allergens: list[Allergen]
    is_available: bool
    sort_order: int
    variants: list[VariantOut]


class ManagerCategoryOut(OutputModel):
    id: uuid.UUID
    name: str
    sort_order: int
    is_active: bool
    products: list[ManagerProductOut]


class ManagerMenuOut(OutputModel):
    currency: str
    categories: list[ManagerCategoryOut]


class CategoryIn(InputModel):
    name: str = Field(min_length=1, max_length=80)


class CategoryPatch(InputModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    is_active: bool | None = None
    sort_order: int | None = None


# ---------- screens, seats, QR ----------


class AuditoriumIn(InputModel):
    name: str = Field(min_length=1, max_length=60)
    delivery_mode: DeliveryMode = DeliveryMode.SEAT


class AuditoriumPatch(InputModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    delivery_mode: DeliveryMode | None = None
    # Pause ordering for this screen only.
    ordering_paused: bool | None = None


class AuditoriumOut(OutputModel):
    id: uuid.UUID
    name: str
    delivery_mode: DeliveryMode
    ordering_paused: bool
    seat_count: int
    active_seat_count: int


class SeatsCreate(InputModel):
    # e.g. ["A", "B", "C"]. The frontend expands ranges like "A-H".
    rows: list[str] = Field(min_length=1, max_length=40)
    seats_per_row: int = Field(ge=1, le=80)
    first_number: int = Field(default=1, ge=1, le=500)

    @field_validator("rows")
    @classmethod
    def _clean_rows(cls, rows: list[str]) -> list[str]:
        out = []
        for r in rows:
            r = r.strip().upper()
            if not r or len(r) > 4 or not r.isalnum():
                raise ValueError(f"Invalid row label: {r!r}")
            out.append(r)
        if len(out) != len(set(out)):
            raise ValueError("Row labels must be unique")
        return out


class SeatOut(OutputModel):
    id: uuid.UUID
    row_label: str
    number: int
    label: str
    is_active: bool
    # Null = uses the screen's delivery mode.
    delivery_mode: DeliveryMode | None


class SeatsCreated(OutputModel):
    created: int
    skipped_existing: int
    seats: list[SeatOut]


class SeatPatch(InputModel):
    is_active: bool | None = None
    # Send null to clear the override.
    delivery_mode: DeliveryMode | None = None


class QrCodeOut(OutputModel):
    seat_id: uuid.UUID
    seat_label: str
    row_label: str
    number: int
    url: str
    # Ready-to-print SVG markup.
    svg: str


class QrSheetOut(OutputModel):
    cinema_name: str
    auditorium_name: str
    codes: list[QrCodeOut]


# ---------- showtimes ----------


class ShowtimeIn(InputModel):
    auditorium_id: uuid.UUID
    movie_title: str = Field(min_length=1, max_length=200)
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    # Also create the same screening on the following N days (same local time).
    repeat_days: int = Field(default=0, ge=0, le=13)

    @model_validator(mode="after")
    def _check_times(self) -> "ShowtimeIn":
        _validate_window(self.starts_at, self.ends_at)
        return self


class ShowtimePatch(InputModel):
    movie_title: str | None = Field(default=None, min_length=1, max_length=200)
    starts_at: AwareDatetime | None = None
    ends_at: AwareDatetime | None = None


def _validate_window(starts_at: datetime, ends_at: datetime) -> None:
    if ends_at <= starts_at:
        raise ValueError("ends_at must be after starts_at")
    if (ends_at - starts_at).total_seconds() > 6 * 3600:
        raise ValueError("A screening can't be longer than 6 hours")


class ShowtimeOut(OutputModel):
    id: uuid.UUID
    auditorium_id: uuid.UUID
    auditorium_name: str
    movie_title: str
    starts_at: datetime
    ends_at: datetime
    order_count: int


# ---------- staff ----------


class StaffMemberOut(OutputModel):
    id: uuid.UUID
    name: str
    email: str
    role: StaffRole
    is_active: bool
    last_login_at: datetime | None


class StaffCreate(InputModel):
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    role: StaffRole
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=200)


class StaffPatch(InputModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    role: StaffRole | None = None
    is_active: bool | None = None


class PasswordSet(InputModel):
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=200)
