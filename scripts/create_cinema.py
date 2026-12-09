"""Create a cinema. The first step for a real venue (the seed is for development only).

    python -m scripts.create_cinema --name "Kino am Park" --slug kino-am-park

Then create its first manager:

    python -m scripts.create_staff --cinema kino-am-park --email chef@kino.de --name "Anna" --role manager

The manager sets up screens, seats, QR codes, menu and showtimes in the web app.
"""

import argparse
import asyncio
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select

from app.db.session import SessionLocal, engine
from app.models import Cinema


async def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--name", required=True)
    p.add_argument("--slug", required=True, help="short id, lowercase letters/numbers/dashes, e.g. kino-am-park")
    p.add_argument("--timezone", default="Europe/Berlin")
    p.add_argument("--currency", default="EUR")
    args = p.parse_args()

    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", args.slug):
        raise SystemExit("Slug: lowercase letters, numbers and dashes only (e.g. kino-am-park).")
    try:
        ZoneInfo(args.timezone)
    except ZoneInfoNotFoundError:
        raise SystemExit(f"Unknown time zone {args.timezone!r}. Example: Europe/Berlin") from None

    async with SessionLocal() as db:
        if await db.scalar(select(Cinema.id).where(Cinema.slug == args.slug)):
            raise SystemExit(f"A cinema with slug {args.slug!r} already exists.")
        cinema = Cinema(name=args.name.strip(), slug=args.slug, timezone=args.timezone, currency=args.currency.upper())
        db.add(cinema)
        await db.commit()
        print(f"Created {cinema.name} ({cinema.slug}), id {cinema.id}")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
