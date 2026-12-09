import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.routes import dev, manager, menu, orders, payments, sessions, staff
from app.core.config import settings
from app.core.errors import register_error_handlers
from app.db.session import SessionLocal, engine
from app.services import cleanup
from app.services.events import broker


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    await broker.start()
    # Tests call cleanup directly; everywhere else it runs every minute in the background.
    sweeper = asyncio.create_task(cleanup.run_forever()) if settings.env != "test" else None
    yield
    if sweeper:
        sweeper.cancel()
        with suppress(asyncio.CancelledError):
            await sweeper
    await broker.stop()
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
    async def health() -> JSONResponse:
        """For Docker and uptime monitors: 200 when the database (and Redis, if used) answer."""
        checks: dict[str, str] = {}
        try:
            async with SessionLocal() as db:
                await db.execute(text("SELECT 1"))
            checks["database"] = "ok"
        except Exception:
            checks["database"] = "down"
        if settings.redis_url:
            checks["redis"] = "ok" if await broker.ping() else "down"
        ok = all(v == "ok" for v in checks.values())
        return JSONResponse({"status": "ok" if ok else "degraded", **checks}, status_code=200 if ok else 503)

    return app


app = create_app()
