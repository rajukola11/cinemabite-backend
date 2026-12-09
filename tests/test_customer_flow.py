import uuid
from datetime import timedelta

import httpx
from sqlalchemy import update

from app.db.session import SessionLocal
from app.models import Auditorium, Product
from app.seed import SeedResult, qr_token
from app.services.pricing import included_vat_cents

API = "/api/v1"


async def start(client: httpx.AsyncClient, token: str = qr_token(2, "B12")) -> dict:
    r = await client.post(f"{API}/sessions", json={"qr_token": token})
    assert r.status_code == 200, r.text
    return r.json()


def auth(session: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {session['session_token']}"}


async def place(client, session, items, *, key=None, tip=0, notes=None) -> httpx.Response:
    body = {"items": items, "tip_cents": tip}
    if notes is not None:
        body["notes"] = notes
    headers = auth(session) | {"Idempotency-Key": key or str(uuid.uuid4())}
    return await client.post(f"{API}/orders", json=body, headers=headers)


def variant_id(p, name: str) -> str:
    return str(next(v.id for v in p.variants if v.name == name))


# ---------- sessions ----------


async def test_health(client, seeded):
    r = await client.get("/health")
    assert r.json() == {"status": "ok", "database": "ok"}


async def test_invalid_qr(client, seeded):
    r = await client.post(f"{API}/sessions", json={"qr_token": "does-not-exist"})
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "qr_invalid"


async def test_session_during_showtime(client, seeded: SeedResult):
    s = await start(client)
    assert s["session_token"]
    assert s["cinema"]["name"] == "Berlin Cinema"
    assert s["auditorium"]["name"] == "Screen 2"
    assert s["seat"]["label"] == "B12"
    assert s["showtime"]["movie_title"] == "Demo Movie"
    assert s["ordering"] == {
        "open": True,
        "reason": None,
        "opens_at": s["ordering"]["opens_at"],
        "closes_at": s["ordering"]["closes_at"],
        "delivery_mode": "seat",
    }


async def test_back_row_uses_seat_delivery_override(client, seeded):
    s = await start(client, qr_token(2, "C3"))
    assert s["ordering"]["delivery_mode"] == "aisle"


async def test_no_showtime_gives_no_session(client, seeded):
    s = await start(client, qr_token(1, "A1"))
    assert s["session_token"] is None
    assert s["ordering"]["open"] is False
    assert s["ordering"]["reason"] == "no_showtime"


async def test_ordering_closes_before_film_ends(client, seeded, clock):
    s = await start(client)
    # 15 min before the film ends; the cutoff is 20 min.
    clock.now = seeded.showtime.ends_at - timedelta(minutes=15)
    r = await client.get(f"{API}/session", headers=auth(s))
    assert r.json()["ordering"]["reason"] == "closed_for_showtime"
    r = await place(client, s, [{"product_id": str(seeded.products["water"].id), "quantity": 1}])
    assert r.status_code == 409
    assert r.json()["error"]["details"] == {"reason": "closed_for_showtime"}


async def test_session_expires_after_showtime(client, seeded, clock):
    s = await start(client)
    clock.now = seeded.showtime.ends_at + timedelta(minutes=16)  # grace period is 15 min
    r = await client.get(f"{API}/session", headers=auth(s))
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "session_expired"


async def test_paused_auditorium(client, seeded):
    s = await start(client)
    async with SessionLocal() as db:
        await db.execute(update(Auditorium).values(ordering_paused=True))
        await db.commit()
    r = await place(client, s, [{"product_id": str(seeded.products["water"].id), "quantity": 1}])
    assert r.status_code == 409
    assert r.json()["error"]["details"]["reason"] == "ordering_paused"


# ---------- menu ----------


async def test_menu(client, seeded: SeedResult):
    r = await client.get(f"{API}/cinemas/{seeded.cinema.id}/menu")
    assert r.status_code == 200
    menu = r.json()
    assert [c["name"] for c in menu["categories"]] == ["Popcorn", "Drinks", "Snacks", "Combos"]
    popcorn = menu["categories"][0]["products"][0]
    assert popcorn["name"] == "Sweet Popcorn"
    assert popcorn["price_cents"] == 450  # "from" price
    assert [v["name"] for v in popcorn["variants"]] == ["Small", "Medium", "Large"]
    snacks = {p["name"]: p for p in menu["categories"][2]["products"]}
    assert snacks["Hot Dog"]["is_available"] is False
    assert snacks["M&M's Peanut"]["allergens"] == ["peanuts", "milk", "soybeans"]


async def test_menu_unknown_cinema(client, seeded):
    r = await client.get(f"{API}/cinemas/{uuid.uuid4()}/menu")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "cinema_not_found"


# ---------- orders ----------


async def test_create_order_computes_totals(client, seeded: SeedResult):
    s = await start(client)
    popcorn = seeded.products["popcorn_sweet"]
    cola = seeded.products["cola"]
    r = await place(
        client, s,
        [
            {"product_id": str(popcorn.id), "variant_id": variant_id(popcorn, "Large"), "quantity": 2},
            {"product_id": str(cola.id), "variant_id": variant_id(cola, "0.5 l"), "quantity": 1},
            # Same line again: merged into the first.
            {"product_id": str(popcorn.id), "variant_id": variant_id(popcorn, "Large"), "quantity": 1},
        ],
        tip=100, notes="  No ice please  ",
    )  # fmt: skip
    assert r.status_code == 201, r.text
    body = r.json()
    order = body["order"]
    assert order["status"] == "pending_payment"
    assert len(order["code"]) == 5
    assert order["seat_label"] == "B12"
    assert order["auditorium_name"] == "Screen 2"
    assert order["notes"] == "No ice please"
    assert len(order["items"]) == 2
    assert order["subtotal_cents"] == 3 * 650 + 350
    assert order["tip_cents"] == 100
    assert order["total_cents"] == 3 * 650 + 350 + 100
    assert order["vat_cents"] == included_vat_cents(1950, 700) + included_vat_cents(350, 1900)
    assert [h["status"] for h in order["history"]] == ["pending_payment"]
    assert body["payment"]["provider"] == "dev"
    assert body["status_url"].endswith(f"/o/{order['id']}?token={body['access_token']}")


async def test_client_cannot_send_prices(client, seeded):
    s = await start(client)
    r = await place(client, s, [{"product_id": str(seeded.products["water"].id), "quantity": 1, "price_cents": 1}])
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"


async def test_order_requires_session(client, seeded):
    r = await client.post(
        f"{API}/orders",
        json={"items": [{"product_id": str(seeded.products["water"].id), "quantity": 1}]},
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "session_required"


async def test_order_requires_idempotency_key(client, seeded):
    s = await start(client)
    r = await client.post(
        f"{API}/orders",
        json={"items": [{"product_id": str(seeded.products["water"].id), "quantity": 1}]},
        headers=auth(s),
    )
    assert r.status_code == 422


async def test_variant_required(client, seeded):
    s = await start(client)
    r = await place(client, s, [{"product_id": str(seeded.products["popcorn_sweet"].id), "quantity": 1}])
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "variant_required"


async def test_variant_from_other_product_rejected(client, seeded):
    s = await start(client)
    popcorn, cola = seeded.products["popcorn_sweet"], seeded.products["cola"]
    r = await place(
        client, s, [{"product_id": str(popcorn.id), "variant_id": variant_id(cola, "0.5 l"), "quantity": 1}]
    )
    assert r.json()["error"]["code"] == "variant_invalid"


async def test_sold_out_product(client, seeded):
    s = await start(client)
    r = await place(client, s, [{"product_id": str(seeded.products["hotdog"].id), "quantity": 1}])
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "product_unavailable"


async def test_product_sold_out_after_menu_loaded(client, seeded):
    s = await start(client)
    water = seeded.products["water"]
    async with SessionLocal() as db:
        await db.execute(update(Product).where(Product.id == water.id).values(is_available=False))
        await db.commit()
    r = await place(client, s, [{"product_id": str(water.id), "quantity": 1}])
    assert r.json()["error"]["code"] == "product_unavailable"
    assert r.json()["error"]["details"]["product_id"] == str(water.id)


async def test_unknown_product(client, seeded):
    s = await start(client)
    r = await place(client, s, [{"product_id": str(uuid.uuid4()), "quantity": 1}])
    assert r.json()["error"]["code"] == "product_not_found"


async def test_merged_quantity_limit(client, seeded):
    s = await start(client)
    pid = str(seeded.products["water"].id)
    r = await place(client, s, [{"product_id": pid, "quantity": 15}, {"product_id": pid, "quantity": 10}])
    assert r.json()["error"]["code"] == "quantity_too_high"


async def test_idempotent_retry_returns_same_order(client, seeded):
    s = await start(client)
    items = [{"product_id": str(seeded.products["water"].id), "quantity": 1}]
    key = str(uuid.uuid4())
    first = await place(client, s, items, key=key)
    second = await place(client, s, items, key=key)
    assert first.status_code == 201
    assert second.status_code == 200
    assert first.json()["order"]["id"] == second.json()["order"]["id"]
    assert first.json()["access_token"] == second.json()["access_token"]


# ---------- order status ----------


async def test_get_order_needs_token(client, seeded):
    s = await start(client)
    created = (await place(client, s, [{"product_id": str(seeded.products["water"].id), "quantity": 1}])).json()
    oid = created["order"]["id"]

    assert (await client.get(f"{API}/orders/{oid}")).status_code == 404
    assert (await client.get(f"{API}/orders/{oid}", headers={"X-Order-Token": "wrong"})).status_code == 404
    r = await client.get(f"{API}/orders/{oid}", headers={"X-Order-Token": created["access_token"]})
    assert r.status_code == 200
    r = await client.get(f"{API}/orders/{oid}", params={"token": created["access_token"]})
    assert r.status_code == 200


async def test_status_lifecycle(client, seeded):
    s = await start(client)
    created = (await place(client, s, [{"product_id": str(seeded.products["water"].id), "quantity": 1}])).json()
    oid = created["order"]["id"]

    r = await client.post(f"{API}/dev/orders/{oid}/simulate-payment")
    assert r.json()["status"] == "paid"
    assert r.json()["paid_at"] is not None

    # Can't skip from paid to delivered.
    r = await client.post(f"{API}/dev/orders/{oid}/status", json={"status": "delivered"})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "invalid_status_transition"

    for st in ("preparing", "ready", "delivering", "delivered"):
        r = await client.post(f"{API}/dev/orders/{oid}/status", json={"status": st})
        assert r.status_code == 200, r.text

    r = await client.get(f"{API}/orders/{oid}", headers={"X-Order-Token": created["access_token"]})
    assert [h["status"] for h in r.json()["history"]] == [
        "pending_payment", "paid", "preparing", "ready", "delivering", "delivered",
    ]  # fmt: skip


async def test_status_change_is_published(client, seeded):
    from app.services.events import broker, order_channel

    s = await start(client)
    created = (await place(client, s, [{"product_id": str(seeded.products["water"].id), "quantity": 1}])).json()
    oid = uuid.UUID(created["order"]["id"])
    async with broker.subscribe(order_channel(oid)) as queue:
        await client.post(f"{API}/dev/orders/{oid}/simulate-payment")
        event = queue.get_nowait()
    assert event["status"] == "paid"
    assert broker.subscriber_count(order_channel(oid)) == 0


# ---------- issues ----------


async def test_report_issue_and_limit(client, seeded):
    s = await start(client)
    created = (await place(client, s, [{"product_id": str(seeded.products["water"].id), "quantity": 1}])).json()
    oid, headers = created["order"]["id"], {"X-Order-Token": created["access_token"]}

    for _ in range(3):
        r = await client.post(
            f"{API}/orders/{oid}/issues", json={"kind": "missing_item", "description": "No water"}, headers=headers
        )
        assert r.status_code == 201
        assert r.json()["status"] == "open"
    r = await client.post(f"{API}/orders/{oid}/issues", json={"kind": "other"}, headers=headers)
    assert r.status_code == 429


async def test_issue_needs_token(client, seeded):
    s = await start(client)
    created = (await place(client, s, [{"product_id": str(seeded.products["water"].id), "quantity": 1}])).json()
    r = await client.post(f"{API}/orders/{created['order']['id']}/issues", json={"kind": "other"})
    assert r.status_code == 404


# ---------- pricing ----------


def test_included_vat():
    assert included_vat_cents(107, 700) == 7
    assert included_vat_cents(119, 1900) == 19
    assert included_vat_cents(650, 700) == 43  # 42.52 -> 43
    assert included_vat_cents(500, 0) == 0
