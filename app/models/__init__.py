"""Import every model here so Base.metadata is complete (Alembic relies on it)."""

from app.models.cinema import Auditorium, Cinema, QrCode, Seat, Showtime
from app.models.menu import Category, Product, ProductVariant
from app.models.ordering import Order, OrderingSession, OrderIssue, OrderItem, OrderStatusEvent
from app.models.staff import StaffUser,StaffSession

__all__ = [
    "Auditorium",
    "Category",
    "Cinema",
    "Order",
    "OrderIssue",
    "OrderItem",
    "OrderStatusEvent",
    "OrderingSession",
    "Product",
    "ProductVariant",
    "QrCode",
    "Seat",
    "Showtime",
    "StaffUser",
    "StaffSession",
]
