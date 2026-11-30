import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import AppError
from app.models import Category, Cinema, Product
from app.schemas.menu import CategoryOut, MenuOut, ProductOut, VariantOut


def _product_out(product: Product) -> ProductOut:
    variants = [VariantOut.model_validate(v) for v in product.variants]
    available_prices = [v.price_cents for v in variants if v.is_available]
    if variants:
        price = min(available_prices) if available_prices else min(v.price_cents for v in variants)
        is_available = product.is_available and bool(available_prices)
    else:
        price = product.price_cents
        is_available = product.is_available
    return ProductOut(
        id=product.id,
        name=product.name,
        description=product.description,
        image_url=product.image_url,
        price_cents=price,
        allergens=product.allergens,
        is_available=is_available,
        variants=variants,
    )


async def get_menu(db: AsyncSession, cinema_id: uuid.UUID) -> MenuOut:
    cinema = await db.get(Cinema, cinema_id)
    if cinema is None:
        raise AppError(404, "cinema_not_found", "Cinema not found.")

    stmt = (
        select(Category)
        .options(selectinload(Category.products).selectinload(Product.variants))
        .where(Category.cinema_id == cinema_id, Category.is_active.is_(True))
        .order_by(Category.sort_order, Category.name)
    )
    categories = (await db.execute(stmt)).scalars().all()

    # Sold-out items are still listed (shown greyed out); empty categories are not.
    return MenuOut(
        cinema_id=cinema.id,
        currency=cinema.currency,
        categories=[
            CategoryOut(id=c.id, name=c.name, products=[_product_out(p) for p in c.products])
            for c in categories
            if c.products
        ],
    )
