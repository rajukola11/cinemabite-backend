"""Manager-only endpoints: menu, screens/seats/QR codes, showtimes, staff, settings.
Every call is scoped to the signed-in manager's own cinema."""

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query, Response, status

from app.api.deps import CurrentManager, DbSession, Now
from app.models import Cinema
from app.schemas.common import error_responses
from app.schemas.manager import (
    AuditoriumIn,
    AuditoriumOut,
    AuditoriumPatch,
    AvailabilityPatch,
    CategoryIn,
    CategoryPatch,
    CinemaSettingsOut,
    CinemaSettingsPatch,
    ManagerCategoryOut,
    ManagerMenuOut,
    ManagerProductOut,
    PasswordSet,
    ProductIn,
    QrCodeOut,
    QrSheetOut,
    SeatOut,
    SeatPatch,
    SeatsCreate,
    SeatsCreated,
    ShowtimeIn,
    ShowtimeOut,
    ShowtimePatch,
    StaffCreate,
    StaffMemberOut,
    StaffPatch,
)
from app.services import manage_menu, manage_showtimes, manage_staff, manage_venue

router = APIRouter(prefix="/manager", tags=["manager"], responses=error_responses(401, 403))

NO_CONTENT = Response(status_code=status.HTTP_204_NO_CONTENT)


async def _cinema(db, ctx) -> Cinema:
    return await db.get(Cinema, ctx.staff.cinema_id)


# ---------- settings ----------


@router.get("/cinema", response_model=CinemaSettingsOut)
async def get_cinema(ctx: CurrentManager, db: DbSession) -> CinemaSettingsOut:
    return CinemaSettingsOut.model_validate(await _cinema(db, ctx))


@router.patch("/cinema", response_model=CinemaSettingsOut)
async def update_cinema(body: CinemaSettingsPatch, ctx: CurrentManager, db: DbSession) -> CinemaSettingsOut:
    """`ordering_enabled: false` closes ordering for the whole cinema (e.g. kitchen closed)."""
    cinema = await _cinema(db, ctx)
    for field, value in body.model_dump(exclude_none=True).items():
        setattr(cinema, field, value.strip() if isinstance(value, str) else value)
    await db.commit()
    return CinemaSettingsOut.model_validate(cinema)


# ---------- menu ----------


@router.get("/menu", response_model=ManagerMenuOut)
async def get_menu(ctx: CurrentManager, db: DbSession) -> ManagerMenuOut:
    """All categories and products, including hidden categories and sold-out items."""
    cinema = await _cinema(db, ctx)
    categories = await manage_menu.get_menu(db, cinema.id)
    return ManagerMenuOut(
        currency=cinema.currency, categories=[ManagerCategoryOut.model_validate(c) for c in categories]
    )


@router.post("/categories", response_model=ManagerCategoryOut, status_code=201, responses=error_responses(422))
async def create_category(body: CategoryIn, ctx: CurrentManager, db: DbSession) -> ManagerCategoryOut:
    cat = await manage_menu.create_category(db, ctx.staff.cinema_id, body)
    return ManagerCategoryOut(id=cat.id, name=cat.name, sort_order=cat.sort_order, is_active=cat.is_active, products=[])


@router.patch("/categories/{category_id}", status_code=204, responses=error_responses(404))
async def update_category(category_id: uuid.UUID, body: CategoryPatch, ctx: CurrentManager, db: DbSession) -> Response:
    """Rename, hide (`is_active: false`) or reorder a category."""
    await manage_menu.update_category(db, ctx.staff.cinema_id, category_id, body)
    return NO_CONTENT


@router.delete("/categories/{category_id}", status_code=204, responses=error_responses(404, 409))
async def delete_category(category_id: uuid.UUID, ctx: CurrentManager, db: DbSession) -> Response:
    await manage_menu.delete_category(db, ctx.staff.cinema_id, category_id)
    return NO_CONTENT


@router.post("/products", response_model=ManagerProductOut, status_code=201, responses=error_responses(404, 422))
async def create_product(body: ProductIn, ctx: CurrentManager, db: DbSession) -> ManagerProductOut:
    """Prices are gross (incl. VAT) in cents. `vat_rate_bp`: 700 = 7 %, 1900 = 19 %."""
    return ManagerProductOut.model_validate(await manage_menu.create_product(db, ctx.staff.cinema_id, body))


