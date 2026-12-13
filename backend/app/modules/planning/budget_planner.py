"""Six-category budgets, exact decimal expense splitting and debt netting."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Mapping, Iterable, Any

CENT = Decimal("0.01")
MAX_MONEY = Decimal("9999999999.99")  # Numeric(12, 2)
CATEGORY_WEIGHTS: Mapping[str, Decimal] = {
    "accommodation": Decimal("0.30"), "transport": Decimal("0.20"),
    "food": Decimal("0.25"), "tickets": Decimal("0.10"),
    "activities": Decimal("0.10"), "contingency": Decimal("0.05"),
}


def money(value: Decimal | int | float | str, *, positive: bool = False) -> Decimal:
    """Validate money against the ORM precision, never silently round input."""
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount > MAX_MONEY or (positive and amount <= 0):
            raise ValueError("Invalid money amount")
        if amount != amount.quantize(CENT):
            raise ValueError("Money supports at most two decimal places")
        return amount.quantize(CENT)
    except (InvalidOperation, TypeError) as exc:
        raise ValueError("Invalid money amount") from exc


def allocate_budget(total: Decimal | int | float) -> dict[str, Decimal]:
    """Largest-remainder allocation: exact sum and no negative bucket."""
    cents = int(money(total)*100)
    raw = {key: Decimal(cents)*weight for key, weight in CATEGORY_WEIGHTS.items()}
    parts = {key: int(value) for key, value in raw.items()}
    remaining = cents - sum(parts.values())
    ranked = sorted(raw, key=lambda k: -(raw[k]-parts[k]))
    for key in ranked[:remaining]:
        parts[key] += 1
    return {k: Decimal(v)/100 for k, v in parts.items()}


def estimate_ticket_cost(places: list[object], party_size: int = 1) -> Decimal:
    """Estimate known entry fees only, excluding unknown prices."""
    if isinstance(party_size, bool) or not isinstance(party_size, int) or party_size < 1:
        raise ValueError("party_size must be positive")
    total = Decimal(0)
    for place in places:
        value = place.get("ticket_price") if isinstance(place, dict) else getattr(place, "ticket_price", None)
        total += money(value if value is not None else 0)*party_size
    return total.quantize(CENT, rounding=ROUND_HALF_UP)


def split_equal(amount: Decimal | int | float, user_ids: Iterable[str]) -> dict[str, Decimal]:
    """Equal shares, deterministic remainder; whole VND if input is whole VND."""
    members = list(user_ids)
    if not members or len(members) != len(set(members)) or any(not uid for uid in members):
        raise ValueError("Participants must be non-empty and unique")
    value = money(amount, positive=True)
    units = 1 if value == value.to_integral_value() else 100
    base, remainder = divmod(int(value*units), len(members))
    return {uid: (Decimal(base + (i < remainder))/units).quantize(CENT) for i, uid in enumerate(sorted(members))}


def split_custom(amount: Decimal | int | float, shares: Mapping[str, Any]) -> dict[str, Decimal]:
    """Custom shares must add up exactly to the expense amount."""
    if not shares or any(not uid for uid in shares):
        raise ValueError("Custom shares cannot be empty")
    result = {uid: money(value) for uid, value in shares.items()}
    if sum(result.values(), Decimal(0)) != money(amount, positive=True):
        raise ValueError("Custom shares must equal total amount")
    return result


def calculate_balances(expenses: Iterable[Any], member_ids: Iterable[str]) -> dict[str, Decimal]:
    """Net unsettled shares; a positive balance receives money, negative owes."""
    balances = {uid: Decimal(0) for uid in member_ids}
    for expense in expenses:
        payer = expense.payer_id
        balances.setdefault(payer, Decimal(0))
        for share in expense.splits:
            if share.user_id == payer or share.is_settled:
                continue
            balances.setdefault(share.user_id, Decimal(0))
            value = money(share.owed_amount)
            balances[share.user_id] -= value
            balances[payer] += value
    return balances


def simplify_debts(balances: Mapping[str, Decimal]) -> list[dict[str, Any]]:
    """Greedy netting, at most n-1 transfers; not guaranteed global minimum."""
    if sum(balances.values(), Decimal(0)) != 0:
        raise ValueError("Net balances must sum to zero")
    creditors = sorted([(uid, amount) for uid, amount in balances.items() if amount > 0], key=lambda p: (-p[1], p[0]))
    debtors = sorted([(uid, -amount) for uid, amount in balances.items() if amount < 0], key=lambda p: (-p[1], p[0]))
    i = j = 0
    transfers = []
    while i < len(debtors) and j < len(creditors):
        debtor, owe = debtors[i]; creditor, credit = creditors[j]
        value = min(owe, credit)
        transfers.append({"from_user_id": debtor, "to_user_id": creditor, "amount": value})
        debtors[i] = (debtor, owe-value); creditors[j] = (creditor, credit-value)
        if owe == value: i += 1
        if credit == value: j += 1
    return transfers
