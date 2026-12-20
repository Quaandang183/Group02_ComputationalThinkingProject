"""Read-only authorized trip snapshot loader and proposal validator for BE-04.

Reuses BE-02 schedule constraints and BE-03 logistics/budget/booking helpers without
duplicating business logic, performing database writes, caching snapshots globally,
or invoking live external providers.
"""
from __future__ import annotations

import datetime as _dt
import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import queries as q
from app.database.models import (
    ActivityCheckin,
    Expense,
    Itinerary,
    Notification,
    Place,
    Trip,
    TripMember,
    User,
)
from app.modules.planning.assistant_service import AssistantProposal
from app.modules.planning.feasibility_checker import _coordinates
from app.modules.planning.logistics_service import (
    build_assistant_bookings_snapshot,
    compute_trip_budget_summary,
    format_budget_reserves_public,
    read_budget_reserves_meta,
    read_logistics_meta,
)
from app.modules.planning.opening_hours_service import (
    evaluate_opening_hours,
    summarize_day_opening_hours,
    trip_day_date,
)
from app.modules.planning.place_cost_service import estimate_itinerary_stop_cost
from app.modules.planning.schedule_constraints import (
    LOCAL_TZ,
    ResolvedSchedule,
    resolve_schedule_from_meta,
)

# Allow-listed safe fields for AI Integration handoff (never includes notes, booking codes,
# payment info, CCCD/passport, phone numbers, credentials, or personal GPS).
_SAFE_TRANSPORT_FIELDS = (
    "direction",
    "transport_mode",
    "provider_name",
    "service_name",
    "meeting_location",
    "meeting_at",
    "meeting_time_source",
    "departure_location",
    "arrival_location",
    "departure_at",
    "arrival_at",
    "passenger_count",
    "price_per_person",
    "price_min_per_person",
    "price_max_per_person",
    "total_cost",
    "total_cost_min",
    "total_cost_max",
    "cost_status",
    "schedule_status",
    "booking_status",
    "verification_status",
)

_SAFE_ACCOMMODATION_FIELDS = (
    "name",
    "accommodation_type",
    "address",
    "checkin_at",
    "checkout_at",
    "nights",
    "guest_count",
    "room_count",
    "unit_count",
    "room_capacity",
    "room_count_source",
    "pricing_mode",
    "price_per_room_per_night",
    "total_cost",
    "total_cost_min",
    "total_cost_max",
    "cost_status",
    "lower_bound_operator",
    "booking_status",
    "verification_status",
)

_SAFE_FIXED_EVENT_FIELDS = (
    "event_id",
    "event_type",
    "title",
    "day_number",
    "date",
    "start_time",
    "end_time",
    "start_at",
    "end_at",
    "spans_overnight",
    "is_continuation",
    "continues_next_day",
    "location_name",
)

_SENSITIVE_KEY_TOKENS = (
    "note",
    "booking_code",
    "confirmation_code",
    "pnr",
    "payment",
    "card",
    "bank",
    "cvv",
    "password",
    "token",
    "jwt",
    "secret",
    "api_key",
    "cccd",
    "cmnd",
    "passport",
    "id_number",
    "identity",
    "phone",
    "email",
    "created_by",
    "private",
)

_SAFE_BUDGET_FIELDS = (
    "total_budget",
    "known_estimated_total",
    "known_transport_total",
    "transport_min_total",
    "transport_max_total",
    "known_accommodation_total",
    "accommodation_min_total",
    "accommodation_max_total",
    "logistics_min_total",
    "logistics_max_total",
    "known_ticket_total",
    "known_non_food_activity_total",
    "known_food_activity_total",
    "effective_food_total",
    "meal_reserve_vnd",
    "local_transport_reserve_vnd",
    "contingency_reserve_vnd",
    "total_reserves_vnd",
    "meal_accounting_mode",
    "budget_reserves",
    "expected_expenditure_total",
    "expected_expenditure_min_total",
    "expected_expenditure_max_total",
    "allocated_budget_total",
    "allocated_budget_min_total",
    "allocated_budget_max_total",
    "actual_expenses_total",
    "remaining_budget",
    "remaining_budget_min",
    "remaining_budget_max",
    "has_unknown_costs",
    "unknown_cost_items_count",
    "range_cost_items_count",
    "lower_bound_cost_items_count",
    "estimate_scope",
    "budget_status_message",
    "within_budget_certain",
    "estimated_min_total",
    "estimated_max_total",
    "per_person_estimated",
    "expected_per_person",
    "allocated_per_person",
    "has_lower_bound_costs",
    "has_price_range_costs",
    "budget_warnings",
)


