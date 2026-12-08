"""Stripe integration, tested without network access:
- outgoing calls go to a fake client that records them;
- incoming webhooks are signed exactly like Stripe signs them, so signature checks are real."""

import json
import time
import uuid
from types import SimpleNamespace

import pytest
import stripe

from app.core.config import Settings, settings
from app.models.enums import StaffRole
from app.seed import DEMO_STAFF, DEMO_STAFF_PASSWORD, SeedResult, qr_token
from app.services import payments

API = "/api/v1"
WHSEC = "whsec_test_secret"


class FakeStripe:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict, dict | None]] = []
        self.fail_create = False
        self.fail_refund = False
        self.refund_status = "succeeded"
        outer = self

        class Intents:
            async def create_async(self, params, options=None):
                outer.calls.append(("pi.create", params, options))
                if outer.fail_create:
                    raise stripe.APIConnectionError("network down")
                return SimpleNamespace(id="pi_123", client_secret="pi_123_secret_abc")

            async def retrieve_async(self, intent_id, options=None):
                outer.calls.append(("pi.retrieve", {"id": intent_id}, options))
                return SimpleNamespace(id=intent_id, client_secret=f"{intent_id}_secret_abc")

        class Refunds:
            async def create_async(self, params, options=None):
                outer.calls.append(("refund.create", params, options))
                if outer.fail_refund:
                    raise stripe.InvalidRequestError("charge already refunded", param=None)
                return SimpleNamespace(id="re_1", status=outer.refund_status)

        self.v1 = SimpleNamespace(payment_intents=Intents(), refunds=Refunds())

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]


@pytest.fixture
def fake_stripe(monkeypatch) -> FakeStripe:
    fake = FakeStripe()
    monkeypatch.setattr(payments, "stripe_client", lambda: fake)
    monkeypatch.setattr(settings, "payment_provider", "stripe")
    monkeypatch.setattr(settings, "stripe_publishable_key", "pk_test_abc")
    monkeypatch.setattr(settings, "stripe_webhook_secret", WHSEC)
    return fake


def signed(event: dict, secret: str = WHSEC) -> tuple[bytes, str]:
    payload = json.dumps(event)
    ts = int(time.time())
    sig = stripe.WebhookSignature._compute_signature(f"{ts}.{payload}", secret)
    return payload.encode(), f"t={ts},v1={sig}"


def event(kind: str, obj: dict) -> dict:
    return {"id": f"evt_{uuid.uuid4().hex[:8]}", "object": "event", "type": kind, "data": {"object": obj}}


async def webhook(client, evt: dict, secret: str = WHSEC):
    body, sig = signed(evt, secret)
    return await client.post(
        f"{API}/payments/stripe/webhook",
        content=body,
        headers={"Stripe-Signature": sig, "Content-Type": "application/json"},
    )


async def place_order(client, seeded: SeedResult, key: str | None = None, session: dict | None = None):
    s = session or (await client.post(f"{API}/sessions", json={"qr_token": qr_token(2, "B12")})).json()
    r = await client.post(
        f"{API}/orders",
        json={"items": [{"product_id": str(seeded.products["water"].id), "quantity": 2}], "tip_cents": 100},
        headers={"Authorization": f"Bearer {s['session_token']}", "Idempotency-Key": key or str(uuid.uuid4())},
    )
    return r


async def get_order(client, created: dict) -> dict:
    r = await client.get(f"{API}/orders/{created['order']['id']}", headers={"X-Order-Token": created["access_token"]})
    return r.json()


def succeeded(amount: int = 600, currency: str = "eur", intent: str = "pi_123") -> dict:
    return event(
        "payment_intent.succeeded",
        {"id": intent, "object": "payment_intent", "amount_received": amount, "currency": currency},
    )


# ---------- creating the payment ----------


async def test_dev_provider_is_default(client, seeded):
    created = (await place_order(client, seeded)).json()
    assert created["payment"] == {
        "provider": "dev",
        "client_secret": None,
        "publishable_key": None,
        "amount_cents": 600,
        "currency": "EUR",
    }
    assert created["order"]["payment_provider"] == "dev"


async def test_stripe_payment_intent_created_once(client, seeded, fake_stripe: FakeStripe):
    r = await place_order(client, seeded)
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["payment"]["provider"] == "stripe"
    assert created["payment"]["client_secret"] == "pi_123_secret_abc"
    assert created["payment"]["publishable_key"] == "pk_test_abc"

    name, params, options = fake_stripe.calls[0]
    assert name == "pi.create"
    assert params["amount"] == 600  # 2 × 2,50 € + 1 € tip, computed by the server
    assert params["currency"] == "eur"
    assert params["metadata"]["order_id"] == created["order"]["id"]
    assert options == {"idempotency_key": f"order-{created['order']['id']}"}

    # The pay page asks again (reload): same intent, no second one.
    r = await client.post(
        f"{API}/orders/{created['order']['id']}/payment", headers={"X-Order-Token": created["access_token"]}
    )
    assert r.json()["client_secret"] == "pi_123_secret_abc"
    assert fake_stripe.names() == ["pi.create", "pi.retrieve"]


async def test_stripe_down_then_retry(client, seeded, fake_stripe: FakeStripe):
    fake_stripe.fail_create = True
    key = str(uuid.uuid4())
    session = (await client.post(f"{API}/sessions", json={"qr_token": qr_token(2, "B12")})).json()
    r = await place_order(client, seeded, key, session)
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "payment_unavailable"

    fake_stripe.fail_create = False
    r = await place_order(client, seeded, key, session)  # same key + session: same order, now with a payment
    assert r.status_code == 200
    assert r.json()["payment"]["client_secret"] == "pi_123_secret_abc"


