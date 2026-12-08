from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.api.routes import dev, manager, menu, orders, payments, sessions, staff
from app.core.config import settings
from app.core.errors import register_error_handlers
from app.db.session import SessionLocal, engine


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    yield
    await engine.dispose()


def create_app() -> FastAPI:
    app = FastAPI(
        title="CinemaBite API",
        version="0.1.0",
        summary="Seat-side food ordering for cinemas",
        lifespan=lifespan,
        docs_url=None if settings.env == "prod" else "/docs",
        redoc_url=None,
    )
    register_error_handlers(app)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Order-Token"],
    )

    api = APIRouter(prefix="/api/v1")
    api.include_router(sessions.router)
    api.include_router(menu.router)
    api.include_router(orders.router)
    api.include_router(staff.router)
    api.include_router(manager.router)
    api.include_router(payments.router)
    if settings.dev_routes_enabled:
        api.include_router(dev.router)
    app.include_router(api)

    @app.get("/health", tags=["ops"])
    async def health() -> dict[str, str]:
        async with SessionLocal() as db:
            await db.execute(text("SELECT 1"))
        return {"status": "ok"}

    return app


app = create_app()