class InvalidCurrentItemError(ValueError):
    """Raised when a caller supplies a current_item_id that does not belong to the trip."""


def _as_local_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, _dt.datetime):
        return value.astimezone(LOCAL_TZ).date() if value.tzinfo is not None else value.date()
    if isinstance(value, _dt.date) and not isinstance(value, bool):
        return value
    return None


def _meta(trip: Trip) -> dict[str, Any]:
    return dict(trip.budget_breakdown or {}) if isinstance(trip.budget_breakdown, Mapping) else {}


def _revision(meta: Mapping[str, Any]) -> int:
    try:
        return int(meta.get("_revision", 1))
    except (TypeError, ValueError):
        return 1


def _party_size(meta: Mapping[str, Any], member_count: int) -> int:
    try:
        stored = int(meta.get("_party_size", 1))
    except (TypeError, ValueError):
        stored = 1
    return max(1, member_count, stored)


def _display_name(user: User) -> str:
    raw = (user.full_name or "").strip()
    return raw if raw else "Thành viên"


def _load_authorized_members(db: Session, trip: Trip) -> list[dict[str, Any]]:
    """Load current active trip members in a single JOIN query (never leaks email/password/phone)."""
    rows = (
        db.query(TripMember, User)
        .join(User, User.id == TripMember.user_id)
        .filter(TripMember.trip_id == trip.id)
        .order_by(TripMember.joined_at, TripMember.id)
        .all()
    )
    members_by_id: dict[str, dict[str, Any]] = {}
    for _, member_user in rows:
        name = _display_name(member_user)
        members_by_id[member_user.id] = {
            "trip_id": trip.id,
            "user_id": member_user.id,
            "full_name": name,
            "display_name": name,
            "role": "OWNER" if member_user.id == trip.owner_id else "MEMBER",
        }

    # Backwards-compatible support for legacy trips where owner has no explicit TripMember row.
    if trip.owner_id not in members_by_id:
        owner = db.get(User, trip.owner_id)
        if owner is not None:
            name = _display_name(owner)
            members_by_id[owner.id] = {
                "trip_id": trip.id,
                "user_id": owner.id,
                "full_name": name,
                "display_name": name,
                "role": "OWNER",
            }

    return sorted(members_by_id.values(), key=lambda m: (m["role"] != "OWNER", m["user_id"]))


def _safe_checklist_rows(trip: Trip, user_id: str) -> list[dict[str, Any]]:
    """Extract sanitized checklist items without exposing other members' private personal items."""
    raw_items = trip.checklist_items
    if not isinstance(raw_items, list):
        return []
    result: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw_items):
        if isinstance(entry, Mapping):
            owner_uid = entry.get("owner_user_id") or entry.get("user_id")
            if owner_uid is not None and str(owner_uid) != user_id:
                continue
            label = str(entry.get("label") or "").strip()
            if not label:
                continue
            checked_raw = entry.get("checked")
            checked = checked_raw if isinstance(checked_raw, bool) else False
            result.append({
                "trip_id": trip.id,
                "checklist_id": str(entry.get("checklist_id") or f"chk_{idx + 1}"),
                "label": label,
                "checked": checked,
                "category": str(entry.get("category") or "Chuẩn bị"),
            })
        elif isinstance(entry, str) and entry.strip():
            result.append({
                "trip_id": trip.id,
                "checklist_id": f"chk_{idx + 1}",
                "label": entry.strip(),
                "checked": False,
                "category": "Chuẩn bị",
            })
    return result