@router.put("/products/{product_id}", response_model=ManagerProductOut, responses=error_responses(404, 422))
async def update_product(
    product_id: uuid.UUID, body: ProductIn, ctx: CurrentManager, db: DbSession
) -> ManagerProductOut:
    """Full replace. Variants with an `id` are updated, without one are added, missing ones are removed."""
    product = await manage_menu.update_product(db, ctx.staff.cinema_id, product_id, body)
    return ManagerProductOut.model_validate(product)


@router.patch("/products/{product_id}/availability", response_model=ManagerProductOut, responses=error_responses(404))
async def set_product_availability(
    product_id: uuid.UUID, body: AvailabilityPatch, ctx: CurrentManager, db: DbSession
) -> ManagerProductOut:
    """Quick sold-out switch."""
    product = await manage_menu.set_product_availability(db, ctx.staff.cinema_id, product_id, body.is_available)
    return ManagerProductOut.model_validate(product)


@router.patch("/variants/{variant_id}/availability", response_model=ManagerProductOut, responses=error_responses(404))
async def set_variant_availability(
    variant_id: uuid.UUID, body: AvailabilityPatch, ctx: CurrentManager, db: DbSession
) -> ManagerProductOut:
    """Sold-out switch for one size, e.g. only Large popcorn is out."""
    product = await manage_menu.set_variant_availability(db, ctx.staff.cinema_id, variant_id, body.is_available)
    return ManagerProductOut.model_validate(product)


@router.delete("/products/{product_id}", status_code=204, responses=error_responses(404))
async def delete_product(product_id: uuid.UUID, ctx: CurrentManager, db: DbSession) -> Response:
    await manage_menu.delete_product(db, ctx.staff.cinema_id, product_id)
    return NO_CONTENT


# ---------- screens, seats, QR codes ----------


@router.get("/auditoriums", response_model=list[AuditoriumOut])
async def list_auditoriums(ctx: CurrentManager, db: DbSession) -> list[AuditoriumOut]:
    return await manage_venue.list_auditoriums(db, ctx.staff.cinema_id)


@router.post("/auditoriums", response_model=AuditoriumOut, status_code=201, responses=error_responses(409, 422))
async def create_auditorium(body: AuditoriumIn, ctx: CurrentManager, db: DbSession) -> AuditoriumOut:
    return await manage_venue.create_auditorium(db, ctx.staff.cinema_id, body)


@router.patch("/auditoriums/{auditorium_id}", response_model=AuditoriumOut, responses=error_responses(404, 409))
async def update_auditorium(
    auditorium_id: uuid.UUID, body: AuditoriumPatch, ctx: CurrentManager, db: DbSession
) -> AuditoriumOut:
    """`ordering_paused: true` stops new orders from this screen only."""
    return await manage_venue.update_auditorium(db, ctx.staff.cinema_id, auditorium_id, body)


@router.get("/auditoriums/{auditorium_id}/seats", response_model=list[SeatOut], responses=error_responses(404))
async def list_seats(auditorium_id: uuid.UUID, ctx: CurrentManager, db: DbSession) -> list[SeatOut]:
    seats = await manage_venue.list_seats(db, ctx.staff.cinema_id, auditorium_id)
    return [SeatOut.model_validate(s) for s in seats]


@router.post(
    "/auditoriums/{auditorium_id}/seats",
    response_model=SeatsCreated,
    status_code=201,
    responses=error_responses(404, 422),
)
async def create_seats(auditorium_id: uuid.UUID, body: SeatsCreate, ctx: CurrentManager, db: DbSession) -> SeatsCreated:
    """Adds `rows` × `seats_per_row` seats, each with its own QR code. Existing seats are skipped."""
    created, skipped, seats = await manage_venue.create_seats(db, ctx.staff.cinema_id, auditorium_id, body)
    return SeatsCreated(created=created, skipped_existing=skipped, seats=[SeatOut.model_validate(s) for s in seats])


@router.patch("/seats/{seat_id}", response_model=SeatOut, responses=error_responses(404))
async def update_seat(seat_id: uuid.UUID, body: SeatPatch, ctx: CurrentManager, db: DbSession) -> SeatOut:
    """Deactivate a seat (its QR code stops working) or override its delivery mode (`null` clears it)."""
    return SeatOut.model_validate(await manage_venue.update_seat(db, ctx.staff.cinema_id, seat_id, body))


