import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import AppError
from app.models import Category, Product, ProductVariant
from app.schemas.manager import CategoryIn, CategoryPatch, ProductIn


async def get_menu(db: AsyncSession, cinema_id: uuid.UUID) -> list[Category]:
    """Everything, including hidden categories and sold-out items (the customer menu hides some)."""
    stmt = (
        select(Category)
        .options(selectinload(Category.products).selectinload(Product.variants))
        .where(Category.cinema_id == cinema_id)
        .order_by(Category.sort_order, Category.name)
        .execution_options(populate_existing=True)
    )
    return list((await db.execute(stmt)).scalars().all())


async def _category(db: AsyncSession, cinema_id: uuid.UUID, category_id: uuid.UUID) -> Category:
    cat = await db.get(Category, category_id)
    if cat is None or cat.cinema_id != cinema_id:
        raise AppError(404, "category_not_found", "Category not found.")
    return cat


async def _product(db: AsyncSession, cinema_id: uuid.UUID, product_id: uuid.UUID) -> Product:
    stmt = (
        select(Product)
        .options(selectinload(Product.variants))
        .where(Product.id == product_id, Product.cinema_id == cinema_id)
        .execution_options(populate_existing=True)
    )
    product = (await db.execute(stmt)).scalar_one_or_none()
    if product is None:
        raise AppError(404, "product_not_found", "Product not found.")
    return product


# ---------- categories ----------


async def create_category(db: AsyncSession, cinema_id: uuid.UUID, body: CategoryIn) -> Category:
    last = await db.scalar(select(func.max(Category.sort_order)).where(Category.cinema_id == cinema_id))
    cat = Category(cinema_id=cinema_id, name=body.name.strip(), sort_order=(last or 0) + 1)
    db.add(cat)
    await db.commit()
    return cat


async def update_category(
    db: AsyncSession, cinema_id: uuid.UUID, category_id: uuid.UUID, body: CategoryPatch
) -> Category:
    cat = await _category(db, cinema_id, category_id)
    if body.name is not None:
        cat.name = body.name.strip()
    if body.is_active is not None:
        cat.is_active = body.is_active
    if body.sort_order is not None:
        cat.sort_order = body.sort_order
    await db.commit()
    return cat


async def delete_category(db: AsyncSession, cinema_id: uuid.UUID, category_id: uuid.UUID) -> None:
    cat = await _category(db, cinema_id, category_id)
    has_products = await db.scalar(select(func.count()).select_from(Product).where(Product.category_id == cat.id))
    if has_products:
        raise AppError(409, "category_not_empty", "Move or delete the products in this category first.")
    await db.delete(cat)
    await db.commit()


# ---------- products ----------


def _apply(product: Product, body: ProductIn) -> None:
    product.category_id = body.category_id
    product.name = body.name.strip()
    product.description = body.description.strip()
    product.image_url = body.image_url
    product.vat_rate_bp = body.vat_rate_bp
    product.allergens = [a.value for a in body.allergens]
    product.is_available = body.is_available
    product.sort_order = body.sort_order

    existing = {v.id: v for v in product.variants}
    kept: list[ProductVariant] = []
    for i, v in enumerate(body.variants):
        if v.id is not None:
            variant = existing.get(v.id)
            if variant is None:
                raise AppError(422, "variant_invalid", f"Variant {v.id} doesn't belong to this product.")
        else:
            variant = ProductVariant()
        variant.name = v.name.strip()
        variant.price_cents = v.price_cents
        variant.is_available = v.is_available
        variant.sort_order = i
        kept.append(variant)
    # Variants left out are deleted (delete-orphan). Past orders keep their copied names and prices.
    product.variants = kept

    # With variants, the product price is the "from" price shown on the menu.
    product.price_cents = min(v.price_cents for v in kept) if kept else body.price_cents


async def create_product(db: AsyncSession, cinema_id: uuid.UUID, body: ProductIn) -> Product:
    await _category(db, cinema_id, body.category_id)
    product = Product(cinema_id=cinema_id, variants=[])
    _apply(product, body)
    db.add(product)
    await db.commit()
    return await _product(db, cinema_id, product.id)


async def update_product(db: AsyncSession, cinema_id: uuid.UUID, product_id: uuid.UUID, body: ProductIn) -> Product:
    product = await _product(db, cinema_id, product_id)
    await _category(db, cinema_id, body.category_id)
    _apply(product, body)
    await db.commit()
    return await _product(db, cinema_id, product_id)


async def set_product_availability(
    db: AsyncSession, cinema_id: uuid.UUID, product_id: uuid.UUID, is_available: bool
) -> Product:
    product = await _product(db, cinema_id, product_id)
    product.is_available = is_available
    await db.commit()
    return await _product(db, cinema_id, product_id)


async def set_variant_availability(
    db: AsyncSession, cinema_id: uuid.UUID, variant_id: uuid.UUID, is_available: bool
) -> Product:
    stmt = select(ProductVariant).join(Product).where(ProductVariant.id == variant_id, Product.cinema_id == cinema_id)
    variant = (await db.execute(stmt)).scalar_one_or_none()
    if variant is None:
        raise AppError(404, "variant_not_found", "Option not found.")
    variant.is_available = is_available
    await db.commit()
    return await _product(db, cinema_id, variant.product_id)


async def delete_product(db: AsyncSession, cinema_id: uuid.UUID, product_id: uuid.UUID) -> None:
    product = await _product(db, cinema_id, product_id)
    # Past order items keep their copied name and price; their product_id becomes NULL.
    await db.delete(product)
    await db.commit()