_STRUCTURAL_SAFE_KEYS = frozenset({
    "trip_id",
    "item_id",
    "place_id",
    "affected_place_id",
    "suggested_place_id",
    "user_id",
    "event_id",
    "checklist_id",
    "notification_id",
    "current_item_id",
    "start_date",
    "end_date",
    "date",
    "start_time",
    "end_time",
    "start_at",
    "end_at",
    "checkin_at",
    "checkout_at",
    "departure_at",
    "arrival_at",
    "meeting_at",
    "current_time",
    "day_type",
    "status",
    "booking_status",
    "verification_status",
    "event_type",
    "type",
    "role",
    "kind",
    "direction",
    "transport_mode",
    "trigger",
    "estimate_scope",
    "opening_status",
    "cost_unit",
    "pricing_model",
    "room_count_source",
    "pricing_mode",
    "cost_status",
    "schedule_status",
    "meeting_time_source",
    "accommodation_type",
    "lower_bound_operator",
    "trip_status",
    "meal_accounting_mode",
    "currency",
})

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_BEARER_RE = re.compile(r"\b(Bearer\s+)[A-Za-z0-9\-._~+/]+=*\b", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}(?:\.[A-Za-z0-9_-]{10,})?\b")
_API_TOKEN_RE = re.compile(
    r"\b(?:AIza[0-9A-Za-z\-_]{20,}|sk-[0-9A-Za-z\-_]{16,}|ghp_[0-9A-Za-z]{20,}|xox[baprs]-[0-9A-Za-z-]{16,})\b"
)
_LABELED_ID_DOC_RE = re.compile(
    r"(?i)(\b(?:cccd|cmnd|căn\s*cước(?:\s*công\s*dân)?|hộ\s*chiếu|passport)\b(?:\s*(?:số|no\.?|#|:|-))?\s*)"
    r"([A-Z]{1,2}\d{6,9}\b|\d(?:[\s.-]?\d){7,14}\b)"
)
_STANDALONE_CCCD_RE = re.compile(r"(?<![\d.,:-])\d{12}(?![\d.,]|(?:\s*(?:vnd|vnđ|đ|₫)\b))", re.IGNORECASE)
_LABELED_PHONE_RE = re.compile(
    r"(?i)(\b(?:sđt|sdt|điện\s*thoại|phone|tel|hotline|zalo)\b(?:\s*(?:số|:|-))?\s*)"
    r"((?:\+?84|0)(?:[\s.-]?\d){8,10}\b)"
)
_VN_PHONE_RE = re.compile(r"(?<![\d.,:-])(?:\+?84[\s.-]?|0)(?:3|5|7|8|9)\d(?:[\s.-]?\d){7}(?![\d.,])")
_CARD_NUMBER_RE = re.compile(r"(?<![\d.,:-])(?:\d{4}[\s-]){3}\d{3,4}(?![\d.,])|(?<![\d.,:-])\d{15,19}(?![\d.,])")
_LABELED_SECRET_RE = re.compile(
    r"(?i)(\b(?:mã\s*đặt\s*chỗ|mã\s*vé|booking\s*code|confirmation\s*code|pnr|mật\s*khẩu|password|secret|token|stk|số\s*tài\s*khoản)\b\s*[:=#-]\s*)(\S+)"
)


def _redact_free_text(text: str) -> str:
    """Redact clear PII/secrets (email, phone, CCCD/passport, card, JWT/API token, labeled codes) in free text.

    Preserves dates (YYYY-MM-DD), clock times (HH:MM), VND amounts, distances, and member counts.
    Note: heuristic pattern-based redaction minimizes obvious leaks but cannot detect arbitrary unstructured PII.
    """
    if not text:
        return text
    out = _EMAIL_RE.sub("[REDACTED]", text)
    out = _BEARER_RE.sub(r"\1[REDACTED]", out)
    out = _JWT_RE.sub("[REDACTED]", out)
    out = _API_TOKEN_RE.sub("[REDACTED]", out)
    out = _LABELED_SECRET_RE.sub(r"\1[REDACTED]", out)
    out = _LABELED_ID_DOC_RE.sub(r"\1[REDACTED]", out)
    out = _LABELED_PHONE_RE.sub(r"\1[REDACTED]", out)
    out = _CARD_NUMBER_RE.sub("[REDACTED]", out)
    out = _STANDALONE_CCCD_RE.sub("[REDACTED]", out)
    out = _VN_PHONE_RE.sub("[REDACTED]", out)
    return out


