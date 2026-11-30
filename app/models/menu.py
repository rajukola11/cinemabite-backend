import uuid

from sqlalchemy import CheckConstraint, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, Timestamps, UUIDPk


class Category(UUIDPk, Timestamps, Base):
    __tablename__ = "categories"

    cinema_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cinemas.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    sort_order: Mapped[int] = mapped_column(default=0)
    is_active: Mapped[bool] = mapped_column(default=True)

    products: Mapped[list["Product"]] = relationship(back_populates="category", order_by="Product.sort_order")


class Product(UUIDPk, Timestamps, Base):
    """Prices are gross (VAT included), in cents. German consumer prices must be shown incl. VAT."""

    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("price_cents >= 0", name="price_non_negative"),
        CheckConstraint("vat_rate_bp BETWEEN 0 AND 10000", name="vat_rate_range"),
    )

    cinema_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cinemas.id", ondelete="CASCADE"), index=True)
    category_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("categories.id", ondelete="RESTRICT"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    image_url: Mapped[str | None] = mapped_column(String(500))
    # Used when the product has no variants.
    price_cents: Mapped[int]
    # VAT rate in basis points: 700 = 7 %, 1900 = 19 %.
    vat_rate_bp: Mapped[int] = mapped_column(default=1900)
    allergens: Mapped[list[str]] = mapped_column(ARRAY(String(20)), default=list)
    is_available: Mapped[bool] = mapped_column(default=True)
    sort_order: Mapped[int] = mapped_column(default=0)

    category: Mapped[Category] = relationship(back_populates="products")
    variants: Mapped[list["ProductVariant"]] = relationship(
        back_populates="product", order_by="ProductVariant.sort_order", cascade="all, delete-orphan"
    )


class ProductVariant(UUIDPk, Timestamps, Base):
    """A size or flavour. If a product has variants, the customer must pick one,
    and the variant's price replaces the product price."""

    __tablename__ = "product_variants"
    __table_args__ = (CheckConstraint("price_cents >= 0", name="price_non_negative"),)

    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(60))
    price_cents: Mapped[int]
    is_available: Mapped[bool] = mapped_column(default=True)
    sort_order: Mapped[int] = mapped_column(default=0)

    product: Mapped[Product] = relationship(back_populates="variants")
