from fastapi import APIRouter, Request

from app.api.deps import CurrentSession, DbSession, Now
from app.core.ratelimit import client_ip, limit
from app.schemas.common import error_responses
from app.schemas.sessions import (
    AuditoriumOut,
    CinemaOut,
    CreateSessionRequest,
    CreateSessionResponse,
    OrderingStatusOut,
    SeatOut,
    SessionOut,
    ShowtimeOut,
)
from app.services import sessions as session_service
from app.services.sessions import SessionContext

router = APIRouter(tags=["session"])


def _session_out(ctx: SessionContext) -> dict:
    o = ctx.ordering
    return {
        "cinema": CinemaOut.model_validate(ctx.cinema),
        "auditorium": AuditoriumOut.model_validate(ctx.auditorium),
        "seat": SeatOut.model_validate(ctx.seat),
        "showtime": ShowtimeOut.model_validate(ctx.showtime) if ctx.showtime else None,
        "ordering": OrderingStatusOut(
            open=o.open, reason=o.reason, opens_at=o.opens_at, closes_at=o.closes_at, delivery_mode=o.delivery_mode
        ),
        "expires_at": ctx.session.expires_at if ctx.session else None,
    }


@router.post("/sessions", response_model=CreateSessionResponse, responses=error_responses(404, 422, 429))
async def create_session(
    body: CreateSessionRequest, request: Request, db: DbSession, now: Now
) -> CreateSessionResponse:
    """Called by the QR landing page. Resolves cinema, screen and seat from the QR token
    and, if a screening's ordering window has started, returns a session token.

    `ordering.open` false + `ordering.reason` tells the page what to show:
    `no_showtime`, `not_open_yet` (see `opens_at`), `closed_for_showtime`,
    `ordering_disabled`, `ordering_paused`.
    """
    # Generous: a whole family on one cinema Wi-Fi shares an address.
    await limit(f"sessions:{client_ip(request)}", max_hits=60, window=60)
    ctx, token = await session_service.start_session(db, body.qr_token, now)
    return CreateSessionResponse(**_session_out(ctx), session_token=token)


@router.get("/session", response_model=SessionOut, responses=error_responses(401))
async def get_session(ctx: CurrentSession) -> SessionOut:
    """Re-check ordering state, e.g. when the tab comes back to the foreground."""
    return SessionOut(**_session_out(ctx))
