import uuid

from app.models.enums import Allergen
from app.schemas.common import OutputModel


class VariantOut(OutputModel):
    id: uuid.UUID
    name: str
    price_cents: int
    is_available: bool


class ProductOut(OutputModel):
    id: uuid.UUID
    name: str
    description: str
    image_url: str | None
    # For products with variants: the lowest available variant price ("from 4,50 €").
    price_cents: int
    allergens: list[Allergen]
    is_available: bool
    # Empty list = add directly. Non-empty = the customer must choose a variant.
    variants: list[VariantOut]


class CategoryOut(OutputModel):
    id: uuid.UUID
    name: str
    products: list[ProductOut]


class MenuOut(OutputModel):
    cinema_id: uuid.UUID
    currency: str
    categories: list[CategoryOut]
