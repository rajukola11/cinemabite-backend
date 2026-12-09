import os

os.environ.setdefault("ENV", "test")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://postgres:postgres@localhost:5432/cinemabite_test")

from collections.abc import AsyncIterator  # noqa: E402
from datetime import datetime, timedelta  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import httpx  # noqa: E402
import pytest  # noqa: E402
import stripe  # noqa: E402
from sqlalchemy import text  # noqa: E402

import app.models  # noqa: E402, F401
from app.api.deps import get_now  # noqa: E402
from app.core.clock import utcnow  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.db.session import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.seed import SeedResult, seed_demo  # noqa: E402
from app.services import payments  # noqa: E402

WHSEC = "whsec_test_secret"


class Clock:
    def __init__(self) -> None:
        self.now = utcnow()

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture(scope="session", autouse=True)
async def _schema() -> AsyncIterator[None]:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    from app.core.ratelimit import counter

    counter.clear()


@pytest.fixture
async def clock() -> AsyncIterator[Clock]:
    c = Clock()
    app.dependency_overrides[get_now] = c
    yield c
    app.dependency_overrides.pop(get_now, None)


@pytest.fixture
async def seeded(clock: Clock) -> AsyncIterator[SeedResult]:
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} CASCADE"))
    async with SessionLocal() as db:
        yield await seed_demo(db, clock.now)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


# ---------- Stripe without network: records calls, returns canned objects ----------


class FakeStripe:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict, dict | None]] = []
        self.fail_create = False
        self.fail_refund = False
        self.refund_status = "succeeded"
        self.cancel_error: Exception | None = None
        outer = self

        class Intents:
            async def create_async(self, params, options=None):
                outer.calls.append(("pi.create", params, options))
                if outer.fail_create:
                    raise stripe.APIConnectionError("network down")
                return SimpleNamespace(id="pi_123", client_secret="pi_123_secret_abc")

            async def cancel_async(self, intent_id, params=None, options=None):
                outer.calls.append(("pi.cancel", {"id": intent_id}, options))
                if outer.cancel_error:
                    raise outer.cancel_error
                return SimpleNamespace(id=intent_id, status="canceled")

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
