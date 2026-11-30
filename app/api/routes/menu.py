import uuid

from fastapi import APIRouter, Response

from app.api.deps import DbSession
from app.schemas.common import error_responses
from app.schemas.menu import MenuOut
from app.services import menu as menu_service

router = APIRouter(tags=["menu"])


@router.get("/cinemas/{cinema_id}/menu", response_model=MenuOut, responses=error_responses(404))
async def get_menu(cinema_id: uuid.UUID, db: DbSession, response: Response) -> MenuOut:
    """Public: the menu isn't secret, and this keeps it cacheable.
    Sold-out products are included with `is_available: false`."""
    response.headers["Cache-Control"] = "public, max-age=30"
    return await menu_service.get_menu(db, cinema_id)
