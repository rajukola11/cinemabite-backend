import uuid

import httpx
import pytest

from app.core.passwords import hash_password
from app.core.ratelimit import login_limiter
from app.db.session import SessionLocal
from app.models import Cinema, StaffUser
from app.models.enums import StaffRole
from app.seed import DEMO_STAFF, DEMO_STAFF_PASSWORD, SeedResult, qr_token
from app.services.events import broker, cinema_channel

API = "/api/v1"


@pytest.fixture(autouse=True)
def _reset_limiter():
    login_limiter._failures.clear()


async def login(client: httpx.AsyncClient, role: StaffRole) -> dict[str, str]:
    email = DEMO_STAFF[role][0]
    r = await client.post(f"{API}/staff/auth/login", json={"email": email, "password": DEMO_STAFF_PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


async def paid_order(client: httpx.AsyncClient, seeded: SeedResult, seat: str = "B12") -> dict:
    s = (await client.post(f"{API}/sessions", json={"qr_token": qr_token(2, seat)})).json()
    r = await client.post(
        f"{API}/orders",
        json={"items": [{"product_id": str(seeded.products["water"].id), "quantity": 2}], "notes": "Ohne Eis"},
        headers={"Authorization": f"Bearer {s['session_token']}", "Idempotency-Key": str(uuid.uuid4())},
    )
    order = r.json()
    await client.post(f"{API}/dev/orders/{order['order']['id']}/simulate-payment")
    return order


async def move(client, headers, order_id, to, expected, **extra) -> httpx.Response:
    body = {"status": to, "expected_status": expected} | extra
    return await client.post(f"{API}/staff/orders/{order_id}/status", json=body, headers=headers)


# ---------- auth ----------


async def test_login_me_logout(client, seeded):
    headers = await login(client, StaffRole.KITCHEN)
    me = (await client.get(f"{API}/staff/me", headers=headers)).json()
    assert me["role"] == "kitchen"
    assert me["cinema"]["name"] == "Berlin Cinema"

    assert (await client.post(f"{API}/staff/auth/logout", headers=headers)).status_code == 204
    r = await client.get(f"{API}/staff/me", headers=headers)
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "staff_session_invalid"


async def test_login_is_case_insensitive(client, seeded):
    r = await client.post(
        f"{API}/staff/auth/login",
        json={"email": "  KITCHEN@demo.cinemabite.de ", "password": DEMO_STAFF_PASSWORD},
    )
    assert r.status_code == 200


async def test_wrong_password_and_unknown_email_look_the_same(client, seeded):
    a = await client.post(f"{API}/staff/auth/login", json={"email": DEMO_STAFF[StaffRole.KITCHEN][0], "password": "x"})
    b = await client.post(f"{API}/staff/auth/login", json={"email": "nobody@x.de", "password": "x"})
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json()


async def test_login_rate_limited(client, seeded):
    email = DEMO_STAFF[StaffRole.KITCHEN][0]
    for _ in range(10):
        await client.post(f"{API}/staff/auth/login", json={"email": email, "password": "wrong"})
    r = await client.post(f"{API}/staff/auth/login", json={"email": email, "password": DEMO_STAFF_PASSWORD})
    assert r.status_code == 429


async def test_inactive_staff_cannot_use_token(client, seeded: SeedResult):
    headers = await login(client, StaffRole.RUNNER)
    async with SessionLocal() as db:
        user = await db.get(StaffUser, seeded.staff[StaffRole.RUNNER].id)
        user.is_active = False
        await db.commit()
    assert (await client.get(f"{API}/staff/me", headers=headers)).status_code == 401


async def test_session_expires(client, seeded, clock):
    headers = await login(client, StaffRole.KITCHEN)
    clock.advance(hours=15)
    assert (await client.get(f"{API}/staff/me", headers=headers)).status_code == 401


async def test_staff_routes_require_login(client, seeded):
    assert (await client.get(f"{API}/staff/orders")).status_code == 401


# ---------- orders ----------


async def test_unpaid_orders_are_hidden(client, seeded):
    s = (await client.post(f"{API}/sessions", json={"qr_token": qr_token(2, "A1")})).json()
    await client.post(
        f"{API}/orders",
        json={"items": [{"product_id": str(seeded.products["water"].id), "quantity": 1}]},
        headers={"Authorization": f"Bearer {s['session_token']}", "Idempotency-Key": str(uuid.uuid4())},
    )
    headers = await login(client, StaffRole.KITCHEN)
    r = await client.get(f"{API}/staff/orders", headers=headers)
    assert r.json()["orders"] == []


async def test_order_card_content(client, seeded):
    created = await paid_order(client, seeded)
    headers = await login(client, StaffRole.KITCHEN)
    orders = (await client.get(f"{API}/staff/orders", headers=headers)).json()["orders"]
    assert len(orders) == 1
    o = orders[0]
    assert o["code"] == created["order"]["code"]
    assert o["status"] == "paid"
    assert o["auditorium_name"] == "Screen 2"
    assert (o["seat_label"], o["row_label"], o["seat_number"]) == ("B12", "B", 12)
    assert o["items"] == [{"product_name": "Still Water 0.5 l", "variant_name": None, "quantity": 2}]
    assert o["item_count"] == 2
    assert o["notes"] == "Ohne Eis"
    assert o["allowed_next"] == ["preparing", "cancelled"]


async def test_full_kitchen_and_runner_flow(client, seeded):
    created = await paid_order(client, seeded)
    oid = created["order"]["id"]
    kitchen = await login(client, StaffRole.KITCHEN)
    runner = await login(client, StaffRole.RUNNER)

    r = await move(client, kitchen, oid, "preparing", "paid")
    assert r.status_code == 200 and r.json()["status"] == "preparing"
    r = await move(client, kitchen, oid, "ready", "preparing")
    assert r.json()["allowed_next"] == []  # kitchen is done with it
    r = await move(client, runner, oid, "delivering", "ready")
    assert r.json()["allowed_next"] == ["delivered"]
    r = await move(client, runner, oid, "delivered", "delivering")
    assert r.status_code == 200

    # The customer sees every step, in order.
    r = await client.get(f"{API}/orders/{oid}", headers={"X-Order-Token": created["access_token"]})
    assert [h["status"] for h in r.json()["history"]] == [
        "pending_payment", "paid", "preparing", "ready", "delivering", "delivered",
    ]  # fmt: skip


async def test_roles_are_enforced(client, seeded):
    oid = (await paid_order(client, seeded))["order"]["id"]
    runner = await login(client, StaffRole.RUNNER)
    r = await move(client, runner, oid, "preparing", "paid")
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "action_not_allowed"

    kitchen = await login(client, StaffRole.KITCHEN)
    await move(client, kitchen, oid, "preparing", "paid")
    await move(client, kitchen, oid, "ready", "preparing")
    r = await move(client, kitchen, oid, "delivering", "ready")
    assert r.status_code == 403


async def test_staff_can_never_mark_paid(client, seeded):
    s = (await client.post(f"{API}/sessions", json={"qr_token": qr_token(2, "A2")})).json()
    created = (
        await client.post(
            f"{API}/orders",
            json={"items": [{"product_id": str(seeded.products["water"].id), "quantity": 1}]},
            headers={"Authorization": f"Bearer {s['session_token']}", "Idempotency-Key": str(uuid.uuid4())},
        )
    ).json()
    manager = await login(client, StaffRole.MANAGER)
    r = await move(client, manager, created["order"]["id"], "paid", "pending_payment")
    assert r.status_code == 404  # unpaid orders don't exist for staff


async def test_double_tap_conflict(client, seeded):
    oid = (await paid_order(client, seeded))["order"]["id"]
    a = await login(client, StaffRole.KITCHEN)
    b = await login(client, StaffRole.KITCHEN)
    assert (await move(client, a, oid, "preparing", "paid")).status_code == 200
    r = await move(client, b, oid, "preparing", "paid")
    assert r.status_code == 409
    assert r.json()["error"] == {
        "code": "status_conflict",
        "message": "This order was just updated by someone else.",
        "details": {"current": "preparing"},
    }


async def test_cancel_needs_reason_and_is_shown_to_customer(client, seeded):
    created = await paid_order(client, seeded)
    oid = created["order"]["id"]
    kitchen = await login(client, StaffRole.KITCHEN)
    r = await move(client, kitchen, oid, "cancelled", "paid")
    assert r.json()["error"]["code"] == "cancel_reason_required"
    r = await move(client, kitchen, oid, "cancelled", "paid", cancel_reason="Nachos sold out")
    assert r.json()["status"] == "cancelled"
    assert r.json()["cancel_reason"] == "Nachos sold out"

    customer = await client.get(f"{API}/orders/{oid}", headers={"X-Order-Token": created["access_token"]})
    assert customer.json()["status"] == "cancelled"


async def test_other_cinema_cannot_see_or_touch_orders(client, seeded):
    oid = (await paid_order(client, seeded))["order"]["id"]
    async with SessionLocal() as db:
        other = Cinema(name="Other", slug="other")
        db.add(other)
        await db.flush()
        db.add(
            StaffUser(
                cinema_id=other.id,
                email="m@other.de",
                name="M",
                role=StaffRole.MANAGER,
                password_hash=hash_password("other-password"),
            )
        )
        await db.commit()
    r = await client.post(f"{API}/staff/auth/login", json={"email": "m@other.de", "password": "other-password"})
    headers = {"Authorization": f"Bearer {r.json()['token']}"}
    assert (await client.get(f"{API}/staff/orders", headers=headers)).json()["orders"] == []
    assert (await move(client, headers, oid, "preparing", "paid")).status_code == 404


async def test_issue_appears_and_can_be_resolved(client, seeded):
    created = await paid_order(client, seeded)
    oid = created["order"]["id"]
    await client.post(
        f"{API}/orders/{oid}/issues",
        json={"kind": "missing_item", "description": "Only one water"},
        headers={"X-Order-Token": created["access_token"]},
    )
    manager = await login(client, StaffRole.MANAGER)
    o = (await client.get(f"{API}/staff/orders", headers=manager)).json()["orders"][0]
    assert [i["kind"] for i in o["open_issues"]] == ["missing_item"]

    r = await client.post(f"{API}/staff/issues/{o['open_issues'][0]['id']}/resolve", headers=manager)
    assert r.status_code == 200
    assert r.json()["open_issues"] == []


async def test_finished_orders_listed_only_when_recent(client, seeded, clock):
    oid = (await paid_order(client, seeded))["order"]["id"]
    manager = await login(client, StaffRole.MANAGER)
    await move(client, manager, oid, "cancelled", "paid", cancel_reason="test")
    r = await client.get(f"{API}/staff/orders", headers=manager)
    assert [o["status"] for o in r.json()["orders"]] == ["cancelled"]
    r = await client.get(f"{API}/staff/orders", params={"include_recent": "false"}, headers=manager)
    assert r.json()["orders"] == []


async def test_board_channel_gets_payment_and_status_events(client, seeded: SeedResult):
    channel = cinema_channel(seeded.cinema.id)
    async with broker.subscribe(channel) as queue:
        oid = (await paid_order(client, seeded))["order"]["id"]
        event = queue.get_nowait()
    assert event == {"type": "order", "order_id": oid, "status": "paid"}


async def test_delivered_order_with_open_issue_stays_on_board(client, seeded, clock):
    created = await paid_order(client, seeded)
    oid = created["order"]["id"]
    manager = await login(client, StaffRole.MANAGER)
    for to, expected in (("preparing", "paid"), ("ready", "preparing"), ("delivered", "ready")):
        await move(client, manager, oid, to, expected)
    await client.post(
        f"{API}/orders/{oid}/issues",
        json={"kind": "missing_item", "description": "Only one coke"},
        headers={"X-Order-Token": created["access_token"]},
    )
    clock.advance(hours=5)  # long past the 3-hour "recent" window
    manager = await login(client, StaffRole.MANAGER)
    r = await client.get(f"{API}/staff/orders", params={"include_recent": "false"}, headers=manager)
    orders = r.json()["orders"]
    assert [o["id"] for o in orders] == [oid]
    assert orders[0]["open_issues"][0]["description"] == "Only one coke"

    # Once resolved, it drops off.
    await client.post(f"{API}/staff/issues/{orders[0]['open_issues'][0]['id']}/resolve", headers=manager)
    r = await client.get(f"{API}/staff/orders", params={"include_recent": "false"}, headers=manager)
    assert r.json()["orders"] == []