def _is_sensitive_key(key: str) -> bool:
    low = key.strip().casefold()
    return any(tok in low for tok in _SENSITIVE_KEY_TOKENS)


def _sanitize_nested(value: Any, *, field_key: str | None = None) -> Any:
    """Defense-in-depth recursive sanitizer stripping sensitive keys and redacting free-text PII/secrets."""
    if isinstance(value, Mapping):
        clean: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if _is_sensitive_key(key_str):
                continue
            clean[key_str] = _sanitize_nested(v, field_key=key_str)
        return clean
    if isinstance(value, list):
        return [_sanitize_nested(item, field_key=field_key) for item in value]
    if isinstance(value, tuple):
        return [_sanitize_nested(item, field_key=field_key) for item in value]
    if isinstance(value, str):
        if field_key is not None and field_key in _STRUCTURAL_SAFE_KEYS:
            return value
        return _redact_free_text(value)
    return value


def _safe_fixed_events(raw_events: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Allow-list fixed event schedule fields only — never expose private notes or booking metadata."""
    safe: list[dict[str, Any]] = []
    for ev in raw_events:
        if not isinstance(ev, Mapping):
            continue
        safe.append({field: ev.get(field) for field in _SAFE_FIXED_EVENT_FIELDS})
    return safe


def _safe_transport_rows(logistics: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for leg in logistics.get("transportation", []):
        if not isinstance(leg, Mapping):
            continue
        rows.append({field: leg.get(field) for field in _SAFE_TRANSPORT_FIELDS})
    return rows


def _safe_accommodation_rows(logistics: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for stay in logistics.get("accommodations", []):
        if not isinstance(stay, Mapping):
            continue
        rows.append({field: stay.get(field) for field in _SAFE_ACCOMMODATION_FIELDS})
    return rows


def _safe_budget_summary(
    *,
    trip: Trip,
    party_size: int,
    itinerary_rows: list[Itinerary],
    places_by_id: Mapping[str, Place],
    logistics: Mapping[str, Any],
    actual_expenses_total: Decimal,
    budget_reserves: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    full_summary = compute_trip_budget_summary(
        total_budget=trip.total_budget or 0,
        party_size=party_size,
        itinerary_rows=itinerary_rows,
        places_by_id=places_by_id,
        logistics=logistics,
        actual_expenses_total=actual_expenses_total,
        budget_reserves=budget_reserves,
    )
    return {field: full_summary.get(field) for field in _SAFE_BUDGET_FIELDS}


def _resolve_schedule_safe(
    meta: Mapping[str, Any],
    start_d: date | None,
    end_d: date | None,
) -> ResolvedSchedule | None:
    if start_d is None or end_d is None or end_d < start_d:
        return None
    try:
        return resolve_schedule_from_meta(meta, start_date=start_d, end_date=end_d)
    except ValueError:
        return None


def build_authorized_trip_snapshot(
    db: Session,
    *,
    trip_id: str,
    user_id: str,
    current_item_id: str | None = None,
    today: date | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Assemble a fresh, strictly authorized, read-only trip snapshot from DB.

    Returns ``None`` if the trip does not exist or ``user_id`` is not an active member.
    Raises ``InvalidCurrentItemError`` if ``current_item_id`` does not belong to ``trip_id``.
    Executes a constant O(1) number of batch SELECT queries (no N+1, no writes, no external APIs).
    """
    if not trip_id or not user_id:
        return None

    # Query 1: Load trip by primary key.
    trip = db.get(Trip, trip_id)
    if trip is None:
        return None

    # Query 2: Load active members via single JOIN and verify authorization.
    members = _load_authorized_members(db, trip)
    member_ids = [m["user_id"] for m in members]
    if user_id not in member_ids:
        return None

    local_now = now.astimezone(LOCAL_TZ) if (now is not None and now.tzinfo is not None) else (
        now.replace(tzinfo=LOCAL_TZ) if now is not None else None
    )
    local_today = today or (local_now.date() if local_now is not None else datetime.now(LOCAL_TZ).date())
    meta = _meta(trip)
    revision = _revision(meta)
    start_d = _as_local_date(trip.start_date)
    end_d = _as_local_date(trip.end_date)
    schedule = _resolve_schedule_safe(meta, start_d, end_d)
    logistics = read_logistics_meta(meta)

    # Query 3: Load all itinerary rows for this trip in a single query.
    itinerary_rows = q.list_itinerary_rows(db, trip.id)
    itinerary_by_id = {row.id: row for row in itinerary_rows}

    if current_item_id is not None and current_item_id not in itinerary_by_id:
        raise InvalidCurrentItemError("Điểm tham quan (current_item_id) không thuộc chuyến đi này.")

    # Query 4: Load ONLY current user's notifications for this trip (never another user's notices).
    raw_notices = (
        db.query(Notification)
        .filter(
            Notification.trip_id == trip.id,
            Notification.user_id == user_id,
        )
        .order_by(Notification.created_at.desc(), Notification.id.desc())
        .limit(100)
        .all()
    )

    # Query 5: Batch-load all referenced Places (itinerary places + notice replacement candidates).
    place_ids: set[str] = {row.place_id for row in itinerary_rows if row.place_id}
    for notice in raw_notices:
        payload = notice.action_payload if isinstance(notice.action_payload, Mapping) else {}
        suggested_pid = payload.get("suggested_place_id")
        if isinstance(suggested_pid, str) and suggested_pid:
            place_ids.add(suggested_pid)
    places_by_id: dict[str, Place] = (
        {p.id: p for p in db.query(Place).filter(Place.id.in_(list(place_ids))).all()}
        if place_ids
        else {}
    )

    # Query 6: Batch-load deduplicated check-ins for active members & this trip's items only
    # (never selects checkin_lat / checkin_lng).
    checkins: list[dict[str, Any]] = []
    if itinerary_rows and member_ids:
        checkin_pairs = (
            db.query(ActivityCheckin.itinerary_id, ActivityCheckin.user_id)
            .filter(
                ActivityCheckin.itinerary_id.in_(list(itinerary_by_id.keys())),
                ActivityCheckin.user_id.in_(member_ids),
            )
            .distinct()
            .all()
        )
        seen_pairs: set[tuple[str, str]] = set()
        for iid, uid in checkin_pairs:
            pair = (str(iid), str(uid))
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            checkins.append({
                "trip_id": trip.id,
                "item_id": pair[0],
                "user_id": pair[1],
            })

    # Query 7: Single aggregate query for actual expenses.
    actual_expenses_raw = db.query(func.sum(Expense.amount)).filter(Expense.trip_id == trip.id).scalar()
    actual_expenses_total = Decimal(str(actual_expenses_raw)) if actual_expenses_raw is not None else Decimal(0)

    # Build day-by-day itinerary context reusing BE-02 schedule & BE05.2 selected safe metadata.
    party_size = _party_size(meta, len(member_ids))
    grouped_items: dict[int, list[dict[str, Any]]] = {}
    for row in itinerary_rows:
        place = places_by_id.get(row.place_id) if row.place_id else None
        visit_d = trip_day_date(start_d, row.day_number)
        opening_summary = summarize_day_opening_hours(place, visit_d) if place else None
        hours_eval = (
            evaluate_opening_hours(place, row.start_time, row.end_time, visit_date=visit_d)
            if (place and row.start_time and row.end_time)
            else None
        )
        _, cost_est = (
            estimate_itinerary_stop_cost(place, party_size=party_size, stored_cost=row.estimated_cost)
            if place
            else (None, None)
        )
        grouped_items.setdefault(row.day_number, []).append({
            "trip_id": trip.id,
            "item_id": row.id,
            "place_id": row.place_id,
            "place_name": place.name if place else "Địa điểm không còn trong danh mục",
            "category": place.category if place else None,
            "start_time": row.start_time,
            "end_time": row.end_time,
            "status": row.status,
            "is_indoor": place.is_indoor if place else None,
            "weather_suitability": place.weather_suitability if place else None,
            "has_gps": _coordinates(place) is not None if place else False,
            "opening_status": opening_summary["status"] if opening_summary else "UNKNOWN",
            "opening_hours_today": opening_summary["display"] if opening_summary else "Chưa rõ giờ mở cửa",
            "opening_fits_slot": hours_eval.fits if hours_eval else None,
            "opening_warning": hours_eval.reason if (hours_eval and hours_eval.fits is not True) else None,
            "pricing_model": cost_est.pricing_model if cost_est else "unknown",
            "cost_unit": cost_est.unit if cost_est else "unknown",
            "is_unknown_cost": cost_est.is_unknown if cost_est else True,
            "cost_summary": cost_est.summary_vi if cost_est else "Chưa có thông tin giá",
        })

    days_count = (end_d - start_d).days + 1 if (start_d and end_d and end_d >= start_d) else 0
    if days_count > 0:
        day_numbers = sorted(set(range(1, days_count + 1)) | set(grouped_items.keys()))
    else:
        day_numbers = sorted(grouped_items.keys())

    days: list[dict[str, Any]] = []
    for day_num in day_numbers:
        day_iso = (start_d + timedelta(days=day_num - 1)).isoformat() if start_d else None
        day_type = schedule.day_type(day_num) if schedule is not None else "SIGHTSEEING"
        day_fixed = _safe_fixed_events(schedule.day_fixed_events(day_num)) if schedule is not None else []
        day_windows = (
            schedule.day_activity_windows(day_num)
            if (schedule is not None and schedule.has_constraints)
            else []
        )
        days.append({
            "trip_id": trip.id,
            "day_number": day_num,
            "date": day_iso,
            "day_type": day_type,
            "fixed_events": day_fixed,
            "activity_windows": day_windows,
            "items": grouped_items.get(day_num, []),
        })

    # Filter open, non-stale, verified-checked notices for current user & current itinerary.
    notices: list[dict[str, Any]] = []
    for notice in raw_notices:
        payload = dict(notice.action_payload) if isinstance(notice.action_payload, Mapping) else {}
        if payload.get("trip_id", trip.id) != trip.id:
            continue
        if payload.get("resolved") or payload.get("dismissed"):
            continue

        item_id = payload.get("item_id")
        is_conflict_notice = notice.type in {"WEATHER", "TRAFFIC", "CLOSED"} or item_id is not None
        live_item: Itinerary | None = None
        if isinstance(item_id, str) and item_id:
            live_item = itinerary_by_id.get(item_id)
            if live_item is None:
                # Stale notice referencing a deleted or cross-trip item.
                continue
            if live_item.status in {"COMPLETED", "SKIPPED"}:
                # Item has already finished or been skipped.
                continue
            affected_pid = payload.get("affected_place_id")
            if isinstance(affected_pid, str) and affected_pid and live_item.place_id != affected_pid:
                # Itinerary item was replaced with a different place.
                continue
            payload_start = payload.get("start_time")
            payload_end = payload.get("end_time")
            if isinstance(payload_start, str) and payload_start and live_item.start_time != payload_start:
                # Item time slot changed after the notice was created.
                continue
            if isinstance(payload_end, str) and payload_end and live_item.end_time != payload_end:
                continue
            if start_d is not None:
                item_date = start_d + timedelta(days=live_item.day_number - 1)
                if item_date < local_today:
                    # Historical day's alert is no longer actionable.
                    continue
        elif is_conflict_notice and notice.type in {"WEATHER", "TRAFFIC", "CLOSED"} and item_id is not None:
            continue

        suggested_pid = payload.get("suggested_place_id")
        replacement_place = (
            places_by_id.get(suggested_pid)
            if isinstance(suggested_pid, str) and suggested_pid
            else None
        )
        dest_city_token = (trip.destination_city or "").split(",", 1)[0].strip().casefold()
        repl_city_token = (replacement_place.city or "").split(",", 1)[0].strip().casefold() if replacement_place else ""
        city_ok = (
            not dest_city_token
            or not repl_city_token
            or dest_city_token in repl_city_token
            or repl_city_token in dest_city_token
        )
        is_verified = bool(
            payload.get("verified") is True
            and live_item is not None
            and replacement_place is not None
            and replacement_place.verification_status == "verified"
            and city_ok
        )

        notices.append({
            "trip_id": trip.id,
            "notification_id": str(notice.id),
            "type": notice.type,
            "title": notice.title,
            "message": notice.message,
            "resolved": False,
            "dismissed": False,
            "action_payload": {
                "trip_id": trip.id,
                "item_id": item_id if live_item is not None else None,
                "affected_place_id": payload.get("affected_place_id"),
                "trigger": payload.get("trigger"),
                "suggested_place_id": suggested_pid if is_verified else None,
                "verified": is_verified,
                "resolved": False,
                "dismissed": False,
            },
        })

    # Reuse BE-03 sanitized bookings snapshot (never leaks notes, booking codes, payment, CCCD).
    assistant_bookings = [
        {"trip_id": trip.id, **row}
        for row in build_assistant_bookings_snapshot(logistics).get("bookings", [])
    ]

    budget_reserves = read_budget_reserves_meta(meta)
    budget_summary = _safe_budget_summary(
        trip=trip,
        party_size=party_size,
        itinerary_rows=itinerary_rows,
        places_by_id=places_by_id,
        logistics=logistics,
        actual_expenses_total=actual_expenses_total,
        budget_reserves=budget_reserves,
    )

    return _sanitize_nested({
        "trip_id": trip.id,
        "trip_status": trip.status,
        "revision": revision,
        "party_size": party_size,
        "current_time": local_now.isoformat() if local_now is not None else None,
        "accommodation_required": logistics.get("accommodation_required"),
        "destination": trip.destination_city,
        "origin_city": schedule.origin_city if schedule is not None else None,
        "start_date": start_d.isoformat() if start_d else None,
        "end_date": end_d.isoformat() if end_d else None,
        "days": days,
        "members": members,
        "checkins": checkins,
        "checklist": _safe_checklist_rows(trip, user_id),
        "bookings": assistant_bookings,
        "notices": notices,
        "transportation": _safe_transport_rows(logistics),
        "accommodations": _safe_accommodation_rows(logistics),
        "budget_reserves": format_budget_reserves_public(budget_reserves),
        "budget_summary": budget_summary,
        "current_item_id": current_item_id,
    })


def validate_assistant_proposals(
    proposals: Sequence[AssistantProposal],
    snapshot: Mapping[str, Any],
    trip_id: str,
) -> list[dict[str, Any]]:
    """Verify every proposal returned by assistant_service against authorized snapshot notices.

    Drops any forged, cross-trip, unverified, resolved/dismissed, or mismatched proposal.
    Never applies any proposal automatically.
    """
    if not proposals:
        return []

    valid_item_ids: set[str] = {
        str(item["item_id"])
        for day in snapshot.get("days", [])
        if isinstance(day, Mapping)
        for item in day.get("items", [])
        if isinstance(item, Mapping) and item.get("item_id")
    }
    valid_notices: dict[str, Mapping[str, Any]] = {}
    for notice in snapshot.get("notices", []):
        if not isinstance(notice, Mapping):
            continue
        if notice.get("trip_id") != trip_id:
            continue
        if notice.get("resolved") or notice.get("dismissed"):
            continue
        nid = notice.get("notification_id")
        if nid is not None:
            valid_notices[str(nid)] = notice

    verified_out: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str]] = set()
    for prop in proposals:
        if prop.trip_id != trip_id:
            continue
        notice = valid_notices.get(str(prop.notice_id))
        if notice is None:
            continue
        action = notice.get("action_payload")
        if not isinstance(action, Mapping):
            continue
        if action.get("trip_id", trip_id) != trip_id:
            continue
        if action.get("resolved") or action.get("dismissed"):
            continue
        if action.get("verified") is not True:
            continue
        expected_item = action.get("item_id")
        expected_replacement = action.get("suggested_place_id")
        if (
            not isinstance(expected_item, str)
            or expected_item != prop.item_id
            or expected_item not in valid_item_ids
        ):
            continue
        if not isinstance(expected_replacement, str) or expected_replacement != prop.replacement_place_id:
            continue

        dedup_key = (str(prop.notice_id), prop.item_id, prop.replacement_place_id)
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        verified_out.append({
            "trip_id": trip_id,
            "notice_id": str(prop.notice_id),
            "item_id": prop.item_id,
            "replacement_place_id": prop.replacement_place_id,
            "requires_confirmation": True,
        })

    return verified_out
