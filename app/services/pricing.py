from decimal import ROUND_HALF_UP, Decimal


def included_vat_cents(gross_cents: int, rate_bp: int) -> int:
    """VAT contained in a gross amount: gross * rate / (1 + rate), rounded half-up to the cent."""
    if rate_bp == 0:
        return 0
    vat = Decimal(gross_cents) * Decimal(rate_bp) / Decimal(10000 + rate_bp)
    return int(vat.quantize(Decimal(1), rounding=ROUND_HALF_UP))
