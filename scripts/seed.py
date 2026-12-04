"""Reset the database contents and load demo data.

    python -m scripts.seed

Refuses to run when ENV=prod.
"""

import asyncio

from sqlalchemy import text

from app.core.clock import utcnow
from app.core.config import settings
from app.db.base import Base
from app.db.session import SessionLocal, engine
from app.seed import DEMO_STAFF, DEMO_STAFF_PASSWORD, qr_token, seed_demo


async def main() -> None:
    if settings.env == "prod":
        raise SystemExit("Refusing to seed a prod database.")

    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} CASCADE"))

    async with SessionLocal() as db:
        result = await seed_demo(db, utcnow())

    base = settings.customer_app_url
    print(f"Seeded cinema {result.cinema.name} ({result.cinema.id})")
    print(f"Showtime on Screen 2 ends at {result.showtime.ends_at:%H:%M} UTC. Reseed to get a fresh one.\n")
    print("QR tokens to try:")
    print(f"  {qr_token(2, 'B12'):<14} Screen 2, seat B12 -> ordering open    {base}/s/{qr_token(2, 'B12')}")
    print(f"  {qr_token(2, 'C3'):<14} Screen 2, seat C3  -> aisle handover")
    print(f"  {qr_token(1, 'A1'):<14} Screen 1, seat A1  -> no showtime")
    print(f"\nStaff board: {base}/staff  (password for all: {DEMO_STAFF_PASSWORD})")
    for role, (email, _) in DEMO_STAFF.items():
        print(f"  {role.value:<8} {email}")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
