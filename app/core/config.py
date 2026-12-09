from functools import lru_cache
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    env: Literal["dev", "test", "prod"] = "dev"
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/cinemabite"
    database_echo: bool = False

    # Used to derive order access tokens. Changing it invalidates existing order links.
    secret_key: str = "dev-insecure-change-me"

    cors_origins: list[str] = ["http://localhost:5173"]
    # Base URL of the customer web app, used to build the order status link.
    customer_app_url: str = "http://localhost:5173"

    # How long an ordering session stays valid after the showtime ends.
    session_grace_minutes: int = 15
    # Redis for live updates across workers and for rate limits. Unset = in-process (one worker only).
    redis_url: str | None = None
    rate_limits_enabled: bool = True
    # Unpaid orders are cancelled after this long (and their Stripe payment is cancelled).
    unpaid_order_ttl_minutes: int = 30

    # Staff login lifetime (one shift).
    staff_session_hours: int = 14
    # Payments: "dev" (simulate button, no money moves) or "stripe".
    payment_provider: Literal["dev", "stripe"] = "dev"
    stripe_secret_key: str = ""  # sk_test_… / sk_live_…
    stripe_publishable_key: str = ""  # pk_test_… / pk_live_…
    stripe_webhook_secret: str = ""  # whsec_…

    # SSE keep-alive interval.
    sse_ping_seconds: int = 15

    @model_validator(mode="after")
    def _check_prod_secrets(self) -> "Settings":
        if self.env == "prod" and (self.secret_key.startswith("dev-") or len(self.secret_key) < 32):
            raise ValueError("SECRET_KEY must be set to a random value of at least 32 characters in prod")
        if self.env == "prod" and not self.redis_url:
            raise ValueError("REDIS_URL must be set in prod (live updates and rate limits across workers)")
        if self.env == "prod" and self.payment_provider != "stripe":
            raise ValueError("PAYMENT_PROVIDER must be 'stripe' in prod")
        if self.payment_provider == "stripe":
            missing = [
                name
                for name, value in (
                    ("STRIPE_SECRET_KEY", self.stripe_secret_key),
                    ("STRIPE_PUBLISHABLE_KEY", self.stripe_publishable_key),
                    ("STRIPE_WEBHOOK_SECRET", self.stripe_webhook_secret),
                )
                if not value
            ]
            if missing:
                raise ValueError(f"PAYMENT_PROVIDER=stripe needs {', '.join(missing)}")
        return self

    @property
    def dev_routes_enabled(self) -> bool:
        return self.env in ("dev", "test")


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
