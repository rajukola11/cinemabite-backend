import uuid
from datetime import datetime
from typing import Annotated

from fastapi import Depends, Header, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import utcnow
from app.core.errors import AppError
from app.core.security import verify_order_access_token
from app.db.session import get_db
from app.models import Order, StaffSession, StaffUser
from app.models.enums import StaffRole
from app.services import sessions as session_service
from app.services import staff_auth
from app.services.orders import load_order
from app.services.sessions import SessionContext

DbSession = Annotated[AsyncSession, Depends(get_db)]


def get_now() -> datetime:
    """A dependency, so tests can freeze time with app.dependency_overrides."""
    return utcnow()


Now = Annotated[datetime, Depends(get_now)]

_bearer = HTTPBearer(auto_error=False, description="Session token from POST /sessions")


async def get_session_context(
    db: DbSession,
    now: Now,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> SessionContext:
    if credentials is None:
        raise AppError(401, "session_required", "Please scan the QR code on your seat.")
    return await session_service.load_session(db, credentials.credentials, now)


CurrentSession = Annotated[SessionContext, Depends(get_session_context)]


async def get_authorized_order(
    order_id: uuid.UUID,
    db: DbSession,
    x_order_token: Annotated[str | None, Header(description="Order access token")] = None,
    token: Annotated[str | None, Query(description="Order access token (for links and EventSource)")] = None,
) -> Order:
    # A wrong token answers 404, not 403, so order IDs can't be probed.
    if not verify_order_access_token(order_id, x_order_token or token):
        raise AppError(404, "order_not_found", "Order not found.")
    order = await load_order(db, order_id)
    if order is None:
        raise AppError(404, "order_not_found", "Order not found.")
    return order


AuthorizedOrder = Annotated[Order, Depends(get_authorized_order)]


# ---------- staff ----------

_staff_bearer = HTTPBearer(auto_error=False, description="Staff token from POST /staff/auth/login")


class StaffContext:
    def __init__(self, staff: StaffUser, session: StaffSession) -> None:
        self.staff = staff
        self.session = session


async def get_staff_context(
    db: DbSession,
    now: Now,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_staff_bearer)],
) -> StaffContext:
    if credentials is None:
        raise AppError(401, "staff_session_invalid", "Please sign in.")
    staff, session = await staff_auth.load_staff(db, credentials.credentials, now)
    return StaffContext(staff, session)


CurrentStaff = Annotated[StaffContext, Depends(get_staff_context)]


async def get_manager_context(ctx: Annotated[StaffContext, Depends(get_staff_context)]) -> StaffContext:
    if ctx.staff.role is not StaffRole.MANAGER:
        raise AppError(403, "manager_only", "Only managers can do this.")
    return ctx


CurrentManager = Annotated[StaffContext, Depends(get_manager_context)]
