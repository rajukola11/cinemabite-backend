import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.core.ratelimit import login_limiter
from app.models.enums import StaffRole
from app.seed import DEMO_STAFF, DEMO_STAFF_PASSWORD, SeedResult, qr_token

API = "/api/v1"
M = f"{API}/manager"
BERLIN = ZoneInfo("Europe/Berlin")


@pytest.fixture(autouse=True)
def _reset_limiter():
    login_limiter._failures.clear()


async def login(client, role=StaffRole.MANAGER, email=None, password=DEMO_STAFF_PASSWORD):
    email = email or DEMO_STAFF[role][0]
    r = await client.post(f"{API}/staff/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


# ---------- access ----------


async def test_only_managers(client, seeded):
    for role in (StaffRole.KITCHEN, StaffRole.RUNNER):
        h = await login(client, role)
        r = await client.get(f"{M}/menu", headers=h)
        assert r.status_code == 403
        assert r.json()["error"]["code"] == "manager_only"
    assert (await client.get(f"{M}/menu")).status_code == 401


# ---------- settings ----------


async def test_kitchen_closed_switch_reaches_customers(client, seeded):
    h = await login(client)
    r = await client.patch(f"{M}/cinema", json={"ordering_enabled": False}, headers=h)
    assert r.json()["ordering_enabled"] is False
    s = (await client.post(f"{API}/sessions", json={"qr_token": qr_token(2, "B12")})).json()
    assert s["ordering"]["reason"] == "ordering_disabled"


async def test_settings_validation(client, seeded):
    h = await login(client)
    r = await client.patch(f"{M}/cinema", json={"order_close_minutes_before_end": 500}, headers=h)
    assert r.status_code == 422


# ---------- menu ----------


async def test_menu_lists_everything(client, seeded):
    h = await login(client)
    menu = (await client.get(f"{M}/menu", headers=h)).json()
    names = [p["name"] for c in menu["categories"] for p in c["products"]]
    assert "Hot Dog" in names  # sold out, still listed for the manager


async def test_create_product_with_variants_and_see_it_on_customer_menu(client, seeded: SeedResult):
    h = await login(client)
    cat = (await client.post(f"{M}/categories", json={"name": "Ice cream"}, headers=h)).json()
    body = {
        "category_id": cat["id"],
        "name": "Vanilla Cup",
        "description": "Madagascar vanilla",
        "vat_rate_bp": 700,
        "allergens": ["milk", "milk", "eggs"],
        "variants": [{"name": "Small", "price_cents": 300}, {"name": "Large", "price_cents": 450}],
    }
    r = await client.post(f"{M}/products", json=body, headers=h)
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["price_cents"] == 300  # "from" price
    assert p["allergens"] == ["milk", "eggs"]
    assert [v["name"] for v in p["variants"]] == ["Small", "Large"]

    customer = (await client.get(f"{API}/cinemas/{seeded.cinema.id}/menu")).json()
    ice = next(c for c in customer["categories"] if c["name"] == "Ice cream")
    assert ice["products"][0]["name"] == "Vanilla Cup"


async def test_update_product_variants(client, seeded: SeedResult):
    h = await login(client)
    popcorn = seeded.products["popcorn_sweet"]
    menu = (await client.get(f"{M}/menu", headers=h)).json()
    p = next(p for c in menu["categories"] for p in c["products"] if p["id"] == str(popcorn.id))
    small, medium, _large = p["variants"]
    body = {
        "category_id": p["category_id"],
        "name": "Sweet Popcorn",
        "vat_rate_bp": 700,
        "variants": [
            {"id": small["id"], "name": "Small", "price_cents": 400},
            {"id": medium["id"], "name": "Medium", "price_cents": 550},
            {"name": "XXL", "price_cents": 900},
        ],
    }
    r = await client.put(f"{M}/products/{popcorn.id}", json=body, headers=h)
    assert r.status_code == 200, r.text
    v = r.json()["variants"]
    assert [x["name"] for x in v] == ["Small", "Medium", "XXL"]
    assert v[0]["id"] == small["id"]  # kept, not recreated
    assert r.json()["price_cents"] == 400


async def test_update_product_rejects_foreign_variant(client, seeded: SeedResult):
    h = await login(client)
    popcorn, cola = seeded.products["popcorn_sweet"], seeded.products["cola"]
    menu = (await client.get(f"{M}/menu", headers=h)).json()
    cola_variant = next(p for c in menu["categories"] for p in c["products"] if p["id"] == str(cola.id))["variants"][0]
    body = {
        "category_id": str(popcorn.category_id),
        "name": "Sweet Popcorn",
        "variants": [{"id": cola_variant["id"], "name": "Hijack", "price_cents": 1}],
    }
    r = await client.put(f"{M}/products/{popcorn.id}", json=body, headers=h)
    assert r.json()["error"]["code"] == "variant_invalid"


async def test_sold_out_switch_blocks_orders(client, seeded: SeedResult):
    h = await login(client)
    water = seeded.products["water"]
    r = await client.patch(f"{M}/products/{water.id}/availability", json={"is_available": False}, headers=h)
    assert r.json()["is_available"] is False

    s = (await client.post(f"{API}/sessions", json={"qr_token": qr_token(2, "B12")})).json()
    r = await client.post(
        f"{API}/orders",
        json={"items": [{"product_id": str(water.id), "quantity": 1}]},
        headers={"Authorization": f"Bearer {s['session_token']}", "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r.json()["error"]["code"] == "product_unavailable"


async def test_variant_sold_out(client, seeded: SeedResult):
    h = await login(client)
    menu = (await client.get(f"{M}/menu", headers=h)).json()
    popcorn = next(p for c in menu["categories"] for p in c["products"] if p["name"] == "Sweet Popcorn")
    large = popcorn["variants"][2]
    r = await client.patch(f"{M}/variants/{large['id']}/availability", json={"is_available": False}, headers=h)
    assert [v["is_available"] for v in r.json()["variants"]] == [True, True, False]


async def test_image_url_must_be_https(client, seeded):
    h = await login(client)
    cat = (await client.get(f"{M}/menu", headers=h)).json()["categories"][0]
    r = await client.post(
        f"{M}/products",
        json={"category_id": cat["id"], "name": "X", "price_cents": 100, "image_url": "javascript:alert(1)"},
        headers=h,
    )
    assert r.status_code == 422


async def test_category_hide_and_delete_rules(client, seeded: SeedResult):
    h = await login(client)
    menu = (await client.get(f"{M}/menu", headers=h)).json()
    snacks = next(c for c in menu["categories"] if c["name"] == "Snacks")
    r = await client.delete(f"{M}/categories/{snacks['id']}", headers=h)
    assert r.json()["error"]["code"] == "category_not_empty"

    await client.patch(f"{M}/categories/{snacks['id']}", json={"is_active": False}, headers=h)
    customer = (await client.get(f"{API}/cinemas/{seeded.cinema.id}/menu")).json()
    assert "Snacks" not in [c["name"] for c in customer["categories"]]

    empty = (await client.post(f"{M}/categories", json={"name": "Temp"}, headers=h)).json()
    assert (await client.delete(f"{M}/categories/{empty['id']}", headers=h)).status_code == 204


async def test_delete_product_keeps_order_history(client, seeded: SeedResult):
    water = seeded.products["water"]
    s = (await client.post(f"{API}/sessions", json={"qr_token": qr_token(2, "B12")})).json()
    created = (
        await client.post(
            f"{API}/orders",
            json={"items": [{"product_id": str(water.id), "quantity": 1}]},
            headers={"Authorization": f"Bearer {s['session_token']}", "Idempotency-Key": str(uuid.uuid4())},
        )
    ).json()
    h = await login(client)
    assert (await client.delete(f"{M}/products/{water.id}", headers=h)).status_code == 204
    r = await client.get(f"{API}/orders/{created['order']['id']}", headers={"X-Order-Token": created["access_token"]})
    assert r.json()["items"][0]["product_name"] == "Still Water 0.5 l"


# ---------- screens, seats, QR ----------


async def test_new_screen_seats_and_qr_work_for_customers(client, seeded, clock):
    h = await login(client)
    aud = (await client.post(f"{M}/auditoriums", json={"name": "Screen 3"}, headers=h)).json()
    assert aud["seat_count"] == 0

    r = await client.post(
        f"{M}/auditoriums/{aud['id']}/seats", json={"rows": ["a", "B"], "seats_per_row": 3}, headers=h
    )
    assert r.status_code == 201, r.text
    assert r.json()["created"] == 6
    assert [s["label"] for s in r.json()["seats"]] == ["A1", "A2", "A3", "B1", "B2", "B3"]

    # Re-running to extend row B only adds what's missing.
    r = await client.post(
        f"{M}/auditoriums/{aud['id']}/seats",
        json={"rows": ["B"], "seats_per_row": 5, "first_number": 1},
        headers=h,
    )
    assert (r.json()["created"], r.json()["skipped_existing"]) == (2, 3)

    sheet = (await client.get(f"{M}/auditoriums/{aud['id']}/qr-codes", headers=h)).json()
    assert len(sheet["codes"]) == 8
    code = sheet["codes"][0]
    assert code["svg"].startswith("<svg")
    token = code["url"].rsplit("/s/", 1)[1]
    assert len(token) == 16

    # Add a screening, then the printed code works for a customer.
    start = clock.now - timedelta(minutes=5)
    await client.post(
        f"{M}/showtimes",
        json={
            "auditorium_id": aud["id"],
            "movie_title": "New Film",
            "starts_at": start.isoformat(),
            "ends_at": (start + timedelta(hours=2)).isoformat(),
        },
        headers=h,
    )
    s = (await client.post(f"{API}/sessions", json={"qr_token": token})).json()
    assert s["auditorium"]["name"] == "Screen 3"
    assert s["seat"]["label"] == "A1"
    assert s["ordering"]["open"] is True


async def test_rotate_qr_kills_old_code(client, seeded, clock):
    h = await login(client)
    screens = (await client.get(f"{M}/auditoriums", headers=h)).json()
    screen2 = next(a for a in screens if a["name"] == "Screen 2")
    seats = (await client.get(f"{M}/auditoriums/{screen2['id']}/seats", headers=h)).json()
    b12 = next(s for s in seats if s["label"] == "B12")

    new = (await client.post(f"{M}/seats/{b12['id']}/qr/rotate", headers=h)).json()
    old = await client.post(f"{API}/sessions", json={"qr_token": qr_token(2, "B12")})
    assert old.json()["error"]["code"] == "qr_invalid"
    fresh = await client.post(f"{API}/sessions", json={"qr_token": new["url"].rsplit("/s/", 1)[1]})
    assert fresh.json()["seat"]["label"] == "B12"


async def test_deactivated_seat_and_delivery_override(client, seeded):
    h = await login(client)
    screen2 = next(a for a in (await client.get(f"{M}/auditoriums", headers=h)).json() if a["name"] == "Screen 2")
    seats = (await client.get(f"{M}/auditoriums/{screen2['id']}/seats", headers=h)).json()
    a1 = next(s for s in seats if s["label"] == "A1")
    c1 = next(s for s in seats if s["label"] == "C1")

    await client.patch(f"{M}/seats/{a1['id']}", json={"is_active": False}, headers=h)
    r = await client.post(f"{API}/sessions", json={"qr_token": qr_token(2, "A1")})
    assert r.json()["error"]["code"] == "qr_invalid"

    assert c1["delivery_mode"] == "aisle"
    r = await client.patch(f"{M}/seats/{c1['id']}", json={"delivery_mode": None}, headers=h)
    assert r.json()["delivery_mode"] is None
    s = (await client.post(f"{API}/sessions", json={"qr_token": qr_token(2, "C1")})).json()
    assert s["ordering"]["delivery_mode"] == "seat"


async def test_pause_one_screen(client, seeded):
    h = await login(client)
    screen2 = next(a for a in (await client.get(f"{M}/auditoriums", headers=h)).json() if a["name"] == "Screen 2")
    r = await client.patch(f"{M}/auditoriums/{screen2['id']}", json={"ordering_paused": True}, headers=h)
    assert r.json()["ordering_paused"] is True
    s = (await client.post(f"{API}/sessions", json={"qr_token": qr_token(2, "B12")})).json()
    assert s["ordering"]["reason"] == "ordering_paused"


async def test_screen_names_unique(client, seeded):
    h = await login(client)
    r = await client.post(f"{M}/auditoriums", json={"name": "Screen 2"}, headers=h)
    assert r.json()["error"]["code"] == "auditorium_name_taken"


async def test_bad_row_labels(client, seeded):
    h = await login(client)
    aud = (await client.post(f"{M}/auditoriums", json={"name": "Screen 9"}, headers=h)).json()
    r = await client.post(
        f"{M}/auditoriums/{aud['id']}/seats", json={"rows": ["A", "a"], "seats_per_row": 2}, headers=h
    )
    assert r.status_code == 422


# ---------- showtimes ----------


def local(day_offset: int, hh: int, mm: int = 0) -> datetime:
    base = datetime.now(BERLIN).replace(hour=hh, minute=mm, second=0, microsecond=0)
    return base + timedelta(days=day_offset)


async def test_showtime_repeat_and_list(client, seeded: SeedResult):
    h = await login(client)
    screen1 = next(a for a in (await client.get(f"{M}/auditoriums", headers=h)).json() if a["name"] == "Screen 1")
    start = local(2, 20, 15)
    r = await client.post(
        f"{M}/showtimes",
        json={
            "auditorium_id": screen1["id"],
            "movie_title": "Evening Film",
            "starts_at": start.isoformat(),
            "ends_at": (start + timedelta(minutes=130)).isoformat(),
            "repeat_days": 2,
        },
        headers=h,
    )
    assert r.status_code == 201, r.text
    created = r.json()
    assert len(created) == 3
    # Same local clock time every day.
    assert {datetime.fromisoformat(s["starts_at"]).astimezone(BERLIN).strftime("%H:%M") for s in created} == {"20:15"}

    listed = (await client.get(f"{M}/showtimes", params={"day": start.date().isoformat(), "days": 3}, headers=h)).json()
    assert [s["movie_title"] for s in listed] == ["Evening Film"] * 3


async def test_showtime_overlap_creates_nothing(client, seeded):
    h = await login(client)
    screen1 = next(a for a in (await client.get(f"{M}/auditoriums", headers=h)).json() if a["name"] == "Screen 1")
    first = local(3, 18)
    await client.post(
        f"{M}/showtimes",
        json={
            "auditorium_id": screen1["id"],
            "movie_title": "A",
            "starts_at": (first + timedelta(days=1)).isoformat(),
            "ends_at": (first + timedelta(days=1, hours=2)).isoformat(),
        },
        headers=h,
    )
    # Repeating from the day before collides on day 2: nothing may be created.
    r = await client.post(
        f"{M}/showtimes",
        json={
            "auditorium_id": screen1["id"],
            "movie_title": "B",
            "starts_at": (first + timedelta(hours=1)).isoformat(),
            "ends_at": (first + timedelta(hours=3)).isoformat(),
            "repeat_days": 1,
        },
        headers=h,
    )
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "showtime_overlap"
    listed = (await client.get(f"{M}/showtimes", params={"day": first.date().isoformat(), "days": 2}, headers=h)).json()
    assert [s["movie_title"] for s in listed] == ["A"]


async def test_showtime_time_validation(client, seeded):
    h = await login(client)
    screen1 = next(a for a in (await client.get(f"{M}/auditoriums", headers=h)).json() if a["name"] == "Screen 1")
    start = local(4, 18)
    for ends in (start - timedelta(minutes=1), start + timedelta(hours=7)):
        r = await client.post(
            f"{M}/showtimes",
            json={
                "auditorium_id": screen1["id"],
                "movie_title": "X",
                "starts_at": start.isoformat(),
                "ends_at": ends.isoformat(),
            },
            headers=h,
        )
        assert r.status_code == 422
    # Times without a timezone are ambiguous: rejected.
    r = await client.post(
        f"{M}/showtimes",
        json={
            "auditorium_id": screen1["id"],
            "movie_title": "X",
            "starts_at": "2030-01-01T18:00:00",
            "ends_at": "2030-01-01T20:00:00",
        },
        headers=h,
    )
    assert r.status_code == 422


async def test_showtime_with_orders_cannot_be_deleted(client, seeded: SeedResult):
    s = (await client.post(f"{API}/sessions", json={"qr_token": qr_token(2, "B12")})).json()
    await client.post(
        f"{API}/orders",
        json={"items": [{"product_id": str(seeded.products["water"].id), "quantity": 1}]},
        headers={"Authorization": f"Bearer {s['session_token']}", "Idempotency-Key": str(uuid.uuid4())},
    )
    h = await login(client)
    r = await client.delete(f"{M}/showtimes/{seeded.showtime.id}", headers=h)
    assert r.json()["error"]["code"] == "showtime_has_orders"


async def test_move_showtime(client, seeded: SeedResult):
    h = await login(client)
    # The seeded demo screening is 12 h (dev convenience); real ones are capped at 6 h.
    new_end = seeded.showtime.starts_at + timedelta(hours=2, minutes=30)
    r = await client.patch(f"{M}/showtimes/{seeded.showtime.id}", json={"ends_at": new_end.isoformat()}, headers=h)
    assert r.status_code == 200
    assert datetime.fromisoformat(r.json()["ends_at"]) == new_end


# ---------- staff ----------


async def test_staff_lifecycle(client, seeded):
    h = await login(client)
    r = await client.post(
        f"{M}/staff",
        json={"name": "Anna", "email": "Anna@Kino.de", "role": "kitchen", "password": "anna-password-1"},
        headers=h,
    )
    assert r.status_code == 201, r.text
    anna = r.json()
    assert anna["email"] == "anna@kino.de"

    anna_h = await login(client, email="anna@kino.de", password="anna-password-1")
    assert (await client.get(f"{API}/staff/me", headers=anna_h)).status_code == 200

    # Deactivating signs her out immediately.
    await client.patch(f"{M}/staff/{anna['id']}", json={"is_active": False}, headers=h)
    assert (await client.get(f"{API}/staff/me", headers=anna_h)).status_code == 401

    # Reactivate + new password: old password stops working.
    await client.patch(f"{M}/staff/{anna['id']}", json={"is_active": True}, headers=h)
    await client.post(f"{M}/staff/{anna['id']}/password", json={"password": "new-password-22"}, headers=h)
    r = await client.post(f"{API}/staff/auth/login", json={"email": "anna@kino.de", "password": "anna-password-1"})
    assert r.status_code == 401
    await login(client, email="anna@kino.de", password="new-password-22")


async def test_staff_rules(client, seeded: SeedResult):
    h = await login(client)
    r = await client.post(
        f"{M}/staff",
        json={"name": "Dup", "email": DEMO_STAFF[StaffRole.KITCHEN][0], "role": "kitchen", "password": "x" * 12},
        headers=h,
    )
    assert r.json()["error"]["code"] == "email_taken"

    r = await client.post(
        f"{M}/staff", json={"name": "Short", "email": "s@k.de", "role": "kitchen", "password": "short"}, headers=h
    )
    assert r.status_code == 422

    me = seeded.staff[StaffRole.MANAGER]
    r = await client.patch(f"{M}/staff/{me.id}", json={"is_active": False}, headers=h)
    assert r.json()["error"]["code"] == "cannot_change_self"
    r = await client.patch(f"{M}/staff/{me.id}", json={"role": "kitchen"}, headers=h)
    assert r.json()["error"]["code"] == "cannot_change_self"


async def test_qr_svg_scales_and_scans(client, seeded):
    """The print sheet resizes the SVG; without a viewBox it would be cropped and unscannable."""
    h = await login(client)
    screen2 = next(a for a in (await client.get(f"{M}/auditoriums", headers=h)).json() if a["name"] == "Screen 2")
    code = (await client.get(f"{M}/auditoriums/{screen2['id']}/qr-codes", headers=h)).json()["codes"][0]
    assert "viewBox=" in code["svg"]
    assert 'width="' not in code["svg"].split(">", 1)[0]
