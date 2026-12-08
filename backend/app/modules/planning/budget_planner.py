"""Budget allocation helpers for the six TripWise budget categories."""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Mapping

CENT = Decimal("0.01")
CATEGORY_WEIGHTS: Mapping[str, Decimal] = {
    "accommodation": Decimal("0.30"),
    "transport": Decimal("0.20"),
    "food": Decimal("0.25"),
    "tickets": Decimal("0.10"),
    "activities": Decimal("0.10"),
    "contingency": Decimal("0.05"),
}


def allocate_budget(total: Decimal | int | float) -> dict[str, Decimal]:
    """Split a non-negative total into six buckets without losing rounding cents."""
    amount = Decimal(str(total))
    if not amount.is_finite() or amount < 0:
        raise ValueError("total budget must be a finite non-negative amount")
    amount = amount.quantize(CENT, rounding=ROUND_HALF_UP)

    result: dict[str, Decimal] = {}
    remaining = amount
    keys = list(CATEGORY_WEIGHTS)
    for key in keys[:-1]:
        part = (amount * CATEGORY_WEIGHTS[key]).quantize(
            CENT, rounding=ROUND_HALF_UP
        )
        result[key] = part
        remaining -= part
    result[keys[-1]] = remaining
    return result


def estimate_ticket_cost(places: list[object], party_size: int = 1) -> Decimal:
    """Estimate known entry fees; unknown prices contribute zero."""
    if party_size < 1:
        raise ValueError("party_size must be at least one")

    total = Decimal("0.00")
    for place in places:
        value = (
            place.get("ticket_price", 0)
            if isinstance(place, dict)
            else getattr(place, "ticket_price", 0)
        )
        price = Decimal(str(value or 0))
        if not price.is_finite() or price < 0:
            raise ValueError("ticket prices must be finite and non-negative")
        total += price * party_size

    return total.quantize(CENT, rounding=ROUND_HALF_UP)