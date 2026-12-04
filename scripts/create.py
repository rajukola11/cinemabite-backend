"""Create a staff account for a cinema. Asks for the password, so it never lands in shell history.

python -m scripts.create_staff --cinema berlin-cinema --email anna@kino.de --name "Anna" --role kitchen
"""

import argparse
import asyncio
import getpass

from sqlalchemy import select

from app.core.passwords import MIN_PASSWORD_LENGTH, hash_password
from app.db.session import SessionLocal, engine
from app.models import Cinema, StaffUser
from app.models.enums import StaffRole
from app.services.staff_auth import normalize_email


async def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cinema", required=True, help="cinema slug, e.g. berlin-cinema")
    p.add_argument("--email", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--role", required=True, choices=[r.value for r in StaffRole])
    args = p.parse_args()

    password = getpass.getpass("Password: ")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise SystemExit(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    if getpass.getpass("Repeat password: ") != password:
        raise SystemExit("Passwords don't match.")

    async with SessionLocal() as db:
        cinema = (await db.execute(select(Cinema).where(Cinema.slug == args.cinema))).scalar_one_or_none()
        if cinema is None:
            raise SystemExit(f"No cinema with slug {args.cinema!r}.")
        email = normalize_email(args.email)
        if await db.scalar(select(StaffUser.id).where(StaffUser.email == email)):
            raise SystemExit(f"{email} already exists.")
        db.add(
            StaffUser(
                cinema_id=cinema.id,
                email=email,
                name=args.name,
                role=StaffRole(args.role),
                password_hash=hash_password(password),
            )
        )
        await db.commit()
    await engine.dispose()
    print(f"Created {args.role} {email} for {cinema.name}.")


if __name__ == "__main__":
    asyncio.run(main())
