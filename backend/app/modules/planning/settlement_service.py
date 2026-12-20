"""BE04.5-04 & BE04.5-05 — Expense Deletion & Debt Settlement Ledger Service.

Uses exact Decimal arithmetic from budget_planner.py (never float for money),
persists confirmed settlements in the `trip_settlements` table, binds every
pending transfer's settlement_id to the current trip & expense ledger digest,
and enforces strict creditor-only confirmation, idempotency, and OCC safety.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.database import queries as q
from app.database.models import Expense, ExpenseSplit, Trip, TripSettlement
from app.modules.planning.budget_planner import calculate_balances, money, simplify_debts


class FinanceError(ValueError):
    """Domain error with explicit HTTP status code and structured error code."""

    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc).isoformat()
    return dt.astimezone(timezone.utc).isoformat()


FINANCE_REV_META_KEY = "_finance_revision"


def read_finance_revision(trip: Trip) -> int:
    """Read monotonically increasing expense-ledger mutation counter stored on Trip."""
    meta = trip.budget_breakdown if isinstance(trip.budget_breakdown, dict) else {}
    try:
        val = int(meta.get(FINANCE_REV_META_KEY, 0))
        return val if val >= 0 else 0
    except (TypeError, ValueError):
        return 0


def bump_finance_revision(trip: Trip) -> int:
    """Increment monotonic expense-ledger counter under trip lock (reassigns JSON dict for ORM tracking)."""
    meta = dict(trip.budget_breakdown or {}) if isinstance(trip.budget_breakdown, dict) else {}
    next_rev = read_finance_revision(trip) + 1
    meta[FINANCE_REV_META_KEY] = next_rev
    trip.budget_breakdown = meta
    return next_rev


def _trip_tag(trip_id: str) -> str:
    return hashlib.sha256(trip_id.encode("utf-8")).hexdigest()[:6]


def _expenses_digest(expenses: Iterable[Expense], finance_revision: int = 0) -> str:
    canonical = {
        "finance_revision": int(finance_revision),
        "expenses": [
            {
                "id": e.id,
                "payer_id": e.payer_id,
                "amount": str(money(e.amount)),
                "splits": [
                    {
                        "user_id": s.user_id,
                        "owed_amount": str(money(s.owed_amount)),
                        "is_settled": bool(s.is_settled),
                    }
                    for s in sorted(e.splits, key=lambda x: x.user_id)
                ],
            }
            for e in sorted(expenses, key=lambda x: x.id)
        ],
    }
    raw = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def _ledger_version(expenses_digest: str, settlements: Iterable[TripSettlement]) -> str:
    settled_ids = sorted(s.id for s in settlements)
    raw = f"{expenses_digest}|{'|'.join(settled_ids)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _make_settlement_id(
    *,
    trip_id: str,
    expenses_digest: str,
    from_user_id: str,
    to_user_id: str,
    amount: Decimal,
    pair_seq: int,
) -> str:
    tag = _trip_tag(trip_id)
    payload = f"{trip_id}|{expenses_digest}|{from_user_id}|{to_user_id}|{str(money(amount, positive=True))}|{pair_seq}"
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:18]
    return f"stl_{tag}_{digest}"


def list_trip_settlements(db: Session, trip_id: str) -> list[TripSettlement]:
    return (
        db.query(TripSettlement)
        .filter(TripSettlement.trip_id == trip_id)
        .order_by(TripSettlement.settled_at.asc(), TripSettlement.id.asc())
        .all()
    )


def calculate_balances_with_settlements(
    expenses: Iterable[Expense],
    settlements: Iterable[TripSettlement],
    member_ids: Iterable[str],
) -> dict[str, Decimal]:
    """Compute exact Decimal net balances after applying confirmed settlements."""
    balances = calculate_balances(expenses, member_ids)
    for row in settlements:
        val = money(row.amount, positive=True)
        balances.setdefault(row.from_user_id, Decimal(0))
        balances.setdefault(row.to_user_id, Decimal(0))
        balances[row.from_user_id] += val
        balances[row.to_user_id] -= val
    if sum(balances.values(), Decimal(0)) != Decimal(0):
        raise ValueError("Net balances invariant violated: sum must equal zero")
    return balances


def format_settlement_public(row: TripSettlement) -> dict[str, Any]:
    return {
        "settlement_id": row.id,
        "trip_id": row.trip_id,
        "from_user_id": row.from_user_id,
        "to_user_id": row.to_user_id,
        "amount": float(money(row.amount, positive=True)),
        "currency": row.currency or "VND",
        "is_settled": True,
        "settled_at": _iso_utc(row.settled_at),
        "confirmed_by_user_id": row.confirmed_by_user_id,
    }


def build_pending_transfers(
    *,
    trip_id: str,
    expenses: list[Expense],
    settlements: list[TripSettlement],
    balances: dict[str, Decimal],
    finance_revision: int = 0,
) -> tuple[list[dict[str, Any]], str, str]:
    """Compute pending netted transfers with deterministic, ledger-bound settlement IDs."""
    exp_digest = _expenses_digest(expenses, finance_revision=finance_revision)
    ledger_ver = _ledger_version(exp_digest, settlements)
    raw_transfers = simplify_debts(balances)
    pair_counts: dict[tuple[str, str], int] = {}
    for row in settlements:
        key = (row.from_user_id, row.to_user_id)
        pair_counts[key] = pair_counts.get(key, 0) + 1

    pending: list[dict[str, Any]] = []
    for tr in raw_transfers:
        from_uid = str(tr["from_user_id"])
        to_uid = str(tr["to_user_id"])
        amt = money(tr["amount"], positive=True)
        seq = pair_counts.get((from_uid, to_uid), 0)
        sid = _make_settlement_id(
            trip_id=trip_id,
            expenses_digest=exp_digest,
            from_user_id=from_uid,
            to_user_id=to_uid,
            amount=amt,
            pair_seq=seq,
        )
        pending.append({
            "settlement_id": sid,
            "from_user_id": from_uid,
            "to_user_id": to_uid,
            "amount": amt,
            "is_settled": False,
            "settled_at": None,
        })
    return pending, exp_digest, ledger_ver


def compute_expenses_ledger(db: Session, trip: Trip, *, expense_formatter) -> dict[str, Any]:
    """Return authoritative trip expense summary, post-settlement balances, pending transfers, and history."""
    expenses = q.list_expenses(db, trip.id)
    settlements = list_trip_settlements(db, trip.id)
    members = q.list_trip_members(db, trip)
    member_ids = [m["user_id"] for m in members]

    balances = calculate_balances_with_settlements(expenses, settlements, member_ids)
    pending_transfers, _, ledger_ver = build_pending_transfers(
        trip_id=trip.id,
        expenses=expenses,
        settlements=settlements,
        balances=balances,
        finance_revision=read_finance_revision(trip),
    )

    total = sum((money(e.amount) for e in expenses), Decimal(0))
    total_budget = money(trip.total_budget or 0)
    remaining_budget = total_budget - total

    by_category: dict[str, Decimal] = {}
    for e in expenses:
        key = e.category or "other"
        by_category[key] = by_category.get(key, Decimal(0)) + money(e.amount)

    return {
        "trip_id": trip.id,
        "currency": "VND",
        "ledger_version": ledger_ver,
        "total_expenses": float(total),
        "total_budget": float(total_budget),
        "remaining_budget": float(remaining_budget),
        "expenses": [expense_formatter(e) for e in expenses],
        "by_category": {k: float(v) for k, v in by_category.items()},
        "balances": [
            {"user_id": uid, "net_amount": float(val)}
            for uid, val in sorted(balances.items())
        ],
        "transfers": [
            {
                "settlement_id": t["settlement_id"],
                "from_user_id": t["from_user_id"],
                "to_user_id": t["to_user_id"],
                "amount": float(t["amount"]),
                "is_settled": False,
                "settled_at": None,
            }
            for t in pending_transfers
        ],
        "settlements": [format_settlement_public(s) for s in settlements],
        "members": members,
    }


def delete_trip_expense_impl(
    db: Session,
    *,
    trip: Trip,
    expense_id: int,
    actor_user_id: str,
) -> Expense:
    """Validate authorization & settlement integrity and delete one expense + its splits atomically.

    Caller must hold trip lock and handle commit/rollback.
    """
    expense = (
        db.query(Expense)
        .options(selectinload(Expense.splits))
        .filter(Expense.id == expense_id, Expense.trip_id == trip.id)
        .first()
    )
    if expense is None:
        raise FinanceError(404, "EXPENSE_NOT_FOUND", "Không tìm thấy khoản chi trong chuyến đi này.")

    if actor_user_id != trip.owner_id and actor_user_id != expense.payer_id:
        raise FinanceError(
            403,
            "FORBIDDEN",
            "Chỉ chủ chuyến đi hoặc người đã chi trả khoản này mới được quyền xóa.",
        )

    # 1. Check whether any OTHER member's non-zero split on this expense was explicitly settled.
    #    The payer's own self-share (user_id == payer_id) or 0.00 share is NOT proof of settlement.
    has_other_settled_split = any(
        s.user_id != expense.payer_id and money(s.owed_amount) > Decimal(0) and bool(s.is_settled)
        for s in expense.splits
    )
    if has_other_settled_split:
        raise FinanceError(
            409,
            "EXPENSE_ALREADY_SETTLED",
            "Không thể xóa khoản chi vì đã có phần chia được quyết toán với thành viên khác.",
        )

    # 2. Check whether this expense was already covered by any confirmed TripSettlement on the trip.
    settlements = list_trip_settlements(db, trip.id)
    covered_by_settlement = any(
        (s.max_expense_id is None) or (expense.id <= s.max_expense_id)
        for s in settlements
    )
    if covered_by_settlement:
        raise FinanceError(
            409,
            "EXPENSE_ALREADY_SETTLED",
            "Không thể xóa khoản chi đã nằm trong kỳ công nợ được quyết toán để tránh sai lệch lịch sử thanh toán.",
        )

    # ORM relationship `Expense.splits` has cascade="all, delete-orphan" (and FK ON DELETE CASCADE).
    db.delete(expense)
    bump_finance_revision(trip)
    db.flush()
    return expense


def confirm_trip_settlement_impl(
    db: Session,
    *,
    trip: Trip,
    settlement_id: str,
    actor_user_id: str,
    requested_amount: Decimal | None = None,
    requested_from_user_id: str | None = None,
    requested_to_user_id: str | None = None,
    expected_ledger_version: str | None = None,
) -> tuple[TripSettlement, bool]:
    """Validate and persist a full settlement for a valid pending transfer.

    Caller must hold trip lock. Returns ``(settlement_row, created_now)``.
    - Idempotent on retries of the same ``settlement_id``.
    - Only the creditor (``to_user_id``) may confirm receipt of funds.
    - Rejects stale ledger IDs with 409, cross-trip/unknown IDs with 404,
      unauthorized callers with 403, and tampered amount/participants with 422.
    """
    clean_sid = settlement_id.strip()
    if not clean_sid:
        raise FinanceError(404, "SETTLEMENT_NOT_FOUND", "Không tìm thấy mã quyết toán công nợ.")

    # 1. Idempotency check: was this exact settlement_id already confirmed for this trip?
    existing = (
        db.query(TripSettlement)
        .filter(
            TripSettlement.trip_id == trip.id,
            TripSettlement.settlement_key == clean_sid,
        )
        .first()
    )
    if existing is not None:
        if actor_user_id != existing.to_user_id:
            raise FinanceError(
                403,
                "FORBIDDEN",
                "Chỉ người nhận tiền mới có quyền xác nhận giao dịch thanh toán này.",
            )
        if requested_from_user_id is not None and requested_from_user_id != existing.from_user_id:
            raise FinanceError(422, "SETTLEMENT_PARTICIPANT_MISMATCH", "Thông tin người chuyển không khớp giao dịch công nợ.")
        if requested_to_user_id is not None and requested_to_user_id != existing.to_user_id:
            raise FinanceError(422, "SETTLEMENT_PARTICIPANT_MISMATCH", "Thông tin người nhận không khớp giao dịch công nợ.")
        if requested_amount is not None and money(requested_amount, positive=True) != money(existing.amount, positive=True):
            raise FinanceError(422, "INVALID_SETTLEMENT_AMOUNT", "Số tiền thanh toán không khớp số tiền giao dịch đã xác nhận.")
        return existing, False

    # 2. Verify trip prefix to separate cross-trip / invalid IDs (404) from stale ledger IDs (409).
    expected_prefix = f"stl_{_trip_tag(trip.id)}_"
    if not clean_sid.startswith(expected_prefix):
        raise FinanceError(
            404,
            "SETTLEMENT_NOT_FOUND",
            "Không tìm thấy khoản quyết toán công nợ này trong chuyến đi.",
        )

    # 3. Compute authoritative current ledger from DB.
    expenses = q.list_expenses(db, trip.id)
    settlements = list_trip_settlements(db, trip.id)
    members = q.list_trip_members(db, trip)
    member_ids = [m["user_id"] for m in members]
    balances = calculate_balances_with_settlements(expenses, settlements, member_ids)
    pending_transfers, _, current_ledger_version = build_pending_transfers(
        trip_id=trip.id,
        expenses=expenses,
        settlements=settlements,
        balances=balances,
        finance_revision=read_finance_revision(trip),
    )

    if expected_ledger_version is not None and expected_ledger_version != current_ledger_version:
        raise FinanceError(
            409,
            "STALE_SETTLEMENT",
            "Công nợ của chuyến đi đã thay đổi. Vui lòng tải lại danh sách chi phí trước khi xác nhận.",
        )

    matched = next((t for t in pending_transfers if t["settlement_id"] == clean_sid), None)
    if matched is None:
        raise FinanceError(
            409,
            "STALE_SETTLEMENT",
            "Mã quyết toán công nợ không còn hiệu lực do dữ liệu chi tiêu đã thay đổi. Vui lòng tải lại trang.",
        )

    actual_from = str(matched["from_user_id"])
    actual_to = str(matched["to_user_id"])
    actual_amount = money(matched["amount"], positive=True)

    # 4. Authorization: ONLY the recipient (creditor) may confirm receiving payment.
    if actor_user_id != actual_to:
        raise FinanceError(
            403,
            "FORBIDDEN",
            "Chỉ người nhận tiền mới có quyền xác nhận đã nhận thanh toán.",
        )

    # 5. Never trust client-supplied participants or amount: verify exact match if provided.
    if requested_from_user_id is not None and requested_from_user_id != actual_from:
        raise FinanceError(
            422,
            "SETTLEMENT_PARTICIPANT_MISMATCH",
            "Người trả tiền (from_user_id) không khớp với công nợ thực tế của hệ thống.",
        )
    if requested_to_user_id is not None and requested_to_user_id != actual_to:
        raise FinanceError(
            422,
            "SETTLEMENT_PARTICIPANT_MISMATCH",
            "Người nhận tiền (to_user_id) không khớp với công nợ thực tế của hệ thống.",
        )
    if requested_amount is not None:
        try:
            req_amt = money(requested_amount, positive=True)
        except ValueError as exc:
            raise FinanceError(422, "INVALID_SETTLEMENT_AMOUNT", "Số tiền thanh toán phải lớn hơn 0.") from exc
        if req_amt != actual_amount:
            raise FinanceError(
                422,
                "INVALID_SETTLEMENT_AMOUNT",
                f"Chỉ hỗ trợ thanh toán toàn bộ đúng số tiền công nợ hiện tại ({float(actual_amount):,.0f} VND).",
            )

    max_exp_id = max((e.id for e in expenses), default=None)
    row = TripSettlement(
        id=clean_sid,
        trip_id=trip.id,
        from_user_id=actual_from,
        to_user_id=actual_to,
        amount=actual_amount,
        currency="VND",
        settlement_key=clean_sid,
        confirmed_by_user_id=actor_user_id,
        max_expense_id=max_exp_id,
        settled_at=datetime.now(timezone.utc),
    )
    try:
        db.add(row)
        db.flush()
    except IntegrityError:
        db.rollback()
        reread = (
            db.query(TripSettlement)
            .filter(
                TripSettlement.trip_id == trip.id,
                TripSettlement.settlement_key == clean_sid,
            )
            .first()
        )
        if reread is not None and reread.to_user_id == actor_user_id:
            return reread, False
        raise FinanceError(
            409,
            "CONCURRENT_MODIFICATION",
            "Giao dịch công nợ vừa được cập nhật đồng thời. Vui lòng tải lại trang.",
        )

    return row, True
