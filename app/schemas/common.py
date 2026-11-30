from typing import Any

from pydantic import BaseModel, ConfigDict


class InputModel(BaseModel):
    """Request bodies reject unknown fields, so frontend typos fail loudly."""

    model_config = ConfigDict(extra="forbid")


class OutputModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ErrorBody(BaseModel):
    code: str
    message: str
    details: Any | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody


def error_responses(*codes: int) -> dict[int | str, dict[str, Any]]:
    """OpenAPI docs for the shared error shape."""
    return {code: {"model": ErrorResponse} for code in codes}
