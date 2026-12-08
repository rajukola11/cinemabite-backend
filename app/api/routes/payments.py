from fastapi import APIRouter, Header, Request

from app.api.deps import DbSession, Now
from app.schemas.common import error_responses
from app.services import payments

router = APIRouter(prefix="/payments", tags=["payments"])


@router.post("/stripe/webhook", responses=error_responses(400))
async def stripe_webhook(
    request: Request,
    db: DbSession,
    now: Now,
    stripe_signature: str | None = Header(default=None, alias="Stripe-Signature"),
) -> dict[str, str]:
    """Called by Stripe, not by the app. The signature is checked against STRIPE_WEBHOOK_SECRET
    on the raw body. Handles payment_intent.succeeded / payment_failed and refund updates."""
    result = await payments.handle_stripe_webhook(db, await request.body(), stripe_signature, now)
    return {"result": result}
