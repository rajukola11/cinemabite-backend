import base64
import hashlib
import hmac
import secrets
import uuid

from app.core.config import settings


def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    """Session tokens are stored hashed, so a database leak doesn't leak live sessions."""
    return hashlib.sha256(token.encode()).hexdigest()


def order_access_token(order_id: uuid.UUID) -> str:
    """Derived (HMAC) rather than stored, so an idempotent retry of POST /orders
    can return the same token again without keeping it in plaintext."""
    digest = hmac.new(settings.secret_key.encode(), b"order:" + order_id.bytes, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def verify_order_access_token(order_id: uuid.UUID, token: str | None) -> bool:
    if not token:
        return False
    return hmac.compare_digest(order_access_token(order_id), token)


# No 0/O, 1/I/L: codes are read aloud by staff.
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def new_order_code(length: int = 5) -> str:
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(length))
