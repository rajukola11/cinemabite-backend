from enum import StrEnum


class DeliveryMode(StrEnum):
    SEAT = "seat"  # delivered to the seat
    AISLE = "aisle"  # handed over at the end of the row
    PICKUP = "pickup"  # customer collects at the counter


class OrderStatus(StrEnum):
    PENDING_PAYMENT = "pending_payment"
    PAYMENT_FAILED = "payment_failed"
    PAID = "paid"
    PREPARING = "preparing"
    READY = "ready"
    DELIVERING = "delivering"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"


TERMINAL_STATUSES = frozenset({OrderStatus.DELIVERED, OrderStatus.CANCELLED})


class IssueKind(StrEnum):
    NOT_DELIVERED = "not_delivered"
    MISSING_ITEM = "missing_item"
    WRONG_ITEM = "wrong_item"
    PAYMENT_ISSUE = "payment_issue"
    OTHER = "other"


class IssueStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"


class Allergen(StrEnum):
    """The 14 allergens EU Regulation 1169/2011 requires to be declared."""

    GLUTEN = "gluten"
    CRUSTACEANS = "crustaceans"
    EGGS = "eggs"
    FISH = "fish"
    PEANUTS = "peanuts"
    SOYBEANS = "soybeans"
    MILK = "milk"
    NUTS = "nuts"
    CELERY = "celery"
    MUSTARD = "mustard"
    SESAME = "sesame"
    SULPHITES = "sulphites"
    LUPIN = "lupin"
    MOLLUSCS = "molluscs"


class OrderingClosedReason(StrEnum):
    NO_SHOWTIME = "no_showtime"
    NOT_OPEN_YET = "not_open_yet"
    CLOSED_FOR_SHOWTIME = "closed_for_showtime"
    ORDERING_DISABLED = "ordering_disabled"
    ORDERING_PAUSED = "ordering_paused"


class StaffRole(StrEnum):
    KITCHEN = "kitchen"  # prepares orders
    RUNNER = "runner"  # delivers orders
    MANAGER = "manager"  # everything, incl. cancelling and (later) menu and settings
