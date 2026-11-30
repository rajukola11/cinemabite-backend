"""Payment provider boundary.

Today: a "dev" provider. The order stays pending_payment until
POST /api/v1/dev/orders/{id}/simulate-payment is called (dev/test only).

Stripe (next step), keeping the same shape:
  1. ensure_payment(): if the order has no payment_reference yet,
     stripe.PaymentIntent.create(amount=order.total_cents, currency="eur",
     automatic_payment_methods={"enabled": True}, metadata={"order_id": str(order.id)},
     idempotency_key=str(order.id)); store intent.id in order.payment_reference;
     otherwise retrieve the existing intent. Return its client_secret.
  2. POST /api/v1/payments/stripe/webhook: verify the signature, then on
     payment_intent.succeeded call order_status.change_status(order, PAID).
  Never mark an order paid because the browser says so; only the webhook decides.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Order
from app.schemas.orders import PaymentOut


async def ensure_payment(db: AsyncSession, order: Order) -> PaymentOut:
    """Idempotent: safe to call again when POST /orders is retried."""
    if order.payment_provider is None:
        order.payment_provider = "dev"
        await db.commit()
    return PaymentOut(provider=order.payment_provider, client_secret=None)
