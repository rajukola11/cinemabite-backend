"""Payment provider boundary.

PAYMENT_PROVIDER=dev     No money moves. The order stays pending_payment until
                         POST /api/v1/dev/orders/{id}/simulate-payment (dev/test only).
PAYMENT_PROVIDER=stripe  One Stripe PaymentIntent per order. The browser pays with the
                         Payment Element; Stripe's webhook marks the order paid.

The one rule: an order is never marked paid because the browser says so. Only a
verified webhook (or the dev simulator) does that, and only for the exact amount.
"""

import logging
from datetime import datetime
from functools import lru_cache

import stripe
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import AppError
from app.models import Order
from app.models.enums import OrderStatus
from app.schemas.orders import PaymentOut
from app.services import order_status

log = logging.getLogger(__name__)

# Stripe refund states we store on the order.
REFUND_STATES = {"pending", "requires_action", "succeeded", "failed", "canceled"}


@lru_cache
def stripe_client() -> stripe.StripeClient:
    """Async-capable client. Tests replace this function with a fake."""
    return stripe.StripeClient(settings.stripe_secret_key, http_client=stripe.HTTPXClient())


def _payment_out(order: Order, client_secret: str | None) -> PaymentOut:
    return PaymentOut(
        provider=order.payment_provider or settings.payment_provider,
        client_secret=client_secret,
        publishable_key=(settings.stripe_publishable_key or None) if order.payment_provider == "stripe" else None,
        amount_cents=order.total_cents,
        currency=order.currency,
    )


async def ensure_payment(db: AsyncSession, order: Order) -> PaymentOut:
    """Idempotent: creates the payment the first time, returns the same one after that
    (a retried POST /orders, a reload of the pay page)."""
    if order.payment_provider is None:
        order.payment_provider = settings.payment_provider
        await db.commit()

    if order.payment_provider != "stripe":
        return _payment_out(order, None)

    if order.status not in (OrderStatus.PENDING_PAYMENT, OrderStatus.PAYMENT_FAILED):
        # Already paid or cancelled: nothing to pay.
        return _payment_out(order, None)

    client = stripe_client()
    try:
        if order.payment_reference is None:
            intent = await client.v1.payment_intents.create_async(
                {
                    "amount": order.total_cents,
                    "currency": order.currency.lower(),
                    "automatic_payment_methods": {"enabled": True},
                    "description": f"CinemaBite order {order.public_code}",
                    "metadata": {
                        "order_id": str(order.id),
                        "order_code": order.public_code,
                        "cinema_id": str(order.cinema_id),
                    },
                },
                # Same order -> same PaymentIntent, even if two requests race.
                {"idempotency_key": f"order-{order.id}"},
            )
            order.payment_reference = intent.id
            await db.commit()
        else:
            intent = await client.v1.payment_intents.retrieve_async(order.payment_reference)
    except stripe.StripeError as exc:
        log.warning("Stripe PaymentIntent for order %s failed: %s", order.id, exc)
        raise AppError(502, "payment_unavailable", "Payment is not available right now. Please try again.") from None
    return _payment_out(order, intent.client_secret)


# ---------- webhook ----------


async def handle_stripe_webhook(db: AsyncSession, payload: bytes, signature: str | None, now: datetime) -> str:
    """Verify and apply one Stripe event. Returns what happened (for logs and tests).
    Safe to receive the same event twice: Stripe retries, and transitions are checked."""
    try:
        event = stripe.Webhook.construct_event(payload, signature, settings.stripe_webhook_secret)
    except (ValueError, stripe.SignatureVerificationError):
        raise AppError(400, "invalid_signature", "Invalid webhook signature.") from None

    # Plain dicts: stripe>=12 objects don't support dict methods like .get().
    data = event.to_dict()
    kind = data["type"]
    obj = data["data"]["object"]

    if kind in ("payment_intent.succeeded", "payment_intent.payment_failed"):
        order = await _order_for_intent(db, obj["id"])
        if order is None:
            return "ignored:unknown_intent"
        if kind == "payment_intent.payment_failed":
            if order.status is OrderStatus.PENDING_PAYMENT:
                await order_status.change_status(db, order, OrderStatus.PAYMENT_FAILED, now)
                return "payment_failed"
            return "ignored:not_pending"

        # Succeeded: only accept the exact amount and currency of this order.
        if obj.get("amount_received") != order.total_cents or obj.get("currency") != order.currency.lower():
            log.error(
                "Amount mismatch for order %s: got %s %s, expected %s %s",
                order.id, obj.get("amount_received"), obj.get("currency"), order.total_cents, order.currency,
            )  # fmt: skip
            return "ignored:amount_mismatch"
        if order.status in (OrderStatus.PENDING_PAYMENT, OrderStatus.PAYMENT_FAILED):
            await order_status.change_status(db, order, OrderStatus.PAID, now)
            return "paid"
        if order.status is OrderStatus.CANCELLED and order.paid_at is None:
            # Money arrived after the order was cancelled (e.g. unpaid timeout): give it back.
            order.paid_at = now
            await db.commit()
            await refund_if_paid(db, order, now)
            return "refunded_late_payment"
        return "ignored:already_handled"

    if kind in ("refund.created", "refund.updated", "refund.failed"):
        order = await _order_for_refund(db, obj)
        if order is None:
            return "ignored:unknown_refund"
        status = obj.get("status")
        if status in REFUND_STATES and order.refund_status != status:
            order.refund_status = status
            if status == "succeeded":
                order.refunded_at = now
            await db.commit()
            await order_status.publish_order_changed(order)
        return f"refund:{status}"

    return f"ignored:{kind}"


async def _order_for_intent(db: AsyncSession, intent_id: str) -> Order | None:
    return (await db.execute(select(Order).where(Order.payment_reference == intent_id))).scalar_one_or_none()


async def _order_for_refund(db: AsyncSession, refund: dict) -> Order | None:
    order = (await db.execute(select(Order).where(Order.refund_reference == refund["id"]))).scalar_one_or_none()
    if order is None and refund.get("payment_intent"):
        order = await _order_for_intent(db, refund["payment_intent"])
    return order


# ---------- refunds ----------


async def refund_if_paid(db: AsyncSession, order: Order, now: datetime) -> None:
    """Called after a paid order is cancelled. Never raises: the order stays cancelled,
    and refund_status tells staff whether they need to refund by hand."""
    if order.paid_at is None or order.refund_status in ("pending", "succeeded"):
        return

    if order.payment_provider != "stripe":
        # Dev provider: no real money, mark it refunded so the flow can be tested.
        order.refund_status = "succeeded"
        order.refunded_at = now
        await db.commit()
        await order_status.publish_order_changed(order)
        return

    try:
        refund = await stripe_client().v1.refunds.create_async(
            {"payment_intent": order.payment_reference, "metadata": {"order_id": str(order.id)}},
            {"idempotency_key": f"refund-{order.id}"},
        )
        order.refund_reference = refund.id
        order.refund_status = refund.status if refund.status in REFUND_STATES else "pending"
        if order.refund_status == "succeeded":
            order.refunded_at = now
    except stripe.StripeError as exc:
        log.error("Refund for order %s failed: %s", order.id, exc)
        order.refund_status = "failed"
    await db.commit()
    await order_status.publish_order_changed(order)