async def test_payment_endpoint_needs_order_token(client, seeded, fake_stripe):
    created = (await place_order(client, seeded)).json()
    r = await client.post(f"{API}/orders/{created['order']['id']}/payment", headers={"X-Order-Token": "nope"})
    assert r.status_code == 404


# ---------- webhook ----------


async def test_webhook_rejects_bad_signature(client, seeded, fake_stripe):
    (await place_order(client, seeded)).json()
    r = await webhook(client, succeeded(), secret="whsec_wrong")
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_signature"
    r = await client.post(f"{API}/payments/stripe/webhook", content=b"{}")
    assert r.status_code == 400


async def test_webhook_marks_paid_once(client, seeded, fake_stripe):
    created = (await place_order(client, seeded)).json()
    r = await webhook(client, succeeded())
    assert r.json() == {"result": "paid"}
    order = await get_order(client, created)
    assert order["status"] == "paid"
    assert order["paid_at"] is not None

    # Stripe retries events: the second delivery changes nothing.
    r = await webhook(client, succeeded())
    assert r.json() == {"result": "ignored:already_handled"}
    assert [h["status"] for h in (await get_order(client, created))["history"]] == ["pending_payment", "paid"]


async def test_webhook_amount_mismatch_is_not_paid(client, seeded, fake_stripe):
    created = (await place_order(client, seeded)).json()
    assert (await webhook(client, succeeded(amount=1))).json() == {"result": "ignored:amount_mismatch"}
    assert (await webhook(client, succeeded(currency="usd"))).json() == {"result": "ignored:amount_mismatch"}
    assert (await get_order(client, created))["status"] == "pending_payment"


async def test_webhook_failed_then_retry_succeeds(client, seeded, fake_stripe):
    created = (await place_order(client, seeded)).json()
    r = await webhook(client, event("payment_intent.payment_failed", {"id": "pi_123", "object": "payment_intent"}))
    assert r.json() == {"result": "payment_failed"}
    assert (await get_order(client, created))["status"] == "payment_failed"

    # The guest tries another card on the same PaymentIntent.
    r = await client.post(
        f"{API}/orders/{created['order']['id']}/payment", headers={"X-Order-Token": created["access_token"]}
    )
    assert r.json()["client_secret"] == "pi_123_secret_abc"
    assert (await webhook(client, succeeded())).json() == {"result": "paid"}
    assert (await get_order(client, created))["status"] == "paid"


async def test_webhook_ignores_unknown_and_other_events(client, seeded, fake_stripe):
    assert (await webhook(client, succeeded(intent="pi_other"))).json() == {"result": "ignored:unknown_intent"}
    assert (await webhook(client, event("customer.created", {"id": "cus_1"}))).json() == {
        "result": "ignored:customer.created"
    }


async def test_paid_order_has_no_client_secret(client, seeded, fake_stripe):
    created = (await place_order(client, seeded)).json()
    await webhook(client, succeeded())
    r = await client.post(
        f"{API}/orders/{created['order']['id']}/payment", headers={"X-Order-Token": created["access_token"]}
    )
    assert r.json()["client_secret"] is None


# ---------- refunds ----------


async def kitchen(client) -> dict:
    r = await client.post(
        f"{API}/staff/auth/login",
        json={"email": DEMO_STAFF[StaffRole.KITCHEN][0], "password": DEMO_STAFF_PASSWORD},
    )
    return {"Authorization": f"Bearer {r.json()['token']}"}


async def cancel(client, headers, order_id):
    return await client.post(
        f"{API}/staff/orders/{order_id}/status",
        json={"status": "cancelled", "expected_status": "paid", "cancel_reason": "Sold out"},
        headers=headers,
    )


async def test_cancel_paid_order_refunds(client, seeded, fake_stripe: FakeStripe):
    fake_stripe.refund_status = "pending"
    created = (await place_order(client, seeded)).json()
    await webhook(client, succeeded())
    r = await cancel(client, await kitchen(client), created["order"]["id"])
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "cancelled"
    assert r.json()["refund_status"] == "pending"

    name, params, options = fake_stripe.calls[-1]
    assert name == "refund.create"
    assert params["payment_intent"] == "pi_123"
    assert options == {"idempotency_key": f"refund-{created['order']['id']}"}

    # Stripe later confirms the refund.
    r = await webhook(
        client,
        event("refund.updated", {"id": "re_1", "object": "refund", "status": "succeeded", "payment_intent": "pi_123"}),
    )
    assert r.json() == {"result": "refund:succeeded"}
    assert (await get_order(client, created))["refund_status"] == "succeeded"


async def test_refund_failure_keeps_order_cancelled(client, seeded, fake_stripe: FakeStripe):
    fake_stripe.fail_refund = True
    created = (await place_order(client, seeded)).json()
    await webhook(client, succeeded())
    r = await cancel(client, await kitchen(client), created["order"]["id"])
    assert r.json()["status"] == "cancelled"
    assert r.json()["refund_status"] == "failed"  # staff refund by hand in the Stripe dashboard


async def test_dev_provider_cancel_marks_refunded(client, seeded):
    created = (await place_order(client, seeded)).json()
    await client.post(f"{API}/dev/orders/{created['order']['id']}/simulate-payment")
    r = await cancel(client, await kitchen(client), created["order"]["id"])
    assert r.json()["refund_status"] == "succeeded"


# ---------- config ----------


def test_stripe_config_requires_keys():
    with pytest.raises(ValueError, match="STRIPE_SECRET_KEY"):
        Settings(_env_file=None, payment_provider="stripe")
    with pytest.raises(ValueError, match="PAYMENT_PROVIDER must be 'stripe' in prod"):
        Settings(_env_file=None, env="prod", secret_key="x" * 40, payment_provider="dev")
