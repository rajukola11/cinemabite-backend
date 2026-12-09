"""Cancels orders nobody paid for.

Every minute, one API worker (Postgres advisory lock, so only one at a time) cancels
orders still unpaid after UNPAID_ORDER_TTL_MINUTES. For Stripe orders it cancels the
PaymentIntent first, so a forgotten pay page can't charge the guest later.

If Stripe says the payment already went through (the guest paid in the last second),
the order is left alone: the webhook will mark it paid. And if money still arrives for
an order that's already cancelled, the webhook refunds it (see payments.py).
"""

import asyncio
import logging
from datetime import datetime, timedelta

import stripe
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import utcnow
from app.core.config import settings
from app.db.session import SessionLocal, engine
from app.models import Order
from app.models.enums import OrderStatus
from app.services import order_status, payments

log = logging.getLogger(__name__)

SWEEP_LOCK_ID = 727_001  # any constant; identifies this job's advisory lock
SWEEP_EVERY_SECONDS = 60
UNPAID = (OrderStatus.PENDING_PAYMENT, OrderStatus.PAYMENT_FAILED)
REASON = "Not paid in time"


async def cancel_unpaid_orders(db: AsyncSession, now: datetime, batch: int = 100) -> int:
    cutoff = now - timedelta(minutes=settings.unpaid_order_ttl_minutes)
    stmt = (
        select(Order).where(Order.status.in_(UNPAID), Order.created_at < cutoff).order_by(Order.created_at).limit(batch)
    )
    cancelled = 0
    for order in (await db.execute(stmt)).scalars().all():
        if order.payment_provider == "stripe" and order.payment_reference:
            try:
                await payments.stripe_client().v1.payment_intents.cancel_async(order.payment_reference)
            except stripe.InvalidRequestError as exc:
                if getattr(exc, "code", None) == "payment_intent_unexpected_state":
                    # Already succeeded or processing: the webhook decides. Don't cancel the order.
                    log.info("Order %s: PaymentIntent no longer cancellable, leaving it", order.id)
                    continue
                log.warning("Order %s: PaymentIntent cancel failed (%s); cancelling order anyway", order.id, exc)
            except stripe.StripeError as exc:
                log.warning("Order %s: Stripe unreachable (%s); will retry next sweep", order.id, exc)
                continue
        await order_status.change_status(db, order, OrderStatus.CANCELLED, now, cancel_reason=REASON)
        cancelled += 1
    return cancelled


async def sweep_once() -> int:
    """One run, if no other worker is running it right now."""
    async with engine.connect() as lock_conn:
        if not await lock_conn.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": SWEEP_LOCK_ID}):
            return 0
        try:
            async with SessionLocal() as db:
                n = await cancel_unpaid_orders(db, utcnow())
            if n:
                log.info("Cancelled %d unpaid order(s)", n)
            return n
        finally:
            await lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": SWEEP_LOCK_ID})
            await lock_conn.commit()


async def run_forever() -> None:
    while True:
        try:
            await sweep_once()
        except Exception:
            log.exception("Unpaid-order sweep failed; retrying in %ss", SWEEP_EVERY_SECONDS)
        await asyncio.sleep(SWEEP_EVERY_SECONDS)
