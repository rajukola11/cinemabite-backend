"""Demo data: one cinema, two screens, a menu, and a showtime running right now.

QR tokens are predictable here (demo-s2-B12 = Screen 2, seat B12) so frontend
links stay stable between reseeds. Real QR tokens come from new_token().
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.passwords import hash_password
from app.models import Auditorium, Category, Cinema, Product, ProductVariant, QrCode, Seat, Showtime, StaffUser
from app.models.enums import Allergen as A
from app.models.enums import DeliveryMode, StaffRole

# Dev-only accounts. Never seed these into a real cinema.
DEMO_STAFF_PASSWORD = "demo-password"
DEMO_STAFF = {
    StaffRole.KITCHEN: ("kitchen@demo.cinemabite.de", "Kim Kitchen"),
    StaffRole.RUNNER: ("runner@demo.cinemabite.de", "Rafi Runner"),
    StaffRole.MANAGER: ("manager@demo.cinemabite.de", "Mia Manager"),
}

ROWS = "ABC"
SEATS_PER_ROW = 12
FOOD_VAT = 700
DRINK_VAT = 1900


@dataclass
class SeedResult:
    cinema: Cinema
    screens: dict[int, Auditorium]
    showtime: Showtime
    products: dict[str, Product] = field(default_factory=dict)
    staff: dict[StaffRole, StaffUser] = field(default_factory=dict)


def qr_token(screen: int, seat_label: str) -> str:
    return f"demo-s{screen}-{seat_label}"


async def seed_demo(db: AsyncSession, now: datetime) -> SeedResult:
    cinema = Cinema(id=uuid.uuid4(), name="Berlin Cinema", slug="berlin-cinema")
    db.add(cinema)

    screens: dict[int, Auditorium] = {}
    for n in (1, 2):
        aud = Auditorium(cinema=cinema, name=f"Screen {n}", delivery_mode=DeliveryMode.SEAT)
        screens[n] = aud
        for row in ROWS:
            for num in range(1, SEATS_PER_ROW + 1):
                seat = Seat(auditorium=aud, row_label=row, number=num)
                # Example override: the back row is handed over at the aisle.
                if row == ROWS[-1]:
                    seat.delivery_mode = DeliveryMode.AISLE
                db.add(QrCode(seat=seat, token=qr_token(n, f"{row}{num}")))

    # Screen 2 is mid-screening, whenever you run this. Screen 1 has nothing today.
    showtime = Showtime(
        auditorium=screens[2],
        movie_title="Demo Movie",
        starts_at=now - timedelta(minutes=15),
        ends_at=now + timedelta(hours=12),
    )
    db.add(showtime)

    def category(name: str, order: int) -> Category:
        c = Category(cinema_id=cinema.id, name=name, sort_order=order)
        db.add(c)
        return c

    popcorn, drinks, snacks, combos = (
        category("Popcorn", 1), category("Drinks", 2), category("Snacks", 3), category("Combos", 4)
    )  # fmt: skip

    products: dict[str, Product] = {}

    def product(key: str, cat: Category, name: str, price: int, vat: int, *, desc: str = "",
                allergens: tuple[A, ...] = (), variants: tuple[tuple[str, int], ...] = (),
                available: bool = True, order: int = 0) -> Product:  # fmt: skip
        p = Product(
            cinema_id=cinema.id, category=cat, name=name, description=desc, price_cents=price, vat_rate_bp=vat,
            allergens=[a.value for a in allergens], is_available=available, sort_order=order,
            variants=[ProductVariant(name=v, price_cents=c, sort_order=i) for i, (v, c) in enumerate(variants)],
        )  # fmt: skip
        products[key] = p
        db.add(p)
        return p

    product(
        "popcorn_sweet",
        popcorn,
        "Sweet Popcorn",
        450,
        FOOD_VAT,
        desc="Freshly popped, caramelised sugar.",
        variants=(("Small", 450), ("Medium", 550), ("Large", 650)),
        order=1,
    )
    product(
        "popcorn_salted",
        popcorn,
        "Salted Popcorn",
        450,
        FOOD_VAT,
        desc="Freshly popped, sea salt.",
        variants=(("Small", 450), ("Medium", 550), ("Large", 650)),
        order=2,
    )
    product("cola", drinks, "Coca-Cola", 350, DRINK_VAT, variants=(("0.5 l", 350), ("0.75 l", 450)), order=1)
    product("water", drinks, "Still Water 0.5 l", 250, DRINK_VAT, order=2)
    product("nachos", snacks, "Nachos with Cheese Dip", 590, FOOD_VAT, allergens=(A.MILK,), order=1)
    product("mms", snacks, "M&M's Peanut", 320, FOOD_VAT, allergens=(A.PEANUTS, A.MILK, A.SOYBEANS), order=2)
    product("hotdog", snacks, "Hot Dog", 490, FOOD_VAT, allergens=(A.GLUTEN, A.MUSTARD), available=False, order=3)
    # Note: a combo mixing 7 % food and a 19 % drink needs its VAT split in Germany.
    # Not modelled yet; ask your tax advisor how the cinema allocates it.
    product("combo", combos, "Movie Combo", 990, FOOD_VAT,
            desc="Medium popcorn and a 0.5 l drink.", order=1)  # fmt: skip

    password_hash = hash_password(DEMO_STAFF_PASSWORD)
    staff = {
        role: StaffUser(cinema=cinema, email=email, name=name, role=role, password_hash=password_hash)
        for role, (email, name) in DEMO_STAFF.items()
    }
    db.add_all(staff.values())

    await db.commit()
    return SeedResult(cinema=cinema, screens=screens, showtime=showtime, products=products, staff=staff)
