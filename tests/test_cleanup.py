from datetime import timedelta

import stripe
from sqlalchemy import text

from app.core.clock import utcnow
from app.db.session import SessionLocal
from app.services import cleanup
from tests.test_payments import API, place_order, succeeded, webhook


async def sweep(now):
    async with SessionLocal() as db:
        return await cleanup.cancel_unpaid_orders(db, now)


async def status_of(client, created) -> dict:
    r = await client.get(f"{API}/orders/{created['order']['id']}", headers={"X-Order-Token": created["access_token"]})
    return r.json()


async def test_unpaid_order_cancelled_after_30_minutes(client, seeded):
    old = (await place_order(client, seeded)).json()
    assert await sweep(utcnow() + timedelta(minutes=29)) == 0
    assert await sweep(utcnow() + timedelta(minutes=31)) == 1
    o = await status_of(client, old)
    assert o["status"] == "cancelled"
    assert [h["status"] for h in o["history"]] == ["pending_payment", "cancelled"]


async def test_paid_orders_are_never_swept(client, seeded):
    created = (await place_order(client, seeded)).json()
    await client.post(f"{API}/dev/orders/{created['order']['id']}/simulate-payment")
    assert await sweep(utcnow() + timedelta(hours=5)) == 0
    assert (await status_of(client, created))["status"] == "paid"


async def test_stripe_intent_cancelled_first(client, seeded, fake_stripe):
    created = (await place_order(client, seeded)).json()
    assert await sweep(utcnow() + timedelta(minutes=31)) == 1
    assert ("pi.cancel", {"id": "pi_123"}, None) in fake_stripe.calls
    assert (await status_of(client, created))["status"] == "cancelled"


async def test_intent_already_succeeded_is_left_for_webhook(client, seeded, fake_stripe):
    created = (await place_order(client, seeded)).json()
    fake_stripe.cancel_error = stripe.InvalidRequestError(
        "You cannot cancel this PaymentIntent because it has a status of succeeded.",
        param=None,
        code="payment_intent_unexpected_state",
    )
    assert await sweep(utcnow() + timedelta(minutes=31)) == 0
    assert (await status_of(client, created))["status"] == "pending_payment"
    # The webhook then arrives and marks it paid normally.
    assert (await webhook(client, succeeded())).json() == {"result": "paid"}


async def test_stripe_down_retries_next_sweep(client, seeded, fake_stripe):
    created = (await place_order(client, seeded)).json()
    fake_stripe.cancel_error = stripe.APIConnectionError("down")
    assert await sweep(utcnow() + timedelta(minutes=31)) == 0
    assert (await status_of(client, created))["status"] == "pending_payment"


async def test_late_payment_on_cancelled_order_is_refunded(client, seeded, fake_stripe):
    created = (await place_order(client, seeded)).json()
    await sweep(utcnow() + timedelta(minutes=31))
    r = await webhook(client, succeeded())
    assert r.json() == {"result": "refunded_late_payment"}
    o = await status_of(client, created)
    assert o["status"] == "cancelled"
    assert o["refund_status"] == "succeeded"
    assert fake_stripe.names()[-1] == "refund.create"


async def test_simulate_payment_refused_for_stripe_orders(client, seeded, fake_stripe):
    created = (await place_order(client, seeded)).json()
    r = await client.post(f"{API}/dev/orders/{created['order']['id']}/simulate-payment")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "use_stripe"


async def test_sweep_lock_allows_one_runner():
    async with cleanup.engine.connect() as other:
        assert await other.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": cleanup.SWEEP_LOCK_ID})
        try:
            assert await cleanup.sweep_once() == 0  # someone else holds it: skip
        finally:
            await other.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": cleanup.SWEEP_LOCK_ID})