@router.get("/auditoriums/{auditorium_id}/qr-codes", response_model=QrSheetOut, responses=error_responses(404))
async def qr_sheet(auditorium_id: uuid.UUID, ctx: CurrentManager, db: DbSession) -> QrSheetOut:
    """Every active seat's QR code as SVG, for printing stickers."""
    cinema, aud, codes = await manage_venue.qr_sheet(db, ctx.staff.cinema_id, auditorium_id)
    return QrSheetOut(cinema_name=cinema.name, auditorium_name=aud.name, codes=codes)


@router.post("/seats/{seat_id}/qr/rotate", response_model=QrCodeOut, responses=error_responses(404))
async def rotate_qr(seat_id: uuid.UUID, ctx: CurrentManager, db: DbSession, now: Now) -> QrCodeOut:
    """New QR code for one seat. The old code stops working immediately."""
    return await manage_venue.rotate_qr(db, ctx.staff.cinema_id, seat_id, now)


# ---------- showtimes ----------


@router.get("/showtimes", response_model=list[ShowtimeOut])
async def list_showtimes(
    ctx: CurrentManager,
    db: DbSession,
    day: Annotated[date, Query(description="First day, in the cinema's local time (YYYY-MM-DD)")],
    days: Annotated[int, Query(ge=1, le=31)] = 1,
) -> list[ShowtimeOut]:
    return await manage_showtimes.list_showtimes(db, await _cinema(db, ctx), day, days)


@router.post("/showtimes", response_model=list[ShowtimeOut], status_code=201, responses=error_responses(404, 409, 422))
async def create_showtimes(body: ShowtimeIn, ctx: CurrentManager, db: DbSession) -> list[ShowtimeOut]:
    """Creates one screening, or one per day with `repeat_days`. If any of them overlaps
    another screening in the same screen, none are created (409 `showtime_overlap`)."""
    return await manage_showtimes.create_showtimes(db, await _cinema(db, ctx), body)


@router.patch("/showtimes/{showtime_id}", response_model=ShowtimeOut, responses=error_responses(404, 409, 422))
async def update_showtime(
    showtime_id: uuid.UUID, body: ShowtimePatch, ctx: CurrentManager, db: DbSession
) -> ShowtimeOut:
    return await manage_showtimes.update_showtime(db, await _cinema(db, ctx), showtime_id, body)


@router.delete("/showtimes/{showtime_id}", status_code=204, responses=error_responses(404, 409))
async def delete_showtime(showtime_id: uuid.UUID, ctx: CurrentManager, db: DbSession) -> Response:
    """Only screenings without orders can be deleted."""
    await manage_showtimes.delete_showtime(db, await _cinema(db, ctx), showtime_id)
    return NO_CONTENT


# ---------- staff ----------


@router.get("/staff", response_model=list[StaffMemberOut])
async def list_staff(ctx: CurrentManager, db: DbSession) -> list[StaffMemberOut]:
    return [StaffMemberOut.model_validate(u) for u in await manage_staff.list_staff(db, ctx.staff.cinema_id)]


@router.post("/staff", response_model=StaffMemberOut, status_code=201, responses=error_responses(409, 422))
async def create_staff(body: StaffCreate, ctx: CurrentManager, db: DbSession) -> StaffMemberOut:
    return StaffMemberOut.model_validate(await manage_staff.create_staff(db, ctx.staff.cinema_id, body))


@router.patch("/staff/{staff_id}", response_model=StaffMemberOut, responses=error_responses(404, 409))
async def update_staff(
    staff_id: uuid.UUID, body: StaffPatch, ctx: CurrentManager, db: DbSession, now: Now
) -> StaffMemberOut:
    """Deactivating someone signs them out on every device immediately."""
    return StaffMemberOut.model_validate(await manage_staff.update_staff(db, ctx.staff, staff_id, body, now))


@router.post("/staff/{staff_id}/password", status_code=204, responses=error_responses(404, 422))
async def set_password(
    staff_id: uuid.UUID, body: PasswordSet, ctx: CurrentManager, db: DbSession, now: Now
) -> Response:
    """Set a new password. The person is signed out everywhere and must use the new one."""
    await manage_staff.set_password(db, ctx.staff, staff_id, body.password, now)
    return NO_CONTENT
