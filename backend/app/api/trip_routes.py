"""TripWise planning, group trips, check-in, conflict resolution and finance APIs."""
from __future__ import annotations

import datetime as _dt
import logging
import math
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.core.security import require_ai_rate_limit
from app.database import queries as q
from app.database.connection import get_db
from app.database.models import (
    ActivityCheckin,
    Expense,
    Itinerary,
    Notification,
    Place,
    RouteCluster,
    Trip,
    TripMember,
    User,
)
from app.modules.planning.budget_planner import (
    allocate_budget,
    calculate_balances,
    simplify_debts,
    split_custom,
    split_equal,
)
from app.modules.planning.feasibility_checker import (
    FeasibilityReport,
    _coordinates,
    _minutes,
    check_plan_feasibility,
    evaluate_accommodation_nightly_capacity,
    propose_delayed_schedule,
)
from app.modules.planning.opening_hours_service import (
    evaluate_opening_hours,
    summarize_day_opening_hours,
    trip_day_date,
)
from app.modules.planning.place_cost_service import (
    estimate_itinerary_stop_cost,
    estimate_place_cost,
)
from app.modules.planning.json_schemas import (
    BookingStatusUpdateRequest,
    BudgetReservesUpdateRequest,
    CheckinRequest,
    ChecklistUpdateRequest,
    CreateTripRequest,
    EmptyApply,
    ExpenseRequest,
    FrontendFeedback,
    GenerateTripRequest,
    InviteRequest,
    ManualEdit,
    PlanSubmission,
    ReplanFeedbackRequest,
    ResolveConflictRequest,
    SettlementConfirmRequest,
    TripLogisticsUpdateRequest,
    TripScheduleUpdateRequest,
)
from app.modules.planning.checklist_service import (
    ChecklistError,
    apply_checklist_update,
    format_checklist_public,
)
from app.modules.planning.settlement_service import (
    FinanceError,
    bump_finance_revision,
    compute_expenses_ledger,
    confirm_trip_settlement_impl,
    delete_trip_expense_impl,
    format_settlement_public,
)
from app.modules.planning.logistics_service import (
    BUDGET_RESERVES_META_KEY,
    LOGISTICS_META_KEY,
    LOGISTICS_META_VERSION,
    budget_reserves_fingerprint,
    build_assistant_bookings_snapshot,
    build_bookings_list,
    build_logistics_fixed_events,
    build_logistics_summary_for_ai,
    compute_activity_budget_context,
    compute_logistics_completeness,
    compute_logistics_transfer_checks,
    compute_trip_budget_summary,
    format_accommodation_public,
    format_budget_reserves_public,
    format_transport_public,
    is_food_place,
    merge_checklist_items,
    merge_schedule_fixed_events,
    normalize_accommodations,
    normalize_budget_reserves,
    normalize_transport_legs,
    read_budget_reserves_meta,
    read_logistics_meta,
    recommend_accommodations,
    update_single_booking_status,
)
from app.modules.planning.accommodation_recommender import recommend_trip_accommodation
from app.modules.planning.transport_recommender import recommend_roundtrip_transport
from app.modules.planning.fallback_planner import classify_feasibility_issues, generate_reliable_plan
from app.modules.planning.planning_service import generate_plan
from app.modules.planning.prompts import PlanDraft, format_replan_notice
from app.modules.planning.replanning_engine import propose_replacement
from app.modules.planning.gemini_edit import EditRanking
from app.modules.planning.schedule_constraints import (
    SCHEDULE_META_KEY,
    ResolvedSchedule,
    check_schedule_change_conflicts,
    resolve_schedule_from_meta,
    resolve_trip_schedule,
    schedule_context_for_ai,
    validate_plan_against_schedule,
)
from app.modules.tool_usage.maps_service import (
    CHECKIN_RADIUS_METERS,
    calculate_haversine_meters,
    estimate_route,
    get_route,
)
from app.modules.tool_usage.weather_service import get_daily_forecast
from app.utils.exporter import build_invite_links, export_trip_pdf, generate_invite_qr

logger = logging.getLogger(__name__)
router = APIRouter()
LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
LOGISTICS_PREFS_META_KEY = "_logistics_preferences"
GENERATION_META_KEY = "_generation"
_DEFAULT_GENERATE_PLAN = generate_plan
BUDGET_LABELS = {
    "accommodation": "Lưu trú",
    "transport": "Di chuyển",
    "food": "Ăn uống",
    "tickets": "Vé tham quan",
    "activities": "Hoạt động / cà phê",
    "contingency": "Dự phòng",
}
FE_BUDGET_KEYS = {"activities": "shopping_cafe"}
ROUTING_PROVIDER_LABELS = {
    "google_routes": "Google Routes",
    "tomtom_routes": "TomTom Routing",
}


@dataclass(frozen=True)
class _PlaceSnapshot:
    """Detached immutable Place copy safe to use outside database transactions."""

    id: str
    name: str
    city: str | None
    category: str | None
    address: str | None
    latitude: float | None
    longitude: float | None
    open_time: str | None
    close_time: str | None
    avg_duration_mins: int | None
    ticket_price: float | None
    is_indoor: bool | None
    cultural_note: str | None
    tags: tuple[str, ...]
    image_url: str | None
    cover_image_url: str | None
    rating_score: float | None
    verification_status: str | None
    opening_hours_raw: str | None = None
    opening_schedule: dict[str, Any] | None = None
    price_metadata: dict[str, Any] | None = None
    weather_suitability: str | None = None
    source_type: str | None = None
    verified_at: datetime | None = None
    route_cluster: dict[str, Any] | None = None

    @classmethod
    def from_orm(cls, place: Place) -> "_PlaceSnapshot":
        raw_sched = getattr(place, "opening_schedule", None)
        raw_price = getattr(place, "price_metadata", None)
        return cls(
            id=place.id,
            name=place.name,
            city=place.city,
            category=place.category,
            address=place.address,
            latitude=float(place.latitude) if place.latitude is not None else None,
            longitude=float(place.longitude) if place.longitude is not None else None,
            open_time=place.open_time,
            close_time=place.close_time,
            avg_duration_mins=place.avg_duration_mins,
            ticket_price=float(place.ticket_price) if place.ticket_price is not None else None,
            is_indoor=place.is_indoor,
            cultural_note=place.cultural_note,
            tags=tuple(place.tags or ()),
            image_url=place.image_url,
            cover_image_url=place.cover_image_url,
            rating_score=float(place.rating_score) if place.rating_score is not None else None,
            verification_status=place.verification_status,
            opening_hours_raw=getattr(place, "opening_hours_raw", None),
            opening_schedule=dict(raw_sched) if isinstance(raw_sched, dict) else None,
            price_metadata=dict(raw_price) if isinstance(raw_price, dict) else None,
            weather_suitability=getattr(place, "weather_suitability", None),
            source_type=getattr(place, "source_type", None),
            verified_at=getattr(place, "verified_at", None),
        )


@dataclass(frozen=True)
class _ItinerarySnapshot:
    """Detached immutable Itinerary row snapshot for external API processing."""

    id: str
    place_id: str | None
    day_number: int
    order_index: int
    start_time: str | None
    end_time: str | None
    status: str | None
    ai_reason: str | None
    estimated_cost: float | None = None

    @classmethod
    def from_orm(cls, row: Itinerary) -> "_ItinerarySnapshot":
        return cls(
            id=row.id,
            place_id=row.place_id,
            day_number=row.day_number,
            order_index=row.order_index,
            start_time=row.start_time,
            end_time=row.end_time,
            status=row.status,
            ai_reason=row.ai_reason,
            estimated_cost=float(row.estimated_cost) if row.estimated_cost is not None else None,
        )


@dataclass(frozen=True)
class _NoticeSnapshot:
    """Detached immutable Notification snapshot for Smart Notice recovery checks."""

    id: int
    user_id: str
    type: str
    action_payload: dict[str, Any]

    @classmethod
    def from_orm(cls, notice: Notification) -> "_NoticeSnapshot":
        return cls(
            id=notice.id,
            user_id=notice.user_id,
            type=notice.type,
            action_payload=dict(notice.action_payload or {}),
        )


def _error(status_code: int, message: str, **extra):
    raise HTTPException(status_code, detail={"message": message, **extra} if extra else message)


def _user_id(user: User | str) -> str:
    return user if isinstance(user, str) else user.id


def _get_trip(db: Session, trip_id: str, user: User | str, *, lock: bool = False, dates: bool = True) -> Trip:
    uid = _user_id(user)
    if not q.is_user_in_trip(db, uid, trip_id):
        _error(404, "Không tìm thấy chuyến đi")
    trip = q.lock_trip(db, trip_id) if lock else db.get(Trip, trip_id)
    if trip is None:
        _error(404, "Không tìm thấy chuyến đi")
    if dates:
        _trip_dates(trip)
    return trip


def _owner(trip: Trip, user: User | str):
    if trip.owner_id != _user_id(user):
        _error(403, "Chỉ chủ chuyến đi được thực hiện thao tác này")


def _editable(trip: Trip):
    if trip.status == "COMPLETED":
        _error(409, "Chuyến đi đã kết thúc")


def _as_date(value: Any) -> date:
    """Normalize PostgreSQL DATE, SQLite naive datetime, or aware datetime to a Vietnam calendar date."""
    if isinstance(value, _dt.datetime):
        if value.tzinfo is not None:
            return value.astimezone(LOCAL_TZ).date()
        return value.date()
    if isinstance(value, _dt.date) and not isinstance(value, bool):
        return value
    raise ValueError("Ngày không hợp lệ")


def _trip_dates(trip: Trip) -> tuple[date, date]:
    if trip.start_date is None or trip.end_date is None:
        _error(422, "Chuyến đi chưa có ngày hợp lệ")
    try:
        start = _as_date(trip.start_date)
        end = _as_date(trip.end_date)
    except ValueError:
        _error(422, "Ngày của chuyến đi không hợp lệ")
    return start, end


def _days_count(trip: Trip) -> int:
    start, end = _trip_dates(trip)
    return _days_count_from_dates(start, end)


def _days_count_from_dates(start: date, end: date) -> int:
    count = (end - start).days + 1
    if not 1 <= count <= 30:
        _error(422, "Chuyến đi phải từ 1 đến 30 ngày")
    return count


def _member_ids(db: Session, trip: Trip) -> list[str]:
    return [m["user_id"] for m in q.list_trip_members(db, trip)]


def _meta(trip: Trip) -> dict:
    return dict(trip.budget_breakdown or {})


def _revision(trip: Trip) -> int:
    try:
        return int(_meta(trip).get("_revision", 1))
    except (TypeError, ValueError):
        return 1


def _party_size(db: Session, trip: Trip, requested: int = 1) -> int:
    return max(1, len(_member_ids(db, trip)), int(_meta(trip).get("_party_size", 1)), requested)


def _effective_generate_party_size(db: Session, trip: Trip, payload: GenerateTripRequest) -> int:
    """Honor explicit party_size updates (both increases and decreases down to actual joined members)."""
    if "party_size" in payload.model_fields_set:
        return max(1, len(_member_ids(db, trip)), int(payload.party_size))
    return _party_size(db, trip)


def _store_meta(trip: Trip, **data):
    # JSON columns are reassigned, not mutated in place (SQLAlchemy change tracking).
    trip.budget_breakdown = {**_meta(trip), **data}


def _itinerary_fingerprint(rows: list[Itinerary]) -> tuple[tuple[Any, ...], ...]:
    return tuple(
        (r.id, r.place_id, r.day_number, r.order_index, r.start_time, r.end_time, r.status)
        for r in rows
    )


def _city(city: str) -> str:
    # The catalog is seeded as Đà Lạt while FE sends Đà Lạt, Lâm Đồng.
    return city.split(",", 1)[0].strip()


def _iso(dt: datetime | date | None) -> str | None:
    if dt is None:
        return None
    if isinstance(dt, _dt.datetime):
        return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt).isoformat()
    if isinstance(dt, _dt.date) and not isinstance(dt, bool):
        return dt.isoformat()
    raise ValueError("Thời gian không hợp lệ")


def _routing_provider_label(source: str | None) -> str:
    return ROUTING_PROVIDER_LABELS.get(source or "", "Dịch vụ bản đồ")


def _place_category(p: Place | _PlaceSnapshot) -> str:
    label = (p.category or "").casefold()
    for patterns, category in [
        (("hotel", "homestay", "lưu trú", "khách sạn", "stay /", "villa", "resort", "cabin", "bungalow"), "accommodation"),
        (("cà phê", "cafe", "café", "coffee", "shopping", "mua sắm"), "shopping_cafe"),
        (("food", "ẩm thực", "nhà hàng", "quán nướng", "quán ăn", "lẩu", "quán chay"), "food"),
        (("culture", "văn hóa", "kiến trúc"), "culture"),
        (("nature", "thiên nhiên"), "nature"),
    ]:
        if any(s in label for s in patterns):
            return category
    return "tickets"


def place_public(p: Place | _PlaceSnapshot, *, visit_date: date | None = None) -> dict:
    """Frontend names plus raw catalog category & BE05.2 optional metadata; never fabricate GPS or cost."""
    open_summary = summarize_day_opening_hours(p, visit_date)
    legacy_hours = f"{p.open_time} - {p.close_time}" if p.open_time and p.close_time else None
    display_hours = legacy_hours or (open_summary["display"] if open_summary["status"] != "UNKNOWN" else None)
    cost_est = estimate_place_cost(p, party_size=1)
    return {
        "place_id": p.id,
        "place_name": p.name,
        "category": _place_category(p),
        "source_category": p.category,
        "address": p.address,
        "latitude": p.latitude,
        "longitude": p.longitude,
        "has_gps": _coordinates(p) is not None,
        "estimated_cost": float(cost_est.known_exact) if (cost_est.known_exact is not None and not cost_est.is_lodging_rate) else (float(p.ticket_price) if p.ticket_price is not None else None),
        "opening_hours": display_hours,
        "opening_hours_raw": getattr(p, "opening_hours_raw", None),
        "opening_schedule_summary": open_summary,
        "rating": float(p.rating_score) if p.rating_score is not None else None,
        "is_indoor": p.is_indoor,
        "weather_suitability": getattr(p, "weather_suitability", None),
        "cost_estimate": cost_est.as_public_dict(),
        "verification_status": getattr(p, "verification_status", None),
        "cultural_note": p.cultural_note,
        "image_url": p.cover_image_url or p.image_url,
    }


def _all_places(db: Session, ids: set[str], city: str | None = None, verified: bool = False) -> dict[str, Place]:
    if not ids:
        return {}
    query = db.query(Place).filter(Place.id.in_(ids))
    if verified:
        query = query.filter(Place.verification_status == "verified")
    if city:
        query = query.filter(Place.city.ilike(f"%{_city(city)}%"))
    return {p.id: p for p in query.all()}


def _get_verified_places(db: Session, place_ids: set[str], city: str) -> dict[str, Place]:
    return _all_places(db, place_ids, city, True)


def _plan_days(plan: PlanDraft) -> list[list[dict[str, Any]]]:
    return [[s.model_dump() for s in d.stops] for d in plan.days]


def _trip_schedule(trip: Trip) -> ResolvedSchedule | None:
    if trip.start_date is None or trip.end_date is None:
        return None
    try:
        start_d, end_d = _trip_dates(trip)
    except HTTPException:
        return None
    try:
        return resolve_schedule_from_meta(_meta(trip), start_date=start_d, end_date=end_d)
    except ValueError as exc:
        _error(422, str(exc))


def _schedule_from_create_payload(
    payload: CreateTripRequest,
    start_d: date,
    end_d: date,
    *,
    extra_fixed_events: list[dict[str, Any]] | None = None,
) -> ResolvedSchedule:
    fixed = [e.model_dump() for e in payload.fixed_events]
    if extra_fixed_events:
        fixed = merge_schedule_fixed_events(fixed, extra_fixed_events)
    try:
        return resolve_trip_schedule(
            start_date=start_d,
            end_date=end_d,
            origin_city=payload.origin_city,
            fixed_events=fixed,
            transport_only_days=payload.transport_only_days,
            client_activity_windows=payload.activity_windows,
        )
    except ValueError as exc:
        _error(422, str(exc))


def _logistics_from_create_payload(
    db: Session,
    payload: CreateTripRequest,
    start_d: date,
    end_d: date,
    destination_city: str,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    if not payload.transportation and not payload.accommodations and payload.accommodation_required is None:
        return None, []
    place_ids = {a.place_id for a in payload.accommodations if a.place_id}
    catalog_places = _get_verified_places(db, place_ids, destination_city) if place_ids else {}
    try:
        norm_t = normalize_transport_legs(
            payload.transportation,
            start_date=start_d,
            end_date=end_d,
            default_party_size=payload.num_people,
        )
        norm_a = normalize_accommodations(
            payload.accommodations,
            start_date=start_d,
            end_date=end_d,
            default_party_size=payload.num_people,
            catalog_places=catalog_places,
        )
        logi_events = build_logistics_fixed_events(norm_t, norm_a, start_date=start_d, end_date=end_d)
    except ValueError as exc:
        _error(422, str(exc))
    logistics_meta = {
        "version": LOGISTICS_META_VERSION,
        "transportation": norm_t,
        "accommodations": norm_a,
        "accommodation_required": payload.accommodation_required,
    }
    return logistics_meta, logi_events


def _resolve_generation_logistics_and_schedule(
    *,
    destination_city: str,
    start_date: date,
    end_date: date,
    party_size: int,
    total_budget: Decimal | float | int,
    origin_city: str | None,
    existing_logistics: dict[str, Any] | None,
    existing_schedule: ResolvedSchedule | None,
    preferences: dict[str, Any] | None,
    known_places: dict[str, _PlaceSnapshot],
    explicit_transport_only_days: list[int] | None = None,
    client_activity_windows: list[Any] | None = None,
    budget_reserves: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, ResolvedSchedule, list[str], float | None, dict[str, Any] | None, dict[str, Any]]:
    """Resolve missing intercity transport and lodging during trip generation without overriding user data."""
    existing_t = list((existing_logistics or {}).get("transportation") or [])
    existing_a = list((existing_logistics or {}).get("accommodations") or [])
    accom_req = (existing_logistics or {}).get("accommodation_required")
    existing_fixed = existing_schedule.serialized_fixed_events() if existing_schedule is not None else []
    prefs = dict(preferences or {})

    t_res = recommend_roundtrip_transport(
        origin_city=origin_city,
        destination_city=destination_city,
        start_date=start_date,
        end_date=end_date,
        party_size=party_size,
        existing_transportation=existing_t,
        existing_fixed_events=existing_fixed,
        preferences=prefs,
        budget_vnd=float(total_budget) if total_budget else None,
    )
    if t_res.status == "TRIP_TOO_SHORT":
        _error(
            422,
            t_res.warnings[0] if t_res.warnings else "Thời lượng chuyến đi quá ngắn cho lịch trình di chuyển này.",
            code="TRIP_TOO_SHORT",
            recommendations=t_res.as_summary_dict(),
        )

    try:
        norm_t = (
            normalize_transport_legs(
                t_res.transportation,
                start_date=start_date,
                end_date=end_date,
                default_party_size=party_size,
            )
            if t_res.transportation
            else []
        )
    except ValueError as exc:
        _error(422, str(exc))

    transport_min_total = 0.0
    for leg in norm_t:
        if leg.get("booking_status") == "CANCELLED":
            continue
        if leg.get("total_cost_min") is not None:
            transport_min_total += float(leg["total_cost_min"])
        elif leg.get("total_cost") is not None:
            transport_min_total += float(leg["total_cost"])

    total_budget_f = float(total_budget or 0)
    rem_for_stay = max(0.0, total_budget_f - transport_min_total) if total_budget_f > 0 else None

    sightseeing_snaps = [
        p for p in known_places.values()
        if _place_category(p) != "accommodation"
    ]
    a_res = recommend_trip_accommodation(
        destination_city=destination_city,
        start_date=start_date,
        end_date=end_date,
        party_size=party_size,
        db_places_by_id=known_places,
        sightseeing_places=sightseeing_snaps,
        outbound_arrival_at=t_res.outbound_arrival_at,
        return_departure_at=t_res.return_departure_at,
        return_meeting_at=t_res.return_meeting_at,
        outbound_buffer_after_mins=t_res.outbound_buffer_after_mins,
        existing_accommodations=existing_a,
        existing_fixed_events=existing_fixed,
        accommodation_required=accom_req,
        preferences=prefs,
        remaining_budget_vnd=rem_for_stay,
    )
    if a_res.status == "SCHEDULE_CONFLICT":
        _error(
            422,
            a_res.warnings[-1]
            if a_res.warnings
            else "Lịch nhận/trả phòng xung đột với giờ di chuyển hiện tại. Vui lòng điều chỉnh giờ xe hoặc xác nhận trực tiếp với nơi lưu trú.",
            code="LOGISTICS_TIME_CONFLICT",
            reason_code="CHECKIN_CHECKOUT_CONFLICT",
            recommendations={
                "transport": t_res.as_summary_dict(),
                "accommodation": a_res.as_summary_dict(),
            },
        )
    if a_res.status == "INSUFFICIENT_CAPACITY":
        extra_cap_fields: dict[str, Any] = {
            "code": "INSUFFICIENT_ACCOMMODATION_CAPACITY",
            "reason_code": a_res.reason_code or "ACCOMMODATION_CAPACITY_INSUFFICIENT",
            "recommendations": {
                "transport": t_res.as_summary_dict(),
                "accommodation": a_res.as_summary_dict(),
            },
        }
        if a_res.recommended_rooms is not None:
            extra_cap_fields["recommended_rooms"] = a_res.recommended_rooms
        _error(
            422,
            a_res.warnings[-1]
            if a_res.warnings
            else f"Số phòng đã chọn chưa đủ sức chứa cho {party_size} khách. Vui lòng tăng số phòng hoặc đổi nơi lưu trú khác.",
            **extra_cap_fields,
        )

    try:
        norm_a = (
            normalize_accommodations(
                a_res.accommodations,
                start_date=start_date,
                end_date=end_date,
                default_party_size=party_size,
                catalog_places=known_places,
            )
            if a_res.accommodations
            else []
        )
    except ValueError as exc:
        _error(422, str(exc))

    stay_min_total = 0.0
    for stay in norm_a:
        if stay.get("booking_status") == "CANCELLED":
            continue
        if stay.get("total_cost_min") is not None:
            stay_min_total += float(stay["total_cost_min"])
        elif stay.get("total_cost") is not None:
            stay_min_total += float(stay["total_cost"])

    logi_events = build_logistics_fixed_events(norm_t, norm_a, start_date=start_date, end_date=end_date)
    merged_fixed = merge_schedule_fixed_events(existing_fixed, logi_events)

    if existing_schedule is not None and merged_fixed == existing_fixed and existing_schedule.origin_city == origin_city:
        resolved_schedule = existing_schedule
    else:
        try:
            resolved_schedule = resolve_trip_schedule(
                start_date=start_date,
                end_date=end_date,
                origin_city=origin_city,
                fixed_events=merged_fixed,
                transport_only_days=explicit_transport_only_days,
                client_activity_windows=client_activity_windows,
            )
        except ValueError as exc:
            if client_activity_windows is not None:
                try:
                    resolved_schedule = resolve_trip_schedule(
                        start_date=start_date,
                        end_date=end_date,
                        origin_city=origin_city,
                        fixed_events=merged_fixed,
                        transport_only_days=explicit_transport_only_days,
                        client_activity_windows=None,
                    )
                except ValueError as inner:
                    has_confirmed = any(x.get("booking_status") == "CONFIRMED" for x in [*norm_t, *norm_a])
                    _error(
                        422,
                        str(inner),
                        code="CONFIRMED_BOOKING_TIME_CONFLICT" if has_confirmed else "LOGISTICS_TIME_CONFLICT",
                    )
            else:
                has_confirmed = any(x.get("booking_status") == "CONFIRMED" for x in [*norm_t, *norm_a])
                _error(
                    422,
                    str(exc),
                    code="CONFIRMED_BOOKING_TIME_CONFLICT" if has_confirmed else "LOGISTICS_TIME_CONFLICT",
                )

    extra_warnings: list[str] = []
    for w in [*t_res.warnings, *a_res.warnings]:
        if w and w not in extra_warnings:
            extra_warnings.append(w)

    recommendations_payload = {
        "transport": t_res.as_summary_dict(),
        "accommodation": a_res.as_summary_dict(),
    }
    has_logistics_data = bool(
        existing_logistics is not None
        or norm_t
        or norm_a
        or origin_city is not None
        or preferences is not None
        or t_res.status in ("MODE_UNAVAILABLE", "ROUTE_UNAVAILABLE", "SCHEDULE_UNAVAILABLE", "MISSING_ORIGIN")
        or a_res.status in ("RECOMMENDED", "INSUFFICIENT_DATA")
    )
    resolved_logistics: dict[str, Any] | None = (
        {
            "version": LOGISTICS_META_VERSION,
            "transportation": norm_t,
            "accommodations": norm_a,
            "accommodation_required": accom_req,
            "recommendations": recommendations_payload,
        }
        if has_logistics_data
        else None
    )

    activity_budget_ctx = compute_activity_budget_context(
        total_budget=total_budget_f,
        party_size=party_size,
        logistics=resolved_logistics or {"transportation": norm_t, "accommodations": norm_a},
        budget_reserves=budget_reserves,
    )
    remaining_for_activities: float | None = (
        float(activity_budget_ctx["remaining_max_vnd"])
        if (norm_t or norm_a or budget_reserves is not None or total_budget_f == 0)
        else (float(total_budget_f) if total_budget_f > 0 else None)
    )
    logistics_summary_for_ai = build_logistics_summary_for_ai(
        resolved_logistics or {"transportation": norm_t, "accommodations": norm_a}
    )

    return (
        resolved_logistics,
        resolved_schedule,
        extra_warnings,
        remaining_for_activities,
        logistics_summary_for_ai,
        activity_budget_ctx,
    )


def _submission_to_plan(payload: PlanSubmission | ManualEdit, schedule: ResolvedSchedule | None) -> PlanDraft:
    transport = schedule.transport_only_days if (schedule is not None and schedule.has_constraints) else None
    try:
        return payload.as_plan(transport_only_days=transport)
    except ValueError as exc:
        raw = str(exc)
        if "A sightseeing day must contain at least one stop" in raw:
            _error(422, "Mỗi ngày tham quan cần có ít nhất 1 địa điểm (trừ ngày chỉ di chuyển).")
        if "A transport-only day cannot contain sightseeing stops" in raw:
            _error(422, "Ngày chỉ di chuyển cố định không thể thêm điểm tham quan.")
        if "Stops must be chronological and must not overlap" in raw:
            _error(422, "Các điểm dừng trong ngày phải theo thứ tự thời gian và không được trùng giờ.")
        if "A stop must end after it starts on the same day" in raw:
            _error(422, "Giờ kết thúc phải sau giờ bắt đầu trong cùng một ngày.")
        _error(422, f"Lịch trình không hợp lệ với cấu trúc ngày của chuyến đi: {exc}")


def _all_transport_plan(schedule: ResolvedSchedule) -> PlanDraft:
    return PlanDraft.model_validate(
        {"days": [{"day_number": d, "stops": []} for d in range(1, schedule.days_count + 1)]},
        context={"transport_only_days": set(schedule.transport_only_days)},
    )


def _stored_plan(
    rows: list[Itinerary | _ItinerarySnapshot],
    *,
    days_count: int | None = None,
    transport_only_days: tuple[int, ...] | list[int] | set[int] | None = None,
    allow_all_transport: bool = False,
) -> PlanDraft:
    days: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        days.setdefault(row.day_number, []).append({
            "place_id": row.place_id,
            "start_time": row.start_time,
            "end_time": row.end_time,
            "ai_reason": row.ai_reason or "Điểm đến đã lưu.",
        })
    transport_set = set(transport_only_days or ())
    if transport_set and days_count is not None:
        all_transport = transport_set == set(range(1, days_count + 1))
        if not rows and not (allow_all_transport and all_transport):
            _error(409, "Chuyến đi chưa có lịch trình")
        payload_days = [
            {"day_number": n, "stops": days.get(n, [])}
            for n in range(1, days_count + 1)
        ]
        try:
            return PlanDraft.model_validate(
                {"days": payload_days},
                context={"transport_only_days": transport_set},
            )
        except ValueError:
            _error(409, "Lịch trình đang lưu không hợp lệ")
    if not days:
        _error(409, "Chuyến đi chưa có lịch trình")
    try:
        return PlanDraft.model_validate({"days": [{"day_number": n, "stops": s} for n, s in sorted(days.items())]})
    except ValueError:
        _error(409, "Lịch trình đang lưu không hợp lệ")


def _candidate_payload(p: Place | _PlaceSnapshot) -> dict[str, Any]:
    d = place_public(p)
    d.update({
        "id": p.id,
        "name": p.name,
        "city": p.city,
        "category": p.category,
        "open_time": p.open_time,
        "close_time": p.close_time,
        "opening_hours_raw": getattr(p, "opening_hours_raw", None),
        "opening_schedule": getattr(p, "opening_schedule", None),
        "ticket_price": p.ticket_price,
        "price_metadata": getattr(p, "price_metadata", None),
        "weather_suitability": getattr(p, "weather_suitability", None),
        "avg_duration_mins": p.avg_duration_mins,
        "tags": list(p.tags or ()),
        "rating_score": float(p.rating_score) if p.rating_score is not None else None,
        "verification_status": p.verification_status,
        "source_type": getattr(p, "source_type", None),
        "verified_at": _iso(getattr(p, "verified_at", None)),
    })
    route_cluster = getattr(p, "route_cluster", None)
    if isinstance(route_cluster, dict) and route_cluster.get("cluster_id"):
        d["route_cluster"] = route_cluster
    return d


def _format_day_weather(forecast: dict[str, Any] | None) -> dict[str, Any] | None:
    """Format fetched weather data without fabricating missing temperatures or rain probabilities."""
    if not forecast or not isinstance(forecast, dict):
        return None
    if not forecast.get("available"):
        return {
            "date": forecast.get("date"),
            "available": False,
            "rain_probability_percent": None,
            "reason": forecast.get("reason"),
        }
    out_weather: dict[str, Any] = {
        "date": forecast.get("date"),
        "available": True,
        "rain_probability_percent": forecast.get("rain_probability_percent"),
        "min_temperature_c": forecast.get("min_temperature_c"),
        "max_temperature_c": forecast.get("max_temperature_c"),
        "temp_min_c": forecast.get("min_temperature_c"),
        "temp_max_c": forecast.get("max_temperature_c"),
        "summary": forecast.get("summary"),
        "condition": forecast.get("summary"),
    }
    if "rain_samples" in forecast and isinstance(forecast.get("rain_samples"), list):
        out_weather["rain_samples"] = list(forecast["rain_samples"])
    return out_weather


def _make_route_provider(route_cache: dict[tuple[tuple[float, float], tuple[float, float], str], dict[str, Any]] | None = None):
    async def _provider(origin: tuple[float, float], destination: tuple[float, float], mode: str = "driving") -> dict[str, Any]:
        cache_key = (origin, destination, mode)
        if route_cache is not None and cache_key in route_cache:
            return route_cache[cache_key]
        leg = await get_route(origin, destination, mode)
        if route_cache is not None:
            route_cache[cache_key] = leg
        return leg

    return _provider


async def _get_forecasts(
    start_date: date,
    end_date: date,
    places: list[Any],
    *,
    forecast_cache: dict[tuple[float, float, date, date], list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    try:
        start = _as_date(start_date)
        end = _as_date(end_date)
    except ValueError:
        return []
    if (end - start).days < 0:
        return []

    coords: list[tuple[float, float]] = []
    for p in places:
        if p.latitude is None or p.longitude is None:
            continue
        try:
            lat, lng = float(p.latitude), float(p.longitude)
            if math.isfinite(lat) and math.isfinite(lng) and -90 <= lat <= 90 and -180 <= lng <= 180:
                coords.append((lat, lng))
        except (TypeError, ValueError):
            continue
    if not coords:
        return []

    avg_lat = sum(x[0] for x in coords) / len(coords)
    avg_lng = sum(x[1] for x in coords) / len(coords)
    cache_key = (round(avg_lat, 4), round(avg_lng, 4), start, end)
    if forecast_cache is not None and cache_key in forecast_cache:
        return forecast_cache[cache_key]

    provider_end = min(end, start + timedelta(days=15))
    try:
        fetched = await get_daily_forecast(avg_lat, avg_lng, start, provider_end)
    except (HTTPException, ValueError, httpx.HTTPError, TimeoutError):
        fetched = [
            {
                "date": (start + timedelta(days=i)).isoformat(),
                "available": False,
                "rain_probability_percent": None,
                "reason": "OpenWeather hiện không khả dụng",
            }
            for i in range((provider_end - start).days + 1)
        ]

    result = list(fetched)
    if end > provider_end:
        extra_day = provider_end + timedelta(days=1)
        while extra_day <= end:
            result.append({
                "date": extra_day.isoformat(),
                "available": False,
                "rain_probability_percent": None,
                "reason": "Ngày này nằm ngoài khoảng dự báo của nhà cung cấp",
            })
            extra_day += timedelta(days=1)

    if forecast_cache is not None:
        forecast_cache[cache_key] = result
    return result


async def _check_plan_snapshot(
    plan: PlanDraft,
    places: dict[str, Any],
    *,
    start_date: date,
    end_date: date,
    total_budget: float,
    party_size: int,
    forecasts: list[dict[str, Any]] | None = None,
    incident: bool = False,
    unchanged_visits: frozenset = frozenset(),
    schedule: ResolvedSchedule | None = None,
    logistics: dict[str, Any] | None = None,
    budget_reserves: dict[str, Any] | None = None,
    user_notes: str | None = None,
    forecast_cache: dict[tuple[float, float, date, date], list[dict[str, Any]]] | None = None,
    route_cache: dict[tuple[tuple[float, float], tuple[float, float], str], dict[str, Any]] | None = None,
):
    if len(plan.days) != _days_count_from_dates(start_date, end_date):
        _error(422, "Số ngày lịch trình không khớp chuyến đi")
    plan_days = _plan_days(plan)
    if schedule is not None and schedule.is_all_transport_only:
        schedule_issues = validate_plan_against_schedule(plan_days, schedule)
        if schedule_issues:
            return FeasibilityReport(False, False, schedule_issues, [], 0.0, 0.0, 0), []
        fixed_only_hc: dict[str, Any] = {
            "weather_conflicts_are_warnings": incident,
            "activity_windows": schedule.flat_activity_windows(),
            "fixed_events": schedule.serialized_fixed_events(),
        }
        if budget_reserves is not None:
            fixed_only_hc["budget_reserves"] = budget_reserves
        if logistics is not None:
            fixed_only_hc["logistics"] = logistics
            ab = compute_activity_budget_context(
                total_budget=total_budget,
                party_size=party_size,
                logistics=logistics,
                budget_reserves=budget_reserves,
            )
            if ab["logistics_cost_status"] != "NONE":
                fixed_only_hc["has_logistics_budget"] = True
                fixed_only_hc["logistics_min_cost"] = ab["logistics_min_vnd"]
                fixed_only_hc["logistics_max_cost"] = ab["logistics_max_vnd"]
                fixed_only_hc["logistics_has_unknown"] = ab["has_unknown_logistics_costs"]
                fixed_only_hc["logistics_has_lower_bound"] = ab["has_lower_bound_logistics_costs"]
                fixed_only_hc["logistics_has_strict_lower_bound"] = ab["has_strict_lower_bound_logistics_costs"]
                fixed_only_hc["managed_accommodation_place_ids"] = ab["managed_accommodation_place_ids"]
        fixed_report = await check_plan_feasibility(
            plan_days,
            places,
            start_date=start_date,
            total_budget=total_budget,
            party_size=party_size,
            forecasts=[],
            route_provider=_make_route_provider(route_cache),
            hard_constraints=fixed_only_hc,
        )
        if not any("chỉ có lịch di chuyển" in w.lower() or "toàn bộ chuyến đi" in w.lower() for w in fixed_report.warnings):
            fixed_report.warnings.insert(
                0,
                "Toàn bộ chuyến đi là lịch di chuyển cố định; chưa có khung giờ trống cho hoạt động tham quan.",
            )
        return fixed_report, []
    if forecasts is None:
        forecasts = await _get_forecasts(start_date, end_date, list(places.values()), forecast_cache=forecast_cache)
    hard_constraints: dict[str, Any] = {
        "weather_conflicts_are_warnings": incident,
        "enforce_daily_cutoff": True,
        "user_notes": user_notes or "",
        "unchanged_visits": unchanged_visits,
    }
    if schedule is not None and schedule.has_constraints:
        hard_constraints["activity_windows"] = schedule.flat_activity_windows()
        hard_constraints["fixed_events"] = schedule.serialized_fixed_events()
        hard_constraints["has_explicit_client_activity_windows"] = schedule.client_activity_windows is not None
    if budget_reserves is not None:
        hard_constraints["budget_reserves"] = budget_reserves
    if logistics is not None:
        hard_constraints["logistics"] = logistics
        ab = compute_activity_budget_context(
            total_budget=total_budget,
            party_size=party_size,
            logistics=logistics,
            budget_reserves=budget_reserves,
        )
        if ab["logistics_cost_status"] != "NONE":
            hard_constraints["has_logistics_budget"] = True
            hard_constraints["logistics_min_cost"] = ab["logistics_min_vnd"]
            hard_constraints["logistics_max_cost"] = ab["logistics_max_vnd"]
            hard_constraints["logistics_has_unknown"] = ab["has_unknown_logistics_costs"]
            hard_constraints["logistics_has_lower_bound"] = ab["has_lower_bound_logistics_costs"]
            hard_constraints["logistics_has_strict_lower_bound"] = ab["has_strict_lower_bound_logistics_costs"]
            hard_constraints["managed_accommodation_place_ids"] = ab["managed_accommodation_place_ids"]
    report = await check_plan_feasibility(
        plan_days,
        places,
        start_date=start_date,
        total_budget=total_budget,
        party_size=party_size,
        forecasts=forecasts,
        route_provider=_make_route_provider(route_cache),
        hard_constraints=hard_constraints,
    )
    if schedule is not None and schedule.has_constraints:
        schedule_issues = validate_plan_against_schedule(
            plan_days,
            schedule,
            user_notes=user_notes,
            enforce_daily_cutoff=True,
        )
        if schedule_issues:
            report.issues = list(dict.fromkeys([*report.issues, *schedule_issues]))
            report.feasible = False
    return report, forecasts


async def _check_plan(
    db: Session,
    trip: Trip,
    plan: PlanDraft,
    party_size: int,
    *,
    forecasts=None,
    incident: bool = False,
    forecast_cache: dict[tuple[float, float, date, date], list[dict[str, Any]]] | None = None,
    route_cache: dict[tuple[tuple[float, float], tuple[float, float], str], dict[str, Any]] | None = None,
):
    start_d, end_d = _trip_dates(trip)
    if len(plan.days) != _days_count_from_dates(start_d, end_d):
        _error(422, "Số ngày lịch trình không khớp chuyến đi")
    ids = {s.place_id for d in plan.days for s in d.stops}
    places = _get_verified_places(db, ids, trip.destination_city or "")
    report, _ = await _check_plan_snapshot(
        plan,
        places,
        start_date=start_d,
        end_date=end_d,
        total_budget=float(trip.total_budget or 0),
        party_size=party_size,
        forecasts=forecasts,
        incident=incident,
        schedule=_trip_schedule(trip),
        logistics=read_logistics_meta(_meta(trip)) if LOGISTICS_META_KEY in _meta(trip) else None,
        budget_reserves=read_budget_reserves_meta(_meta(trip)),
        user_notes=str(_meta(trip).get("_notes") or ""),
        forecast_cache=forecast_cache,
        route_cache=route_cache,
    )
    return report, places


def _require_feasible(report):
    if not report.feasible:
        _error(409, "Lịch trình không khả thi", issues=report.issues)


def _require_draft_feasible(
    report: FeasibilityReport,
    *,
    plan: PlanDraft,
    selected_snaps: dict[str, _PlaceSnapshot],
    activity_budget: dict[str, Any] | None = None,
) -> None:
    """Reject AI drafts with hard structural/routing/hours/activity-budget violations before writing to DB."""
    if any(s.place_id not in selected_snaps for d in plan.days for s in d.stops):
        _error(422, "AI trả về địa điểm không hợp lệ")
    if report.feasible:
        return
    # Allow saving a DRAFT with clear warnings ONLY when pre-existing logistics alone already exceed budget
    # and the AI's planned activities themselves have zero known cost (no other hard violations).
    if activity_budget and activity_budget.get("logistics_exceeds_budget") and report._activities_confirmed_free:
        non_budget_issues = [
            msg for msg in report.issues
            if "ngân sách" not in msg.casefold()
        ]
        if not non_budget_issues:
            for msg in report.issues:
                if msg not in report.warnings:
                    report.warnings.append(msg)
            return
    _error(422, "Lịch trình AI đề xuất vi phạm ràng buộc khả thi.", issues=report.issues)


def _classify_warning(message: str, *, is_blocking: bool) -> tuple[str, str, str]:
    """Return (category, title, specific_suggestion) for a feasibility issue or warning."""
    low = message.casefold()
    if is_blocking:
        if (
            "vượt quá giờ kết thúc" in low
            or "vượt quá giờ bắt đầu" in low
            or "ngoài khung giờ" in low
            or "ngoài hoặc bắc qua" in low
            or "ngày chỉ di chuyển" in low
            or "trùng với lịch cố định" in low
            or "trước khi đến điểm du lịch" in low
        ):
            return (
                "schedule_window_conflict",
                "Xung đột khung giờ lịch trình",
                "Điều chỉnh giờ tham quan vào khung giờ rảnh trong ngày hoặc cập nhật ghi chú khung giờ kết thúc nếu cần.",
            )
        if "ngân sách" in low or ("chi phí" in low and "vượt" in low) or "vượt hạn mức" in low:
            return (
                "budget_exceeded",
                "Vượt ngân sách dự kiến",
                "Tăng ngân sách chuyến đi, giảm số điểm có vé cao hoặc điều chỉnh phương án lưu trú/phương tiện.",
            )
        if "sức chứa" in low or "không đủ chỗ" in low:
            return (
                "accommodation_capacity",
                "Chưa đủ sức chứa lưu trú",
                "Tăng số phòng/căn hoặc chọn nơi lưu trú có sức chứa phù hợp với số người đi.",
            )
        if "không đủ thời gian di chuyển" in low or "trùng giờ" in low:
            return (
                "travel_time_conflict",
                "Xung đột thời gian di chuyển",
                "Nới rộng khoảng cách giữa hai điểm hoặc đổi sang điểm gần khu vực hiện tại hơn.",
            )
        if "giờ mở cửa" in low or "đóng cửa" in low:
            return (
                "opening_hours_conflict",
                "Xung đột giờ mở cửa",
                "Đổi khung giờ tham quan sang khoảng thời gian địa điểm đang mở cửa hoặc chọn điểm thay thế.",
            )
        return (
            "blocking_feasibility",
            "Lỗi khả thi cần xử lý",
            "Điều chỉnh các mục bị xung đột trước khi áp dụng lịch trình.",
        )

    if "chưa đủ tọa độ" in low or "thiếu tọa độ" in low:
        return (
            "missing_coordinates",
            "Thiếu tọa độ định vị",
            "Bổ sung tọa độ điểm đón/trả hoặc kiểm tra khoảng cách thực tế trên bản đồ trước khi khởi hành.",
        )
    if "ước tính, chưa xác minh" in low or "chỉ là ước tính" in low:
        return (
            "estimated_route",
            "Thời gian di chuyển ước tính",
            "Kiểm tra lại thời gian di chuyển thực tế trên Google Maps theo khung giờ đi.",
        )
    if "chưa có chuyến" in low and ("chiều đi" in low or "chiều về" in low):
        return (
            "transport_schedule_mismatch",
            "Chênh lệch giờ khởi hành tham khảo",
            "Kiểm tra lịch chạy thực tế của nhà xe theo giờ bạn mong muốn hoặc tự nhập giờ vé đã đặt.",
        )
    if "lịch xe" in low or "tình trạng phòng trống" in low or "mang tính tham khảo" in low:
        return (
            "unverified_reference",
            "Thông tin đặt chỗ mang tính tham khảo",
            "Kiểm tra giá, ghế trống hoặc phòng trống trực tiếp với nhà cung cấp trước khi xác nhận đặt.",
        )
    if "chưa có hoạt động nào sau giờ nhận phòng" in low:
        return (
            "post_checkin_open",
            "Khung giờ chiều/tối sau nhận phòng còn trống",
            "Bạn có thể thêm điểm tham quan buổi chiều, bữa tối hoặc quán cà phê buổi tối đến 22:00.",
        )
    if "chưa xác minh giá" in low or "chưa rõ giá" in low or "chưa có thông tin giá" in low or "cận dưới" in low or "ước tính theo khoảng" in low or "ước tính đã tính kèm" in low or "ước tính chỉ gồm" in low or "chi phí dự kiến" in low:
        return (
            "budget_uncertainty",
            "Lưu ý ước tính ngân sách",
            "Một số khoản chưa có giá cố định; kiểm tra giá thực tế hoặc cập nhật chi phí đã đặt trong mục Ngân sách.",
        )
    if "giờ mở cửa" in low or "opening hours" in low:
        return (
            "unknown_opening_hours",
            "Chưa xác minh giờ mở cửa",
            "Kiểm tra lại giờ mở cửa thực tế của địa điểm trên Google Maps trước khi ghé thăm.",
        )
    if "dự báo mưa" in low or "weather" in low or "trong nhà/ngoài trời" in low:
        return (
            "weather_notice",
            "Lưu ý thời tiết",
            "Theo dõi dự báo thời tiết gần ngày đi và chuẩn bị phương án dự phòng trong nhà nếu cần.",
        )
    if "sức chứa" in low:
        return (
            "accommodation_capacity_warning",
            "Kiểm tra sức chứa lưu trú",
            "Xác nhận lại số phòng và số khách tối đa với nơi lưu trú trước khi đặt.",
        )
    return (
        "general_notice",
        "Lưu ý lịch trình",
        "Xem lại chi tiết mục này và cập nhật thông tin thực tế khi đã chốt đặt chỗ.",
    )


def _warnings(report) -> list[dict]:
    if report is None:
        return []
    out: list[dict] = []

    # Blocking feasibility issues remain individual HIGH-severity items with specific remedies.
    for msg in report.issues:
        category, title, suggestion = _classify_warning(msg, is_blocking=True)
        out.append({
            "warning_id": f"w{len(out)}",
            "type": "FEASIBILITY",
            "category": category,
            "severity": "HIGH",
            "is_blocking": True,
            "title": title,
            "message": msg,
            "suggestion": suggestion,
            "details": [msg],
        })

    # Group closely related informational warnings by category to avoid repetitive cards.
    grouped_warnings: dict[str, list[str]] = {}
    group_meta: dict[str, tuple[str, str]] = {}
    group_order: list[str] = []
    for msg in report.warnings:
        category, title, suggestion = _classify_warning(msg, is_blocking=False)
        if category not in grouped_warnings:
            grouped_warnings[category] = []
            group_meta[category] = (title, suggestion)
            group_order.append(category)
        if msg not in grouped_warnings[category]:
            grouped_warnings[category].append(msg)

    for category in group_order:
        items = grouped_warnings[category]
        title, suggestion = group_meta[category]
        severity = "LOW" if category in ("unverified_reference", "estimated_route", "post_checkin_open") else "MEDIUM"
        if len(items) == 1:
            summary_msg = items[0]
        else:
            summary_msg = f"{items[0]} (+{len(items) - 1} mục tương tự)"
        out.append({
            "warning_id": f"w{len(out)}",
            "type": "FEASIBILITY",
            "category": category,
            "severity": severity,
            "is_blocking": False,
            "title": title if len(items) == 1 else f"{title} ({len(items)})",
            "message": summary_msg,
            "suggestion": suggestion,
            "details": items,
        })
    return out


def _build_checklist(
    start_date: date,
    days_count: int,
    forecasts: list[dict[str, Any]],
    places: list[Any],
    destination_city: str | None,
    *,
    schedule: ResolvedSchedule | None = None,
) -> list[str]:
    from app.modules.planning.checklist_generator import DayForecast, generate_checklist

    if schedule is not None and schedule.has_constraints:
        active_dates = [start_date + timedelta(days=d - 1) for d in schedule.active_days]
        active_iso = {d.isoformat() for d in active_dates}
        scoped_forecasts = [f for f in forecasts if isinstance(f, dict) and f.get("date") in active_iso]
    else:
        active_dates = [start_date + timedelta(days=i) for i in range(days_count)]
        scoped_forecasts = forecasts

    validated_forecasts = [
        DayForecast.model_validate({k: v for k, v in f.items() if k in DayForecast.model_fields})
        for f in scoped_forecasts
        if isinstance(f, dict) and f.get("date")
    ]
    return generate_checklist(
        active_dates,
        validated_forecasts,
        places,
        destination_city=destination_city,
    )


def _trip_summary(db: Session, trip: Trip, rows: list[Itinerary] | None = None) -> dict:
    rows = q.list_itinerary_rows(db, trip.id) if rows is None else rows
    start_d = None
    end_d = None
    if trip.start_date is not None:
        try:
            start_d = _as_date(trip.start_date)
        except ValueError:
            _error(422, "Ngày bắt đầu của chuyến đi không hợp lệ")
    if trip.end_date is not None:
        try:
            end_d = _as_date(trip.end_date)
        except ValueError:
            _error(422, "Ngày kết thúc của chuyến đi không hợp lệ")
    days_count = (end_d - start_d).days + 1 if (start_d and end_d and end_d >= start_d) else 0
    return {
        "trip_id": trip.id,
        "id": trip.id,
        "owner_id": trip.owner_id,
        "status": trip.status,
        "title": trip.title,
        "destination": trip.destination_city,
        "start_date": start_d.isoformat() if start_d else None,
        "end_date": end_d.isoformat() if end_d else None,
        "num_people": _party_size(db, trip),
        "member_count": len(_member_ids(db, trip)),
        "days_count": days_count,
        "total_budget": float(trip.total_budget or 0),
        "total_estimated": sum(float(r.estimated_cost) for r in rows if r.estimated_cost is not None),
        "match_score": None,
        "cover_image_url": None,
        "applied_at": _meta(trip).get("_applied_at"),
        "revision": _revision(trip),
    }


def _trip_detail(
    db: Session,
    trip: Trip,
    rows: list[Itinerary] | None = None,
    report=None,
    *,
    forecasts: list[dict[str, Any]] | None = None,
) -> dict:
    rows = q.list_itinerary_rows(db, trip.id) if rows is None else rows
    places = _all_places(db, {r.place_id for r in rows if r.place_id})
    result = _trip_summary(db, trip, rows)
    members = _member_ids(db, trip)
    counts: dict[str, int] = {}
    expense_item_ids: set[str] = set()
    if rows:
        counts = dict(
            db.query(ActivityCheckin.itinerary_id, func.count(ActivityCheckin.id))
            .filter(ActivityCheckin.itinerary_id.in_([r.id for r in rows]), ActivityCheckin.user_id.in_(members))
            .group_by(ActivityCheckin.itinerary_id)
            .all()
        )
        expense_item_ids = {
            rid
            for (rid,) in db.query(Expense.itinerary_id)
            .filter(Expense.trip_id == trip.id, Expense.itinerary_id.isnot(None))
            .all()
            if rid
        }
    start_d = _as_date(trip.start_date) if trip.start_date is not None else None
    end_d = _as_date(trip.end_date) if trip.end_date is not None else None
    grouped: dict[int, list[dict[str, Any]]] = {}
    category_est = {k: 0.0 for k in BUDGET_LABELS}
    known_total = 0.0
    unknown_cost_items_count = 0
    for row in rows:
        p = places.get(row.place_id)
        visit_d = trip_day_date(start_d, row.day_number)
        public = place_public(p, visit_date=visit_d) if p else {"place_id": row.place_id, "place_name": "Địa điểm không còn trong danh mục", "category": "tickets"}
        try:
            duration = _minutes(row.end_time) - _minutes(row.start_time)
        except ValueError:
            duration = None
        if p is not None:
            exact_dec, cost_est = estimate_itinerary_stop_cost(
                p,
                party_size=result["num_people"],
                stored_cost=row.estimated_cost,
            )
            item_cost: float | None = float(exact_dec) if exact_dec is not None else None
            if item_cost is not None:
                known_total += item_cost
            else:
                unknown_cost_items_count += 1
            public["cost_estimate"] = cost_est.as_public_dict()
            public["opening_hours_today"] = summarize_day_opening_hours(p, visit_d)
        elif row.estimated_cost is not None:
            item_cost = float(row.estimated_cost)
            known_total += item_cost
        else:
            item_cost = None
            unknown_cost_items_count += 1
        public.update({
            "item_id": row.id,
            "start_time": row.start_time,
            "end_time": row.end_time,
            "status": row.status,
            "duration_minutes": duration,
            "travel_time_minutes": row.travel_time_mins,
            "distance_km": row.distance_km,
            "ai_reason": row.ai_reason,
            "estimated_cost": item_cost,
            "checked_in_count": counts.get(row.id, 0),
            "total_members": len(members),
            "has_expense": row.id in expense_item_ids,
            "is_protected": bool(
                counts.get(row.id, 0) > 0
                or row.id in expense_item_ids
                or row.status not in (None, "PENDING")
            ),
        })
        grouped.setdefault(row.day_number, []).append(public)
        category = public.get("category")
        key = {"shopping_cafe": "activities", "culture": "tickets", "nature": "tickets"}.get(category, category)
        if key in category_est and item_cost is not None:
            category_est[key] += item_cost

    forecast_by_date = {
        f["date"]: _format_day_weather(f)
        for f in (forecasts or [])
        if isinstance(f, dict) and f.get("date")
    }
    schedule = _trip_schedule(trip)
    days_count = (end_d - start_d).days + 1 if (start_d and end_d and end_d >= start_d) else 0
    if rows or (schedule is not None and schedule.has_constraints):
        day_numbers = sorted(set(range(1, days_count + 1)) | set(grouped.keys())) if days_count > 0 else sorted(grouped.keys())
    else:
        day_numbers = sorted(grouped.keys())

    days = []
    for n in day_numbers:
        items = grouped.get(n, [])
        day_iso = (start_d + timedelta(days=n - 1)).isoformat() if start_d else None
        day_type = schedule.day_type(n) if schedule is not None else "SIGHTSEEING"
        day_fixed = schedule.day_fixed_events(n) if schedule is not None else []
        day_windows = schedule.day_activity_windows(n) if (schedule is not None and schedule.has_constraints) else []
        day_weather = None if day_type == "TRANSPORT_ONLY" else (forecast_by_date.get(day_iso) if day_iso else None)
        days.append({
            "day_number": n,
            "date": day_iso,
            "theme": f"Ngày {n}",
            "day_type": day_type,
            "fixed_events": day_fixed,
            "activity_windows": day_windows,
            "weather_forecast": day_weather,
            "items": items,
        })

    trip_meta = _meta(trip)
    logistics = read_logistics_meta(trip_meta)
    budget_reserves = read_budget_reserves_meta(trip_meta)
    actual_expenses_raw = db.query(func.sum(Expense.amount)).filter(Expense.trip_id == trip.id).scalar()
    actual_expenses_total = Decimal(str(actual_expenses_raw)) if actual_expenses_raw is not None else Decimal(0)
    budget_summary = compute_trip_budget_summary(
        total_budget=trip.total_budget or 0,
        party_size=result["num_people"],
        itinerary_rows=rows,
        places_by_id=places,
        logistics=logistics,
        actual_expenses_total=actual_expenses_total,
        budget_reserves=budget_reserves,
    )
    result["total_estimated"] = budget_summary["known_estimated_total"]
    scheduling_status = (
        "TRANSPORT_ONLY_TRIP"
        if (schedule is not None and schedule.is_all_transport_only)
        else ("SCHEDULED" if rows else "DRAFT_EMPTY")
    )
    bookings_list = build_bookings_list(logistics)
    assistant_bookings = build_assistant_bookings_snapshot(logistics)
    logistics_public = {
        "origin_city": schedule.origin_city if schedule is not None else None,
        "accommodation_required": logistics.get("accommodation_required"),
        "transportation": [format_transport_public(leg) for leg in logistics.get("transportation", [])],
        "accommodations": [format_accommodation_public(stay) for stay in logistics.get("accommodations", [])],
        "bookings": bookings_list,
        "completeness": compute_logistics_completeness(schedule, logistics),
        "recommendations": logistics.get("recommendations"),
    }
    gen_meta = trip_meta.get(GENERATION_META_KEY)
    if not isinstance(gen_meta, dict):
        gen_meta = None
    result.update({
        "origin_city": schedule.origin_city if schedule is not None else None,
        "transport_only_days": list(schedule.transport_only_days) if schedule is not None else [],
        "fixed_events": schedule.serialized_fixed_events() if schedule is not None else [],
        "activity_windows": schedule.flat_activity_windows() if schedule is not None else None,
        "scheduling_status": scheduling_status,
        "generation_source": gen_meta.get("generation_source") if gen_meta else None,
        "generation_diagnostics": gen_meta,
        "logistics": logistics_public,
        "bookings": bookings_list,
        "assistant_bookings_snapshot": assistant_bookings,
        "days": days,
        "members": q.list_trip_members(db, trip),
        "budget_reserves": format_budget_reserves_public(budget_reserves),
        "budget_summary": budget_summary,
        "checklist": format_checklist_public(trip.checklist_items),
        "travel_style": _meta(trip).get("_travel_style", []),
        "preferences": _meta(trip).get("_preferences", []),
        "notes": _meta(trip).get("_notes", ""),
        "feasibility_warnings": _warnings(report) if report is not None else _meta(trip).get("_warnings", []),
        "rejection_reason_chips": [
            "Quá đông đúc",
            "Không gian chưa chill",
            "Chi phí cao",
            "Di chuyển hơi dày",
            "Muốn thêm điểm văn hóa địa phương",
        ],
    })
    return result


async def _route_between(
    a: Any | None,
    b: Any | None,
    *,
    route_cache: dict[tuple[tuple[float, float], tuple[float, float], str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if a is None or b is None:
        return {
            "distance_km": 0.0,
            "duration_mins": 0,
            "source": "same_coordinates",
            "verified": False,
            "traffic_status": "UNKNOWN",
            "traffic_delay_mins": None,
        }
    origin = _coordinates(a)
    dest = _coordinates(b)
    if origin is None or dest is None:
        return {
            "distance_km": None,
            "duration_mins": None,
            "source": "missing_gps",
            "verified": False,
            "traffic_status": "UNKNOWN",
            "traffic_delay_mins": None,
        }
    cache_key = (origin, dest, "driving")
    if route_cache is not None and cache_key in route_cache:
        return route_cache[cache_key]
    try:
        leg = await get_route(origin, dest, "driving")
    except HTTPException:
        leg = estimate_route(origin, dest)
    except ValueError:
        return {
            "distance_km": 0.0,
            "duration_mins": 0,
            "source": "unavailable",
            "verified": False,
            "traffic_status": "UNKNOWN",
            "traffic_delay_mins": None,
        }
    if route_cache is not None:
        route_cache[cache_key] = leg
    return leg


async def _compute_plan_legs(
    plan: PlanDraft,
    places: dict[str, Any],
    *,
    route_cache: dict[tuple[tuple[float, float], tuple[float, float], str], dict[str, Any]] | None = None,
) -> dict[tuple[int, int], dict[str, Any]]:
    """Precompute route legs outside database transactions."""
    legs: dict[tuple[int, int], dict[str, Any]] = {}
    for day in plan.days:
        previous = None
        for index, stop in enumerate(day.stops):
            p = places.get(stop.place_id)
            if p is None:
                _error(422, "Địa điểm chưa được xác minh")
            legs[(day.day_number, index)] = await _route_between(previous, p, route_cache=route_cache)
            previous = p
    return legs


def _write_plan_sync(
    db: Session,
    trip: Trip,
    plan: PlanDraft,
    places: dict[str, Place],
    party_size: int,
    *,
    legs: dict[tuple[int, int], dict[str, Any]],
    existing_ids: dict[tuple[int, int], str] | None = None,
) -> list[Itinerary]:
    """Save itinerary rows synchronously inside a short write transaction; protect checked-in/expense stops."""
    rows = q.list_itinerary_rows(db, trip.id)
    byid = {r.id: r for r in rows}
    used: set[str] = set()
    protected = {id for (id,) in db.query(ActivityCheckin.itinerary_id).filter(ActivityCheckin.itinerary_id.in_(byid)).distinct().all()} if byid else set()
    protected |= {id for (id,) in db.query(Expense.itinerary_id).filter(Expense.trip_id == trip.id, Expense.itinerary_id.isnot(None)).all()}
    protected |= {r.id for r in rows if r.status not in (None, "PENDING")}
    result: list[Itinerary] = []
    for day in plan.days:
        for index, stop in enumerate(day.stops):
            p = places.get(stop.place_id)
            if not p:
                _error(422, "Địa điểm chưa được xác minh")
            supplied_id = (existing_ids or {}).get((day.day_number, index))
            row = byid.get(supplied_id) if supplied_id else None
            if supplied_id and row is None:
                foreign = (
                    db.query(Itinerary.id)
                    .filter(Itinerary.id == supplied_id, Itinerary.trip_id != trip.id)
                    .first()
                )
                if foreign is not None:
                    _error(422, "item_id không thuộc chuyến đi hiện tại.", code="FOREIGN_ITEM_ID")
                _error(409, "item_id không tồn tại hoặc đã bị xóa khỏi chuyến đi.", code="STALE_ITEM_ID")
            if row is not None:
                if row.id in used:
                    _error(422, "Trùng item_id")
                if row.id in protected and (
                    row.place_id,
                    row.day_number,
                    row.start_time,
                    row.end_time,
                ) != (p.id, day.day_number, stop.start_time, stop.end_time):
                    _error(409, "Không thể sửa điểm đã check-in hoặc có chi phí đã ghi nhận")
                used.add(row.id)
            else:
                row = Itinerary(trip_id=trip.id, status="PENDING")
                db.add(row)
            leg = legs.get((day.day_number, index), {"distance_km": 0.0, "duration_mins": 0})
            row.place_id = p.id
            row.day_number = day.day_number
            row.order_index = index
            row.start_time = stop.start_time
            row.end_time = stop.end_time
            row.ai_reason = stop.ai_reason
            row.travel_time_mins = leg["duration_mins"]
            row.distance_km = leg["distance_km"]
            exact_cost, _ = estimate_itinerary_stop_cost(p, party_size=party_size)
            row.estimated_cost = float(exact_cost) if exact_cost is not None else None
            result.append(row)
    if protected - used:
        _error(409, "Không thể xóa điểm đã check-in hoặc gắn chi phí")
    for old in rows:
        if old.id not in used:
            db.delete(old)
    db.flush()
    return result


async def _write_plan(
    db: Session,
    trip: Trip,
    plan: PlanDraft,
    places: dict[str, Place],
    party_size: int,
    *,
    existing_ids: dict[tuple[int, int], str] | None = None,
    route_cache: dict[tuple[tuple[float, float], tuple[float, float], str], dict[str, Any]] | None = None,
):
    """Compatibility wrapper for direct callers: precompute legs then persist."""
    legs = await _compute_plan_legs(plan, places, route_cache=route_cache)
    return _write_plan_sync(db, trip, plan, places, party_size, legs=legs, existing_ids=existing_ids)


def _load_generation_candidates(
    db: Session,
    destination_city: str,
    *,
    required_ids: set[str] | None = None,
) -> dict[str, _PlaceSnapshot]:
    places = (
        db.query(Place)
        .filter(Place.verification_status == "verified", Place.city.ilike(f"%{_city(destination_city)}%"))
        .order_by(Place.rating_score.desc().nullslast(), Place.id)
        .limit(500)
        .all()
    )
    known = {p.id: _PlaceSnapshot.from_orm(p) for p in places}
    if required_ids:
        for pid, p in _get_verified_places(db, required_ids, destination_city).items():
            known[pid] = _PlaceSnapshot.from_orm(p)
    if not known:
        _error(422, "Không có địa điểm đã xác minh cho điểm đến", reason_code="EMPTY_CATALOG")
    if (required_ids or set()) - known.keys():
        _error(422, "Điểm bắt buộc không còn hợp lệ", reason_code="REQUIRED_PLACE_INVALID")
    try:
        clusters = db.query(RouteCluster).all()
    except SQLAlchemyError:
        clusters = []
    if clusters:
        cluster_by_place: dict[str, dict[str, Any]] = {}
        for cluster in clusters:
            raw = cluster.raw_json if isinstance(cluster.raw_json, dict) else {}
            cid = str(cluster.cluster_id or raw.get("cluster_id") or "").strip()
            if not cid:
                continue
            cname = str(cluster.name or raw.get("cluster_name") or cid).strip()
            direction = str(raw.get("cardinal_direction") or "").strip() or None
            meta = {"cluster_id": cid, "name": cname}
            if direction:
                meta["cardinal_direction"] = direction
            for kp in raw.get("key_places") or ():
                if not isinstance(kp, dict):
                    continue
                if kp.get("link_status") == "unverified_missing_place":
                    continue
                pid = kp.get("place_id")
                if isinstance(pid, str) and pid in known and pid not in cluster_by_place:
                    cluster_by_place[pid] = meta
        for pid, meta in cluster_by_place.items():
            known[pid] = replace(known[pid], route_cluster=meta)
    return known


async def _generate_plan_and_validate(
    *,
    destination_city: str,
    start_date: date,
    end_date: date,
    total_budget: float,
    party_size: int,
    notes: str,
    known_places: dict[str, _PlaceSnapshot],
    required_ids: set[str] | None = None,
    excluded_ids: set[str] | None = None,
    schedule: ResolvedSchedule | None = None,
    logistics: dict[str, Any] | None = None,
    budget_reserves: dict[str, Any] | None = None,
    remaining_budget_for_activities_vnd: float | None = None,
    logistics_summary: dict[str, Any] | None = None,
    activity_budget_vnd: dict[str, Any] | None = None,
    travel_styles: list[str] | None = None,
    preferences: list[str] | None = None,
    forecast_cache: dict[tuple[float, float, date, date], list[dict[str, Any]]] | None = None,
    route_cache: dict[tuple[tuple[float, float], tuple[float, float], str], dict[str, Any]] | None = None,
) -> tuple[PlanDraft, dict[str, Any] | None, FeasibilityReport, list[dict[str, Any]]]:
    """Generate and validate a trip draft through the unified 4-stage hybrid pipeline.

    - Preserves legacy monkeypatched ``trip_routes.generate_plan`` behavior in tests.
    - Otherwise runs Stage A (Gemini) -> Stage B (Local Repair) -> Stage C (Local Planner) -> Stage D (Template),
      running the exact same production ``_check_plan_snapshot`` + ``_require_draft_feasible`` validator on every stage.
    """
    days_count = _days_count_from_dates(start_date, end_date)
    if schedule is not None and schedule.is_all_transport_only:
        if required_ids:
            _error(422, "Chuyến đi chỉ có lịch di chuyển cố định nên không thể xếp địa điểm bắt buộc.")
        plan = _all_transport_plan(schedule)
        report, forecasts = await _check_plan_snapshot(
            plan,
            {},
            start_date=start_date,
            end_date=end_date,
            total_budget=total_budget,
            party_size=party_size,
            incident=True,
            schedule=schedule,
            logistics=logistics,
            budget_reserves=budget_reserves,
            user_notes=notes,
            forecast_cache=forecast_cache,
            route_cache=route_cache,
        )
        _require_draft_feasible(
            report,
            plan=plan,
            selected_snaps={},
            activity_budget=activity_budget_vnd,
        )
        diag = {
            "generation_source": "LOCAL_PLANNER",
            "fallback_reason_code": None,
            "provider_attempts": 0,
            "local_repair_attempts": 0,
            "generation_duration_ms": 0,
            "validation_outcome": "VALID",
            "fallback_notice_vi": None,
        }
        return plan, diag, report, forecasts

    candidates = [_candidate_payload(p) for p in known_places.values()]
    context: dict[str, Any] = {
        "destination_city": destination_city,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "number_of_days": days_count,
        "party_size": party_size,
        "total_budget_vnd": float(total_budget),
        "budget_breakdown_vnd": {k: float(v) for k, v in allocate_budget(total_budget).items()},
        "user_notes": notes,
        "places": candidates,
    }
    if travel_styles:
        context["travel_styles"] = list(travel_styles)
    if preferences:
        context["preferences"] = list(preferences)
    if remaining_budget_for_activities_vnd is not None:
        context["remaining_budget_for_activities_vnd"] = float(remaining_budget_for_activities_vnd)
    if activity_budget_vnd is not None:
        context["activity_budget_vnd"] = activity_budget_vnd
    if logistics is not None:
        context["logistics"] = logistics
    if logistics_summary is not None:
        context["logistics_summary"] = logistics_summary
        for stay in logistics_summary.get("accommodations", ()):
            if isinstance(stay, dict) and stay.get("latitude") is not None and stay.get("longitude") is not None:
                context["location_anchor"] = {"latitude": stay["latitude"], "longitude": stay["longitude"]}
                break
    if schedule is not None and schedule.has_constraints:
        context.update(schedule_context_for_ai(schedule))
    elif schedule is not None and schedule.origin_city is not None:
        context["origin_city"] = schedule.origin_city

    # Deterministic pre-Gemini budget gate: if mandatory required places alone exceed remaining activity budget,
    # reject safely with HTTP 422 without spending a Gemini API call.
    if required_ids:
        cap_raw = (
            activity_budget_vnd.get("remaining_max_vnd")
            if isinstance(activity_budget_vnd, dict) and activity_budget_vnd.get("remaining_max_vnd") is not None
            else (remaining_budget_for_activities_vnd if remaining_budget_for_activities_vnd is not None else total_budget)
        )
        managed_ids = {
            str(x)
            for x in (
                (activity_budget_vnd.get("managed_accommodation_place_ids") if isinstance(activity_budget_vnd, dict) else ())
                or ()
            )
            if x
        }
        if cap_raw is not None and math.isfinite(float(cap_raw)) and float(cap_raw) >= 0:
            cap_dec = Decimal(str(cap_raw))
            meals_res_cap = Decimal("0.00")
            meals_inc_food = False
            if isinstance(activity_budget_vnd, dict) and isinstance(activity_budget_vnd.get("budget_reserves"), dict):
                meals_res_cap = Decimal(str(activity_budget_vnd.get("meals_reserve_vnd") or 0))
                meals_inc_food = bool(activity_budget_vnd.get("meals_includes_itinerary_food", True))
            req_non_food_min = Decimal("0.00")
            req_food_min = Decimal("0.00")
            req_non_food_strict_lb = False
            req_food_strict_lb = False
            for rpid in required_ids:
                if rpid in managed_ids:
                    continue
                rplace = known_places.get(rpid)
                if rplace is None:
                    continue
                rest = estimate_place_cost(rplace, party_size=party_size)
                r_is_food = is_food_place(rplace)
                if rest.known_exact is not None:
                    if r_is_food:
                        req_food_min += rest.known_exact
                    else:
                        req_non_food_min += rest.known_exact
                elif (rest.is_range or rest.is_lower_bound) and rest.min_total is not None:
                    if r_is_food:
                        req_food_min += rest.min_total
                        if rest.is_lower_bound and rest.operator == ">":
                            req_food_strict_lb = True
                    else:
                        req_non_food_min += rest.min_total
                        if rest.is_lower_bound and rest.operator == ">":
                            req_non_food_strict_lb = True
            if meals_inc_food:
                req_min = req_non_food_min + max(Decimal("0.00"), req_food_min - meals_res_cap)
                req_strict_lb = req_non_food_strict_lb or (req_food_strict_lb and req_food_min >= meals_res_cap)
            else:
                req_min = req_non_food_min + req_food_min
                req_strict_lb = req_non_food_strict_lb or req_food_strict_lb
            if req_min > cap_dec or (req_strict_lb and req_min >= cap_dec):
                _error(
                    422,
                    "Ngân sách hoạt động còn lại không đủ cho các địa điểm bắt buộc đã chọn.",
                    reason_code="REQUIRED_PLACES_OVER_BUDGET",
                )

    # Deterministic pre-Gemini logistics budget gate: when mandatory logistics alone exceed total_budget_vnd
    # AND there are fewer distinct verified zero-cost non-lodging places than active days (so not even a BE06.2
    # free-activity DRAFT can satisfy every day without repeating places), fail fast with HTTP 422 and 0 Gemini calls.
    if isinstance(activity_budget_vnd, dict) and activity_budget_vnd.get("logistics_exceeds_budget"):
        transport_only_cnt = len(schedule.transport_only_days) if (schedule is not None and schedule.has_constraints) else 0
        active_day_cnt = max(0, days_count - transport_only_cnt)
        if active_day_cnt > 0:
            managed_ids_check = {str(x) for x in (activity_budget_vnd.get("managed_accommodation_place_ids") or ()) if x}
            from app.modules.recommendation.reranker import can_repeat_across_days as _can_repeat_place

            excluded_set = excluded_ids or set()
            free_places = [
                p for pid, p in known_places.items()
                if pid not in excluded_set
                and pid not in managed_ids_check
                and not _can_repeat_place(p)
                and estimate_place_cost(p, party_size=party_size).is_free
            ]
            if len(free_places) < active_day_cnt:
                budget_msg = (
                    str(activity_budget_vnd.get("budget_status_message") or "").strip()
                    or "Ngân sách chưa đủ cho chi phí lưu trú và di chuyển tối thiểu của chuyến đi."
                )
                _error(422, budget_msg, reason_code="BUDGET_EXCEEDED_LOGISTICS")

    ai_messages = {
        "GEMINI_API_KEY is not configured": "Dịch vụ AI chưa được cấu hình trên máy chủ.",
        "Gemini rejected the planning request": "Dịch vụ AI từ chối yêu cầu lập lịch trình. Vui lòng thử lại.",
        "Gemini service is unavailable": "Dịch vụ AI hiện tạm thời không khả dụng. Vui lòng thử lại sau.",
        "Gemini returned an invalid itinerary": "AI trả về lịch trình chưa hợp lệ. Vui lòng thử lại.",
    }

    # Compatibility path when tests monkeypatch `trip_routes.generate_plan` directly.
    if generate_plan is not _DEFAULT_GENERATE_PLAN:
        try:
            response = await generate_plan(
                context,
                allowed_place_ids=set(known_places),
                expected_days=days_count,
                required_place_ids=required_ids,
                excluded_place_ids=excluded_ids,
            )
        except HTTPException as exc:
            if isinstance(exc.detail, str) and exc.detail in ai_messages:
                _error(exc.status_code, ai_messages[exc.detail])
            raise
        if response.status == "no_plan":
            _error(422, response.failure.reason)
        if schedule is not None and schedule.has_constraints:
            schedule_issues = validate_plan_against_schedule(
                _plan_days(response.plan),
                schedule,
                user_notes=notes,
                enforce_daily_cutoff=True,
            )
            if schedule_issues:
                _error(502, "AI trả về lịch trình vi phạm khung giờ cố định của chuyến đi.", issues=schedule_issues)
        selected_ids = {s.place_id for d in response.plan.days for s in d.stops}
        selected_snaps = {pid: known_places[pid] for pid in selected_ids if pid in known_places}
        report, forecasts = await _check_plan_snapshot(
            response.plan,
            selected_snaps,
            start_date=start_date,
            end_date=end_date,
            total_budget=total_budget,
            party_size=party_size,
            incident=True,
            schedule=schedule,
            logistics=logistics,
            budget_reserves=budget_reserves,
            user_notes=notes,
            forecast_cache=forecast_cache,
            route_cache=route_cache,
        )
        _require_draft_feasible(
            report,
            plan=response.plan,
            selected_snaps=selected_snaps,
            activity_budget=activity_budget_vnd,
        )
        return response.plan, None, report, forecasts

    # Production 4-stage hybrid pipeline with unified full-feasibility post_validator.
    validated_cache: dict[str, Any] = {}
    post_rejection_sink: dict[str, Any] = {}

    async def _post_validate_candidate(resp) -> str | None:
        if resp.status != "draft" or resp.plan is None:
            return "NO_DRAFT"
        if schedule is not None and schedule.has_constraints:
            schedule_issues = validate_plan_against_schedule(
                _plan_days(resp.plan),
                schedule,
                user_notes=notes,
                enforce_daily_cutoff=True,
            )
            if schedule_issues:
                r_code, r_msg = classify_feasibility_issues(
                    schedule_issues,
                    activity_budget=activity_budget_vnd,
                )
                post_rejection_sink["reason_code"] = r_code
                post_rejection_sink["message"] = r_msg
                post_rejection_sink["issues"] = list(schedule_issues)
                return r_code
        cand_ids = {s.place_id for d in resp.plan.days for s in d.stops}
        cand_snaps = {pid: known_places[pid] for pid in cand_ids if pid in known_places}
        rep, fc = await _check_plan_snapshot(
            resp.plan,
            cand_snaps,
            start_date=start_date,
            end_date=end_date,
            total_budget=total_budget,
            party_size=party_size,
            incident=True,
            schedule=schedule,
            logistics=logistics,
            budget_reserves=budget_reserves,
            user_notes=notes,
            forecast_cache=forecast_cache,
            route_cache=route_cache,
        )
        try:
            _require_draft_feasible(
                rep,
                plan=resp.plan,
                selected_snaps=cand_snaps,
                activity_budget=activity_budget_vnd,
            )
        except HTTPException:
            r_code, r_msg = classify_feasibility_issues(
                rep.issues,
                activity_budget=activity_budget_vnd,
            )
            post_rejection_sink["reason_code"] = r_code
            post_rejection_sink["message"] = r_msg
            post_rejection_sink["issues"] = list(rep.issues)
            return r_code
        validated_cache["plan"] = resp.plan
        validated_cache["report"] = rep
        validated_cache["forecasts"] = fc
        return None

    try:
        reliable = await generate_reliable_plan(
            context,
            allowed_place_ids=set(known_places),
            expected_days=days_count,
            required_place_ids=required_ids,
            excluded_place_ids=excluded_ids,
            post_validator=_post_validate_candidate,
            route_provider=_make_route_provider(route_cache),
            post_rejection_sink=post_rejection_sink,
        )
    except HTTPException as exc:
        err_reason = getattr(exc, "reason_code", None)
        if isinstance(exc.detail, str) and exc.detail in ai_messages:
            if err_reason:
                _error(exc.status_code, ai_messages[exc.detail], reason_code=err_reason)
            _error(exc.status_code, ai_messages[exc.detail])
        if err_reason and isinstance(exc.detail, str):
            _error(exc.status_code, exc.detail, reason_code=err_reason)
        raise

    if reliable.response.status == "no_plan":
        inf_code = reliable.diagnostics.get("infeasible_reason_code") or "INFEASIBLE_MULTI_CONSTRAINT"
        inf_issues = reliable.diagnostics.get("infeasible_issues")
        if inf_issues:
            _error(422, reliable.response.failure.reason, code=inf_code, reason_code=inf_code, issues=inf_issues)
        _error(422, reliable.response.failure.reason, code=inf_code, reason_code=inf_code)

    plan = reliable.response.plan
    if validated_cache.get("plan") is plan and "report" in validated_cache:
        report = validated_cache["report"]
        forecasts = validated_cache["forecasts"]
    else:
        # Fallback disabled and Stage A failed post_validator -> surface exact feasibility error.
        if schedule is not None and schedule.has_constraints:
            schedule_issues = validate_plan_against_schedule(
                _plan_days(plan),
                schedule,
                user_notes=notes,
                enforce_daily_cutoff=True,
            )
            if schedule_issues:
                _error(502, "AI trả về lịch trình vi phạm khung giờ cố định của chuyến đi.", issues=schedule_issues)
        selected_ids = {s.place_id for d in plan.days for s in d.stops}
        selected_snaps = {pid: known_places[pid] for pid in selected_ids if pid in known_places}
        report, forecasts = await _check_plan_snapshot(
            plan,
            selected_snaps,
            start_date=start_date,
            end_date=end_date,
            total_budget=total_budget,
            party_size=party_size,
            incident=True,
            schedule=schedule,
            logistics=logistics,
            budget_reserves=budget_reserves,
            user_notes=notes,
            forecast_cache=forecast_cache,
            route_cache=route_cache,
        )
        _require_draft_feasible(
            report,
            plan=plan,
            selected_snaps=selected_snaps,
            activity_budget=activity_budget_vnd,
        )
    return plan, reliable.diagnostics, report, forecasts


async def _generate_from_snapshot(
    *,
    destination_city: str,
    start_date: date,
    end_date: date,
    total_budget: float,
    party_size: int,
    notes: str,
    known_places: dict[str, _PlaceSnapshot],
    required_ids: set[str] | None = None,
    excluded_ids: set[str] | None = None,
    schedule: ResolvedSchedule | None = None,
    remaining_budget_for_activities_vnd: float | None = None,
    logistics_summary: dict[str, Any] | None = None,
    activity_budget_vnd: dict[str, Any] | None = None,
    travel_styles: list[str] | None = None,
    preferences: list[str] | None = None,
) -> PlanDraft:
    plan, _, _, _ = await _generate_plan_and_validate(
        destination_city=destination_city,
        start_date=start_date,
        end_date=end_date,
        total_budget=total_budget,
        party_size=party_size,
        notes=notes,
        known_places=known_places,
        required_ids=required_ids,
        excluded_ids=excluded_ids,
        schedule=schedule,
        remaining_budget_for_activities_vnd=remaining_budget_for_activities_vnd,
        logistics_summary=logistics_summary,
        activity_budget_vnd=activity_budget_vnd,
        travel_styles=travel_styles,
        preferences=preferences,
    )
    return plan


async def _generate(
    db: Session,
    trip: Trip,
    notes: str,
    party_size: int,
    *,
    required_ids: set[str] | None = None,
    excluded_ids: set[str] | None = None,
):
    start_d, end_d = _trip_dates(trip)
    known = _load_generation_candidates(db, trip.destination_city or "", required_ids=required_ids)
    return await _generate_from_snapshot(
        destination_city=trip.destination_city or "",
        start_date=start_d,
        end_date=end_d,
        total_budget=float(trip.total_budget or 0),
        party_size=party_size,
        notes=notes,
        known_places=known,
        required_ids=required_ids,
        excluded_ids=excluded_ids,
    )


async def _save_draft(
    db: Session,
    trip: Trip,
    plan: PlanDraft,
    party_size: int,
    *,
    forecast_cache: dict[tuple[float, float, date, date], list[dict[str, Any]]] | None = None,
    route_cache: dict[tuple[tuple[float, float], tuple[float, float], str], dict[str, Any]] | None = None,
):
    """Validate, persist draft and build checklist while querying weather at most once."""
    start_d, end_d = _trip_dates(trip)
    ids = {s.place_id for d in plan.days for s in d.stops}
    places = _get_verified_places(db, ids, trip.destination_city or "")
    local_forecast_cache = forecast_cache if forecast_cache is not None else {}
    local_route_cache = route_cache if route_cache is not None else {}
    report, forecasts = await _check_plan_snapshot(
        plan,
        places,
        start_date=start_d,
        end_date=end_d,
        total_budget=float(trip.total_budget or 0),
        party_size=party_size,
        schedule=_trip_schedule(trip),
        logistics=read_logistics_meta(_meta(trip)) if LOGISTICS_META_KEY in _meta(trip) else None,
        budget_reserves=read_budget_reserves_meta(_meta(trip)),
        user_notes=str(_meta(trip).get("_notes") or ""),
        forecast_cache=local_forecast_cache,
        route_cache=local_route_cache,
    )
    if not report.feasible and any(s.place_id not in places for d in plan.days for s in d.stops):
        _error(422, "AI trả về địa điểm không hợp lệ")
    legs = await _compute_plan_legs(plan, places, route_cache=local_route_cache)
    _write_plan_sync(db, trip, plan, places, party_size, legs=legs)
    _store_meta(trip, _party_size=party_size, _warnings=_warnings(report))
    base_labels = _build_checklist(start_d, _days_count_from_dates(start_d, end_d), forecasts, list(places.values()), trip.destination_city)
    trip.checklist_items = merge_checklist_items(
        trip.checklist_items,
        generated_base_labels=base_labels,
        logistics=read_logistics_meta(_meta(trip)),
    )
    return report


def _commit_or_rollback(db: Session, *, conflict_on_integrity: str | None = None):
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if conflict_on_integrity:
            _error(409, conflict_on_integrity)
        logger.warning("Database integrity error during commit: %s", type(exc).__name__)
        _error(409, "Dữ liệu xung đột hoặc vừa thay đổi. Vui lòng thử lại.")
    except SQLAlchemyError as exc:
        db.rollback()
        logger.warning("Database commit failed (%s)", type(exc).__name__)
        _error(500, "Không thể lưu dữ liệu chuyến đi lúc này. Vui lòng thử lại.")


@router.post("", status_code=201)
def create_trip(payload: CreateTripRequest, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    start_d = _as_date(payload.start_date)
    end_d = _as_date(payload.end_date)
    destination_city = _city(payload.destination)
    logistics_meta, logi_events = _logistics_from_create_payload(db, payload, start_d, end_d, destination_city)
    schedule = _schedule_from_create_payload(payload, start_d, end_d, extra_fixed_events=logi_events)
    norm_reserves: dict[str, Any] | None = None
    if payload.budget_reserves is not None:
        try:
            norm_reserves = normalize_budget_reserves(payload.budget_reserves)
        except ValueError as exc:
            _error(422, str(exc))
        b_check = compute_trip_budget_summary(
            total_budget=payload.budget,
            party_size=payload.num_people,
            itinerary_rows=(),
            places_by_id={},
            logistics=logistics_meta or {},
            budget_reserves=norm_reserves,
        )
        if b_check["within_budget_certain"] is False:
            _error(
                422,
                "Tổng khoản dự trù ngân sách và phương tiện/lưu trú ban đầu vượt ngân sách chuyến đi.",
                code="BUDGET_EXCEEDED",
                budget_summary=b_check,
            )
    trip = q.create_trip(
        db,
        owner_id=user.id,
        title=payload.title or f"Khám phá {payload.destination}",
        destination_city=destination_city,
        start_date=datetime.combine(start_d, time.min),
        end_date=datetime.combine(end_d, time.min),
        total_budget=payload.budget,
    )
    meta: dict[str, Any] = {
        **{k: float(v) for k, v in allocate_budget(payload.budget).items()},
        "_party_size": payload.num_people,
        "_travel_style": payload.travel_style,
        "_preferences": payload.preferences,
        "_notes": payload.notes,
        "_revision": 1,
    }
    if schedule.has_constraints or schedule.origin_city is not None:
        meta[SCHEDULE_META_KEY] = schedule.to_storage_meta()
    if logistics_meta is not None:
        meta[LOGISTICS_META_KEY] = logistics_meta
        trip.checklist_items = merge_checklist_items([], logistics=logistics_meta)
    if payload.logistics_preferences is not None:
        meta[LOGISTICS_PREFS_META_KEY] = payload.logistics_preferences.model_dump(mode="json")
    if norm_reserves is not None:
        meta[BUDGET_RESERVES_META_KEY] = norm_reserves
    trip.budget_breakdown = meta
    _commit_or_rollback(db)
    return _trip_detail(db, trip)


@router.post("/generate", status_code=201, dependencies=[Depends(require_ai_rate_limit)])
async def create_and_generate(payload: CreateTripRequest, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Frontend Week 2 compatibility: create a DB-backed DRAFT after external AI/weather/maps finish."""
    uid = user.id
    destination_city = _city(payload.destination)
    start_d = _as_date(payload.start_date)
    end_d = _as_date(payload.end_date)
    days_count = _days_count_from_dates(start_d, end_d)
    notes = "\n".join([
        payload.notes,
        "Phong cách: " + ", ".join(payload.travel_style),
        "Sở thích: " + ", ".join(payload.preferences),
    ])

    # Phase 1: short read transaction -> resolve logistics/schedule & snapshot catalog -> release transaction.
    initial_logistics, logi_events = _logistics_from_create_payload(db, payload, start_d, end_d, destination_city)
    initial_schedule = _schedule_from_create_payload(payload, start_d, end_d, extra_fixed_events=logi_events)
    known_places = {} if initial_schedule.is_all_transport_only else _load_generation_candidates(db, destination_city)
    prefs_dict = payload.logistics_preferences.model_dump(mode="json") if payload.logistics_preferences is not None else None
    try:
        norm_reserves = normalize_budget_reserves(payload.budget_reserves) if payload.budget_reserves is not None else None
    except ValueError as exc:
        _error(422, str(exc))
    logistics_meta, schedule, logistics_warnings, rem_budget, logi_summary, activity_budget_ctx = _resolve_generation_logistics_and_schedule(
        destination_city=destination_city,
        start_date=start_d,
        end_date=end_d,
        party_size=payload.num_people,
        total_budget=payload.budget,
        origin_city=payload.origin_city,
        existing_logistics=initial_logistics,
        existing_schedule=initial_schedule,
        preferences=prefs_dict,
        known_places=known_places,
        explicit_transport_only_days=payload.transport_only_days,
        client_activity_windows=payload.activity_windows,
        budget_reserves=norm_reserves,
    )
    db.rollback()

    # Phase 2: external API calls (Gemini, OpenWeather, Google/TomTom Routes) outside DB transaction.
    forecast_cache: dict[tuple[float, float, date, date], list[dict[str, Any]]] = {}
    route_cache: dict[tuple[tuple[float, float], tuple[float, float], str], dict[str, Any]] = {}
    plan, gen_diag, report, forecasts = await _generate_plan_and_validate(
        destination_city=destination_city,
        start_date=start_d,
        end_date=end_d,
        total_budget=float(payload.budget),
        party_size=payload.num_people,
        notes=notes,
        known_places=known_places,
        schedule=schedule,
        logistics=logistics_meta,
        budget_reserves=norm_reserves,
        remaining_budget_for_activities_vnd=rem_budget,
        logistics_summary=logi_summary,
        activity_budget_vnd=activity_budget_ctx,
        travel_styles=list(payload.travel_style),
        preferences=list(payload.preferences),
        forecast_cache=forecast_cache,
        route_cache=route_cache,
    )
    selected_ids = {s.place_id for d in plan.days for s in d.stops}
    selected_snaps = {pid: known_places[pid] for pid in selected_ids if pid in known_places}
    for w in logistics_warnings:
        if w not in report.warnings:
            report.warnings.append(w)
    legs = await _compute_plan_legs(plan, selected_snaps, route_cache=route_cache) if selected_ids else {}
    base_checklist = _build_checklist(start_d, days_count, forecasts, list(selected_snaps.values()), destination_city, schedule=schedule)
    checklist = (
        merge_checklist_items([], generated_base_labels=base_checklist, logistics=logistics_meta)
        if logistics_meta is not None
        else base_checklist
    )

    # Phase 3: short write transaction -> re-verify places -> create trip & itinerary atomically.
    try:
        verified_places = _get_verified_places(db, selected_ids, destination_city) if selected_ids else {}
        if selected_ids - verified_places.keys():
            _error(422, "Địa điểm chưa được xác minh")
        trip = q.create_trip(
            db,
            owner_id=uid,
            title=payload.title or f"Khám phá {payload.destination}",
            destination_city=destination_city,
            start_date=datetime.combine(start_d, time.min),
            end_date=datetime.combine(end_d, time.min),
            total_budget=payload.budget,
        )
        meta: dict[str, Any] = {
            **{k: float(v) for k, v in allocate_budget(payload.budget).items()},
            "_party_size": payload.num_people,
            "_travel_style": payload.travel_style,
            "_preferences": payload.preferences,
            "_notes": payload.notes,
            "_warnings": _warnings(report),
            "_revision": 1,
        }
        if gen_diag is not None:
            meta[GENERATION_META_KEY] = gen_diag
        if schedule.has_constraints or schedule.origin_city is not None:
            meta[SCHEDULE_META_KEY] = schedule.to_storage_meta()
        if logistics_meta is not None:
            meta[LOGISTICS_META_KEY] = logistics_meta
        if prefs_dict is not None:
            meta[LOGISTICS_PREFS_META_KEY] = prefs_dict
        if norm_reserves is not None:
            meta[BUDGET_RESERVES_META_KEY] = norm_reserves
        trip.budget_breakdown = meta
        trip.checklist_items = checklist
        if selected_ids:
            _write_plan_sync(db, trip, plan, verified_places, payload.num_people, legs=legs)
        _commit_or_rollback(db)
    except HTTPException:
        db.rollback()
        raise
    return _trip_detail(db, trip, report=report, forecasts=forecasts)


@router.get("")
def list_trips(
    status: Literal["DRAFT", "ACTIVE", "COMPLETED"] | None = None,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    query = db.query(Trip).filter(or_(Trip.owner_id == user.id, Trip.id.in_(db.query(TripMember.trip_id).filter(TripMember.user_id == user.id))))
    if status:
        query = query.filter(Trip.status == status)
    total = query.count()
    trips = query.order_by(Trip.created_at.desc(), Trip.id).offset(offset).limit(limit).all()
    return {"total": total, "items": [_trip_summary(db, t) for t in trips]}


@router.post("/join/{invite_code}")
def join_trip(invite_code: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    try:
        trip = q.add_trip_member_by_invite_code(db, invite_code, user.id)
        # A growing group must see the same recalculated known-ticket estimate without duplicate warnings.
        meta_before = _meta(trip)
        old_party = int(meta_before.get("_party_size", 1))
        old_warnings = list(meta_before.get("_warnings", []))
        party = _party_size(db, trip)
        rows = q.list_itinerary_rows(db, trip.id)
        catalog = _all_places(db, {r.place_id for r in rows if r.place_id})
        costs_changed = False
        for row in rows:
            place = catalog.get(row.place_id)
            if place is not None:
                exact_dec, _ = estimate_itinerary_stop_cost(
                    place,
                    party_size=party,
                    stored_cost=row.estimated_cost,
                    previous_party_size=old_party,
                )
                new_cost = float(exact_dec) if exact_dec is not None else None
                if row.estimated_cost != new_cost:
                    row.estimated_cost = new_cost
                    costs_changed = True
        warnings = [w for w in old_warnings if not (isinstance(w, dict) and w.get("warning_id") == "group_budget")]
        budget_check = compute_trip_budget_summary(
            total_budget=trip.total_budget or 0,
            party_size=party,
            itinerary_rows=rows,
            places_by_id=catalog,
            logistics=read_logistics_meta(meta_before),
            budget_reserves=read_budget_reserves_meta(meta_before),
        )
        if budget_check["estimated_min_total"] > float(trip.total_budget or 0) and float(trip.total_budget or 0) > 0:
            warnings.append({
                "warning_id": "group_budget",
                "type": "BUDGET",
                "severity": "HIGH",
                "title": "Nhóm tăng thành viên",
                "message": "Chi phí dự kiến đã biết vượt ngân sách sau khi thêm thành viên.",
                "suggestion": "Xem lại ngân sách nhóm.",
            })
        meta_updates: dict[str, Any] = {"_party_size": party, "_warnings": warnings}
        if party != old_party or costs_changed or warnings != old_warnings:
            meta_updates["_revision"] = _revision(trip) + 1
        _store_meta(trip, **meta_updates)
        db.commit()
    except LookupError as e:
        db.rollback()
        _error(404, str(e))
    except (ValueError, IntegrityError) as e:
        db.rollback()
        _error(409, str(e) if isinstance(e, ValueError) else "Không thể tham gia hoặc đã là thành viên")
    except SQLAlchemyError:
        db.rollback()
        _error(500, "Không thể cập nhật thành viên chuyến đi lúc này. Vui lòng thử lại.")
    return {"trip_id": trip.id, "joined": True, "trip_summary": _trip_summary(db, trip), "members": q.list_trip_members(db, trip)}


@router.get("/{trip_id}")
def get_trip_detail(trip_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return _trip_detail(db, _get_trip(db, trip_id, user, dates=False))


@router.get("/{trip_id}/rain-options")
async def rain_options(trip_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Read-only weather replanning preview per day/stop with full feasibility verification."""
    from pydantic import ValidationError
    from app.modules.recommendation.reranker import can_repeat_across_days

    trip = _get_trip(db, trip_id, user.id, lock=False)
    start, end = _trip_dates(trip)
    revision = _revision(trip)
    result: dict[str, Any] = {"trip_id": trip_id, "revision": revision, "days": []}
    now = datetime.now(LOCAL_TZ)
    if trip.status != "ACTIVE" or end < now.date():
        return result
    rows = [_ItinerarySnapshot.from_orm(r) for r in q.list_itinerary_rows(db, trip_id)]
    if not rows:
        return result
    days_count = _days_count_from_dates(start, end)
    party = _party_size(db, trip)
    total_budget = float(trip.total_budget or 0)
    trip_meta = _meta(trip)
    trip_logistics = read_logistics_meta(trip_meta) if LOGISTICS_META_KEY in trip_meta else None
    trip_reserves = read_budget_reserves_meta(trip_meta)
    user_notes = str(trip_meta.get("_notes") or "")
    ab_ctx = (
        compute_activity_budget_context(
            total_budget=total_budget,
            party_size=party,
            logistics=trip_logistics,
            budget_reserves=trip_reserves,
        )
        if trip_logistics is not None
        else {}
    )
    managed_accom_ids = {str(x) for x in (ab_ctx.get("managed_accommodation_place_ids") or ())}
    used = {r.place_id for r in rows if r.place_id}
    places = {k: _PlaceSnapshot.from_orm(p) for k, p in _all_places(db, used).items()}
    ids = [r.id for r in rows]
    locked = {rid for rid, in db.query(ActivityCheckin.itinerary_id).filter(ActivityCheckin.itinerary_id.in_(ids))}
    locked.update(
        rid
        for rid, in db.query(Expense.itinerary_id).filter(
            Expense.trip_id == trip_id, Expense.itinerary_id.isnot(None)
        )
    )
    schedule = _trip_schedule(trip)
    transit = set(schedule.transport_only_days) if (schedule is not None and schedule.has_constraints) else set()
    try:
        stored_plan = _stored_plan(
            rows,
            days_count=days_count,
            transport_only_days=schedule.transport_only_days if (schedule is not None and schedule.has_constraints) else None,
            allow_all_transport=bool(schedule is not None and schedule.is_all_transport_only),
        )
    except HTTPException:
        stored_plan = None

    existing_notices = (
        db.query(Notification)
        .filter(
            Notification.trip_id == trip_id,
            Notification.user_id == user.id,
            Notification.type == "WEATHER",
        )
        .all()
    )
    notice_by_item: dict[tuple[str, str], tuple[int, str | None, bool]] = {}
    for n_row in existing_notices:
        ap = dict(n_row.action_payload or {})
        if ap.get("resolved") or ap.get("dismissed"):
            continue
        item_key = (str(ap.get("item_id") or ""), str(ap.get("affected_place_id") or ""))
        if item_key[0] and item_key[1]:
            notice_by_item[item_key] = (
                n_row.id,
                ap.get("suggested_place_id"),
                bool(ap.get("verified")),
            )

    city = _city(trip.destination_city or "")
    indoor = [
        _PlaceSnapshot.from_orm(p)
        for p in db.query(Place)
        .filter(
            Place.verification_status == "verified",
            Place.is_indoor.is_(True),
            Place.city.ilike(f"%{city}%"),
        )
        .all()
        if city
        and p.id not in used
        and str(p.id) not in managed_accom_ids
        and not can_repeat_across_days(p)
        and _place_category(p) != "accommodation"
        and _coordinates(p) is not None
        and str(p.category or "").casefold() not in {"bus", "flight", "train", "intercity_transport"}
    ]
    catalog = {**places, **{p.id: p for p in indoor}}
    db.rollback()

    forecast_cache: dict[tuple[float, float, date, date], list[dict[str, Any]]] = {}
    route_cache: dict[tuple[tuple[float, float], tuple[float, float], str], dict[str, Any]] = {}
    forecasts = await _get_forecasts(start, end, list(places.values()), forecast_cache=forecast_cache)
    daily = {f.get("date"): f for f in forecasts if f.get("available")}
    suggested: set[str] = set()
    empty_days = {d.day_number for d in stored_plan.days if not d.stops} if stored_plan is not None else set()
    validation_ctx = {"transport_only_days": transit | empty_days} if (transit or empty_days) else None

    for number in sorted({r.day_number for r in rows} - transit):
        visit = start + timedelta(days=number - 1)
        if visit < now.date():
            continue
        fc = daily.get(visit.isoformat())
        if not fc:
            continue
        raw_samples = fc.get("rain_samples") if isinstance(fc.get("rain_samples"), list) else []
        has_hourly = len(raw_samples) > 0
        entry: dict[str, Any] = {
            "day_number": number,
            "date": visit.isoformat(),
            "forecast": _format_day_weather(fc),
            "forecast_scope": "HOURLY" if has_hourly else "DAILY",
            "options": [],
        }
        result["days"].append(entry)
        pop = fc.get("rain_probability_percent")
        if not isinstance(pop, (float, int)) or isinstance(pop, bool) or not 70 <= pop <= 100:
            continue
        samples = [
            s
            for s in raw_samples
            if isinstance(s, dict)
            and isinstance(s.get("percent"), (int, float))
            and s["percent"] >= 70
            and (visit > now.date() or str(s.get("time") or "") >= now.strftime("%H:%M"))
        ]
        day_rows = [r for r in rows if r.day_number == number]
        for stop_idx, r in enumerate(day_rows):
            if r.id in locked or r.status not in (None, "PENDING"):
                continue
            src = places.get(r.place_id or "")
            if (
                not src
                or src.is_indoor is not False
                or can_repeat_across_days(src)
                or _place_category(src) == "accommodation"
                or str(src.id) in managed_accom_ids
            ):
                continue
            if not r.start_time or not r.end_time:
                continue
            try:
                a, b = _minutes(r.start_time), _minutes(r.end_time)
            except ValueError:
                continue
            if visit == now.date() and b <= now.hour * 60 + now.minute:
                continue
            # Sample timestamps are 3-hour forecast markers, never an invented exact rain minute.
            near = [s for s in samples if a - 90 <= _minutes(s["time"]) <= b + 90]
            if has_hourly and not near:
                continue

            notice_info = notice_by_item.get((r.id, r.place_id or ""))
            notice_id_str = str(notice_info[0]) if notice_info else None
            preferred_pid = notice_info[1] if (notice_info and notice_info[2]) else None

            origin = _coordinates(src)
            choices = []
            for p in indoor if origin else ():
                distance = calculate_haversine_meters(*origin, *_coordinates(p))
                if distance > 5000 or evaluate_opening_hours(p, a, b, visit_date=visit).fits is not True:
                    continue
                choices.append(
                    (
                        0 if (preferred_pid and p.id == preferred_pid) else 1,
                        p.id in suggested,
                        _place_category(p) != _place_category(src),
                        distance,
                        p.id,
                        p,
                    )
                )

            best: _PlaceSnapshot | None = None
            best_dist = 0.0
            for _, _, _, dist_m, _, cand in sorted(choices, key=lambda x: x[:5])[:8]:
                if stored_plan is not None and 1 <= number <= len(stored_plan.days) and stop_idx < len(stored_plan.days[number - 1].stops):
                    plan_data = stored_plan.model_dump()
                    plan_data["days"][number - 1]["stops"][stop_idx].update(
                        place_id=cand.id,
                        ai_reason="Điểm trong nhà thay thế khi dự báo mưa.",
                    )
                    try:
                        cand_plan = PlanDraft.model_validate(plan_data, context=validation_ctx)
                    except ValidationError:
                        continue
                    cand_ids = {s.place_id for d in cand_plan.days for s in d.stops}
                    cand_places = {pid: catalog[pid] for pid in cand_ids if pid in catalog}
                    cand_report, _ = await _check_plan_snapshot(
                        cand_plan,
                        cand_places,
                        start_date=start,
                        end_date=end,
                        total_budget=total_budget,
                        party_size=party,
                        forecasts=forecasts,
                        incident=True,
                        schedule=schedule,
                        logistics=trip_logistics,
                        budget_reserves=trip_reserves,
                        user_notes=user_notes,
                        forecast_cache=forecast_cache,
                        route_cache=route_cache,
                    )
                    if not cand_report.feasible:
                        continue
                best = cand
                best_dist = dist_m
                break

            curr_exact, _ = estimate_itinerary_stop_cost(src, party_size=party, stored_cost=r.estimated_cost)
            alt_payload: dict[str, Any] | None = None
            cost_delta: float | None = None
            if best is not None:
                suggested.add(best.id)
                alt_exact, _ = estimate_itinerary_stop_cost(best, party_size=party)
                if alt_exact is not None and curr_exact is not None:
                    cost_delta = float(alt_exact - curr_exact)
                dist_km = round(best_dist / 1000.0, 1)
                reason_vi = (
                    f"Địa điểm trong nhà, mở cửa khung {r.start_time}–{r.end_time}, "
                    f"cách {src.name} khoảng {dist_km} km."
                )
                alt_payload = {
                    **place_public(best, visit_date=visit),
                    "party_estimated_cost": float(alt_exact) if alt_exact is not None else None,
                    "cost_delta_vnd": cost_delta,
                    "reason": reason_vi,
                }
            else:
                reason_vi = "Chưa tìm được địa điểm thay thế phù hợp trong khung giờ này."

            effective_pop = float(max((s["percent"] for s in near), default=pop))
            entry["options"].append(
                {
                    "item_id": r.id,
                    "notification_id": notice_id_str,
                    "place_id": r.place_id,
                    "place_name": src.name,
                    "start_time": r.start_time,
                    "end_time": r.end_time,
                    "estimated_cost": float(curr_exact) if curr_exact is not None else None,
                    "rain_probability_percent": effective_pop,
                    "forecast_scope": "HOURLY" if near else "DAILY",
                    "samples": near,
                    "cost_delta_vnd": cost_delta,
                    "reason": reason_vi,
                    "alternative": alt_payload,
                }
            )
    return result


@router.put("/{trip_id}/schedule")
def update_trip_schedule(
    trip_id: str,
    payload: TripScheduleUpdateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Owner-only update of Backend schedule constraints; increments revision only on real change."""
    try:
        trip = _get_trip(db, trip_id, user, lock=True)
        _owner(trip, user)
        _editable(trip)
        if payload.expected_revision is not None and _revision(trip) != payload.expected_revision:
            _error(409, "Chuyến đi đã thay đổi từ thao tác khác. Vui lòng tải lại trước khi cập nhật.", code="CONCURRENT_MODIFICATION")
        start_d, end_d = _trip_dates(trip)
        old_schedule = _trip_schedule(trip)
        try:
            new_schedule = resolve_trip_schedule(
                start_date=start_d,
                end_date=end_d,
                origin_city=payload.origin_city,
                fixed_events=payload.fixed_events,
                transport_only_days=payload.transport_only_days,
                client_activity_windows=payload.activity_windows,
            )
        except ValueError as exc:
            _error(422, str(exc))
        rows = q.list_itinerary_rows(db, trip.id)
        if rows:
            byid = {r.id: r for r in rows}
            protected = {id for (id,) in db.query(ActivityCheckin.itinerary_id).filter(ActivityCheckin.itinerary_id.in_(byid)).distinct().all()}
            protected |= {id for (id,) in db.query(Expense.itinerary_id).filter(Expense.trip_id == trip.id, Expense.itinerary_id.isnot(None)).all()}
            protected |= {r.id for r in rows if r.status not in (None, "PENDING")}
            conflicts = check_schedule_change_conflicts(rows, protected, new_schedule)
            if conflicts:
                _error(409, "Lịch cố định mới xung đột với điểm đã check-in hoặc có chi phí.", issues=conflicts)
        changed = old_schedule is None or old_schedule.fingerprint() != new_schedule.fingerprint()
        updates: dict[str, Any] = {SCHEDULE_META_KEY: new_schedule.to_storage_meta()}
        if changed:
            updates["_revision"] = _revision(trip) + 1
        _store_meta(trip, **updates)
        _commit_or_rollback(db)
    except HTTPException:
        db.rollback()
        raise
    return _trip_detail(db, trip)


@router.get("/{trip_id}/logistics")
async def get_trip_logistics(
    trip_id: str,
    preferred_accommodation_type: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Read trip transportation, accommodation, bookings, grounded lodging suggestions and transfer checks."""
    uid = user.id

    # Phase 1: short read & snapshot (no DB lock held across routing checks).
    trip = _get_trip(db, trip_id, uid, lock=False)
    start_d, end_d = _trip_dates(trip)
    meta = _meta(trip)
    schedule = _trip_schedule(trip)
    logistics = read_logistics_meta(meta)
    budget_reserves = read_budget_reserves_meta(meta)
    rows = q.list_itinerary_rows(db, trip.id)
    places = {pid: _PlaceSnapshot.from_orm(p) for pid, p in _all_places(db, {r.place_id for r in rows if r.place_id}).items()}
    first_place = next((places.get(r.place_id) for r in rows if r.place_id in places), None)
    dest_city = trip.destination_city or ""
    catalog_lodging_candidates = [
        _PlaceSnapshot.from_orm(p)
        for p in db.query(Place)
        .filter(Place.verification_status == "verified", Place.city.ilike(f"%{_city(dest_city)}%"))
        .order_by(Place.rating_score.desc().nullslast(), Place.id)
        .limit(500)
        .all()
    ]
    actual_expenses_raw = db.query(func.sum(Expense.amount)).filter(Expense.trip_id == trip.id).scalar()
    actual_expenses_total = Decimal(str(actual_expenses_raw)) if actual_expenses_raw is not None else Decimal(0)
    party = _party_size(db, trip)
    total_budget = trip.total_budget or 0
    rev = _revision(trip)
    row_snaps = [_ItinerarySnapshot.from_orm(r) for r in rows]
    db.rollback()

    # Phase 2: external routing transfer checks outside DB transaction.
    route_cache: dict[tuple[tuple[float, float], tuple[float, float], str], dict[str, Any]] = {}
    transfer_checks = await compute_logistics_transfer_checks(
        logistics,
        first_place,
        _make_route_provider(route_cache),
    )

    pref_type = preferred_accommodation_type.strip().upper() if preferred_accommodation_type else None
    suggestions = recommend_accommodations(
        catalog_lodging_candidates,
        destination_city=dest_city,
        sightseeing_places=list(places.values()),
        preferred_type=pref_type if pref_type in {"HOTEL", "HOMESTAY", "HOSTEL", "RESORT", "VILLA", "BUNGALOW", "OTHER"} else None,
        limit=3,
    )
    budget_summary = compute_trip_budget_summary(
        total_budget=total_budget,
        party_size=party,
        itinerary_rows=row_snaps,
        places_by_id=places,
        logistics=logistics,
        actual_expenses_total=actual_expenses_total,
        budget_reserves=budget_reserves,
    )
    return {
        "trip_id": trip_id,
        "revision": rev,
        "origin_city": schedule.origin_city if schedule is not None else None,
        "destination": dest_city,
        "start_date": start_d.isoformat(),
        "end_date": end_d.isoformat(),
        "accommodation_required": logistics.get("accommodation_required"),
        "transportation": [format_transport_public(leg) for leg in logistics.get("transportation", [])],
        "accommodations": [format_accommodation_public(stay) for stay in logistics.get("accommodations", [])],
        "accommodation_suggestions": suggestions,
        "accommodation_suggestions_note": (
            None
            if suggestions
            else "Chưa có dữ liệu nơi lưu trú đã xác minh cho thành phố này; bạn có thể tự nhập nơi lưu trú."
        ),
        "bookings": build_bookings_list(logistics),
        "assistant_bookings_snapshot": build_assistant_bookings_snapshot(logistics),
        "transfer_checks": transfer_checks,
        "completeness": compute_logistics_completeness(schedule, logistics),
        "recommendations": logistics.get("recommendations"),
        "budget_reserves": format_budget_reserves_public(budget_reserves),
        "budget_summary": budget_summary,
        "fixed_events": schedule.serialized_fixed_events() if schedule is not None else [],
        "activity_windows": schedule.flat_activity_windows() if schedule is not None else None,
        "transport_only_days": list(schedule.transport_only_days) if schedule is not None else [],
    }


@router.put("/{trip_id}/logistics")
def update_trip_logistics(
    trip_id: str,
    payload: TripLogisticsUpdateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Owner-only atomic update of trip transportation & accommodation; syncs fixed_events and checklist."""
    try:
        trip = _get_trip(db, trip_id, user, lock=True)
        _owner(trip, user)
        _editable(trip)
        current_rev = _revision(trip)
        if payload.expected_revision is not None and current_rev != payload.expected_revision:
            _error(
                409,
                "Dữ liệu chuyến đi đã thay đổi từ thao tác khác. Vui lòng tải lại trước khi lưu.",
                code="CONCURRENT_MODIFICATION",
            )
        start_d, end_d = _trip_dates(trip)
        party = _party_size(db, trip)
        dest_city = trip.destination_city or ""
        place_ids = {a.place_id for a in payload.accommodations if a.place_id}
        catalog_places = _get_verified_places(db, place_ids, dest_city) if place_ids else {}

        try:
            norm_t = normalize_transport_legs(
                payload.transportation,
                start_date=start_d,
                end_date=end_d,
                default_party_size=party,
            )
            norm_a = normalize_accommodations(
                payload.accommodations,
                start_date=start_d,
                end_date=end_d,
                default_party_size=party,
                catalog_places=catalog_places,
            )
            logi_events = build_logistics_fixed_events(norm_t, norm_a, start_date=start_d, end_date=end_d)
        except ValueError as exc:
            _error(422, str(exc))

        old_schedule = _trip_schedule(trip)
        existing_fixed = old_schedule.serialized_fixed_events() if old_schedule is not None else []
        merged_fixed = merge_schedule_fixed_events(existing_fixed, logi_events)
        origin_city = payload.origin_city if payload.origin_city is not None else (old_schedule.origin_city if old_schedule is not None else None)
        explicit_transport = list(old_schedule.explicit_transport_only_days) if (old_schedule is not None and old_schedule.explicit_transport_only_days) else None
        client_windows = list(old_schedule.client_activity_windows) if (old_schedule is not None and old_schedule.client_activity_windows is not None) else None

        try:
            new_schedule = resolve_trip_schedule(
                start_date=start_d,
                end_date=end_d,
                origin_city=origin_city,
                fixed_events=merged_fixed,
                transport_only_days=explicit_transport,
                client_activity_windows=client_windows,
            )
        except ValueError as exc:
            if client_windows is not None:
                try:
                    new_schedule = resolve_trip_schedule(
                        start_date=start_d,
                        end_date=end_d,
                        origin_city=origin_city,
                        fixed_events=merged_fixed,
                        transport_only_days=explicit_transport,
                        client_activity_windows=None,
                    )
                except ValueError as inner:
                    _error(422, str(inner))
            else:
                _error(422, str(exc))

        rows = q.list_itinerary_rows(db, trip.id)
        schedule_conflicts: list[str] = []
        if rows and new_schedule.has_constraints:
            byid = {r.id: r for r in rows}
            protected = {id for (id,) in db.query(ActivityCheckin.itinerary_id).filter(ActivityCheckin.itinerary_id.in_(byid)).distinct().all()}
            protected |= {id for (id,) in db.query(Expense.itinerary_id).filter(Expense.trip_id == trip.id, Expense.itinerary_id.isnot(None)).all()}
            protected |= {r.id for r in rows if r.status not in (None, "PENDING")}
            protected_conflicts = check_schedule_change_conflicts(rows, protected, new_schedule)
            if protected_conflicts:
                _error(
                    409,
                    "Thay đổi giờ di chuyển/lưu trú xung đột với điểm đã check-in hoặc có chi phí.",
                    code="PROTECTED_STOP_SCHEDULE_CONFLICT",
                    issues=protected_conflicts,
                )
            # Check all pending rows against updated schedule without silently deleting itinerary.
            from app.modules.planning.schedule_constraints import validate_stop_within_schedule

            affected_items: list[dict[str, Any]] = []
            trip_notes_for_logi = str(_meta(trip).get("_notes") or "")
            for row in rows:
                err = validate_stop_within_schedule(
                    new_schedule,
                    row.day_number,
                    row.start_time or "",
                    row.end_time or "",
                    place_label=row.place_id or row.id,
                    user_notes=trip_notes_for_logi,
                    enforce_daily_cutoff=True,
                )
                if err:
                    schedule_conflicts.append(err)
                    affected_items.append({
                        "item_id": row.id,
                        "place_id": row.place_id,
                        "day_number": row.day_number,
                        "start_time": row.start_time,
                        "end_time": row.end_time,
                        "reason": err,
                    })
            if schedule_conflicts and not payload.allow_schedule_conflicts:
                _error(
                    409,
                    "Thay đổi giờ phương tiện/lưu trú gây xung đột với lịch tham quan hiện tại. Hãy điều chỉnh lịch trình trước hoặc xác nhận xử lý xung đột.",
                    code="LOGISTICS_SCHEDULE_CONFLICT",
                    issues=schedule_conflicts,
                    affected_items=affected_items,
                )

        new_logistics = {
            "version": LOGISTICS_META_VERSION,
            "transportation": norm_t,
            "accommodations": norm_a,
            "accommodation_required": payload.accommodation_required,
        }
        cur_meta = _meta(trip)
        reserves_provided = "budget_reserves" in payload.model_fields_set
        if reserves_provided:
            try:
                next_reserves = normalize_budget_reserves(payload.budget_reserves) if payload.budget_reserves is not None else None
            except ValueError as exc:
                _error(422, str(exc))
        else:
            next_reserves = read_budget_reserves_meta(cur_meta)

        if next_reserves is not None:
            places_for_check = _all_places(db, {r.place_id for r in rows if r.place_id})
            b_check = compute_trip_budget_summary(
                total_budget=trip.total_budget or 0,
                party_size=party,
                itinerary_rows=rows,
                places_by_id=places_for_check,
                logistics=new_logistics,
                budget_reserves=next_reserves,
            )
            if b_check["within_budget_certain"] is False:
                _error(
                    409,
                    "Phương tiện/lưu trú và khoản dự trù ngân sách kết hợp với lịch trình hiện tại vượt ngân sách chuyến đi.",
                    code="BUDGET_EXCEEDED",
                    budget_summary=b_check,
                )

        trip.checklist_items = merge_checklist_items(trip.checklist_items, logistics=new_logistics)
        next_meta: dict[str, Any] = {
            **cur_meta,
            LOGISTICS_META_KEY: new_logistics,
            "_revision": current_rev + 1,
        }
        if new_schedule.has_constraints or new_schedule.origin_city is not None:
            next_meta[SCHEDULE_META_KEY] = new_schedule.to_storage_meta()
        if reserves_provided:
            if next_reserves is None:
                next_meta.pop(BUDGET_RESERVES_META_KEY, None)
            else:
                next_meta[BUDGET_RESERVES_META_KEY] = next_reserves
        trip.budget_breakdown = next_meta
        _commit_or_rollback(db)
    except HTTPException:
        db.rollback()
        raise
    detail = _trip_detail(db, trip)
    return {
        **detail,
        "schedule_conflicts": schedule_conflicts,
    }


@router.patch("/{trip_id}/budget-reserves")
def update_trip_budget_reserves(
    trip_id: str,
    payload: BudgetReservesUpdateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Owner-only atomic update/clear of budget reserves and/or total_budget with OCC and budget guard."""
    try:
        trip = _get_trip(db, trip_id, user, lock=True)
        _owner(trip, user)
        _editable(trip)
        current_rev = _revision(trip)
        if payload.expected_revision is not None and current_rev != payload.expected_revision:
            _error(
                409,
                "Chuyến đi đã thay đổi từ thao tác khác. Vui lòng tải lại trước khi cập nhật dự trù ngân sách.",
                code="CONCURRENT_MODIFICATION",
            )
        cur_meta = _meta(trip)
        old_reserves = read_budget_reserves_meta(cur_meta)
        reserves_provided = "budget_reserves" in payload.model_fields_set
        if reserves_provided:
            try:
                next_reserves = normalize_budget_reserves(payload.budget_reserves) if payload.budget_reserves is not None else None
            except ValueError as exc:
                _error(422, str(exc))
        else:
            next_reserves = old_reserves

        old_budget = Decimal(str(trip.total_budget or 0))
        next_budget = payload.total_budget if payload.total_budget is not None else old_budget
        rows = q.list_itinerary_rows(db, trip.id)
        places_for_check = _all_places(db, {r.place_id for r in rows if r.place_id})
        party = _party_size(db, trip)
        b_check = compute_trip_budget_summary(
            total_budget=next_budget,
            party_size=party,
            itinerary_rows=rows,
            places_by_id=places_for_check,
            logistics=read_logistics_meta(cur_meta),
            budget_reserves=next_reserves,
        )
        if b_check["within_budget_certain"] is False:
            _error(
                409,
                "Tổng chi phí và khoản dự trù ngân sách tối thiểu vượt ngân sách chuyến đi.",
                code="BUDGET_EXCEEDED",
                budget_summary=b_check,
            )

        changed = (
            budget_reserves_fingerprint(old_reserves) != budget_reserves_fingerprint(next_reserves)
            or next_budget != old_budget
        )
        if changed:
            trip.total_budget = next_budget
            next_meta = {
                **cur_meta,
                **{k: float(v) for k, v in allocate_budget(next_budget).items()},
                "_revision": current_rev + 1,
            }
            if next_reserves is None:
                next_meta.pop(BUDGET_RESERVES_META_KEY, None)
            else:
                next_meta[BUDGET_RESERVES_META_KEY] = next_reserves
            trip.budget_breakdown = next_meta
            _commit_or_rollback(db)
    except HTTPException:
        db.rollback()
        raise
    return _trip_detail(db, trip)


@router.patch("/{trip_id}/bookings/{booking_id}")
def patch_trip_booking_status(
    trip_id: str,
    booking_id: str,
    payload: BookingStatusUpdateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Owner-only update of a single booking status; syncs schedule fixed_events & checklist atomically."""
    try:
        trip = _get_trip(db, trip_id, user, lock=True)
        _owner(trip, user)
        _editable(trip)
        current_rev = _revision(trip)
        if payload.expected_revision is not None and current_rev != payload.expected_revision:
            _error(
                409,
                "Dữ liệu chuyến đi đã thay đổi từ thao tác khác. Vui lòng tải lại trước khi cập nhật.",
                code="CONCURRENT_MODIFICATION",
            )
        start_d, end_d = _trip_dates(trip)
        current_logistics = read_logistics_meta(_meta(trip))
        try:
            updated_logistics, booking_entry = update_single_booking_status(
                current_logistics, booking_id, payload.booking_status
            )
        except ValueError as exc:
            _error(422, str(exc))
        if booking_entry is None:
            _error(404, "Không tìm thấy mục đặt chỗ trong chuyến đi")

        # Sync fixed_events (e.g., cancelled transport/stay frees up its logi:* slots).
        old_schedule = _trip_schedule(trip)
        logi_events = build_logistics_fixed_events(
            updated_logistics["transportation"],
            updated_logistics["accommodations"],
            start_date=start_d,
            end_date=end_d,
        )
        merged_fixed = merge_schedule_fixed_events(
            old_schedule.serialized_fixed_events() if old_schedule is not None else [],
            logi_events,
        )
        new_schedule = resolve_trip_schedule(
            start_date=start_d,
            end_date=end_d,
            origin_city=old_schedule.origin_city if old_schedule is not None else None,
            fixed_events=merged_fixed,
            transport_only_days=(
                list(old_schedule.explicit_transport_only_days)
                if (old_schedule is not None and old_schedule.explicit_transport_only_days)
                else None
            ),
        )
        trip.checklist_items = merge_checklist_items(trip.checklist_items, logistics=updated_logistics)
        meta_updates: dict[str, Any] = {
            LOGISTICS_META_KEY: updated_logistics,
            "_revision": current_rev + 1,
        }
        if new_schedule.has_constraints or new_schedule.origin_city is not None:
            meta_updates[SCHEDULE_META_KEY] = new_schedule.to_storage_meta()
        _store_meta(trip, **meta_updates)
        _commit_or_rollback(db)
    except HTTPException:
        db.rollback()
        raise

    detail = _trip_detail(db, trip)
    return {
        "trip_id": trip.id,
        "revision": detail["revision"],
        "booking": booking_entry,
        "assistant_bookings_snapshot": detail["assistant_bookings_snapshot"],
        "checklist": detail["checklist"],
        "budget_summary": detail["budget_summary"],
    }


@router.post("/{trip_id}/generate", dependencies=[Depends(require_ai_rate_limit)])
async def generate_trip_plan(trip_id: str, payload: GenerateTripRequest, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    uid = user.id

    # Phase 1: short read & snapshot (no row lock held across external APIs).
    trip = _get_trip(db, trip_id, uid, lock=False)
    _owner(trip, uid)
    if trip.status != "DRAFT":
        _error(409, "Chỉ tạo lại lịch nháp")
    start_d, end_d = _trip_dates(trip)
    days_count = _days_count_from_dates(start_d, end_d)
    trip_meta = _meta(trip)
    initial_schedule = _trip_schedule(trip)
    expected_schedule_fp = initial_schedule.fingerprint() if initial_schedule is not None else ""
    expected_revision = _revision(trip)
    if payload.expected_revision is not None and expected_revision != payload.expected_revision:
        _error(409, "Chuyến đi đã thay đổi từ thao tác khác. Vui lòng tải lại trước khi tạo lại lịch trình.", code="CONCURRENT_MODIFICATION")
    expected_status = trip.status
    expected_budget = float(trip.total_budget or 0)
    destination_city = trip.destination_city or ""
    party = _effective_generate_party_size(db, trip, payload)
    expected_fp = _itinerary_fingerprint(q.list_itinerary_rows(db, trip.id))
    known_places = {} if (initial_schedule is not None and initial_schedule.is_all_transport_only) else _load_generation_candidates(db, destination_city)

    existing_logistics = read_logistics_meta(trip_meta) if LOGISTICS_META_KEY in trip_meta else None
    existing_reserves = read_budget_reserves_meta(trip_meta)
    expected_reserves_fp = budget_reserves_fingerprint(existing_reserves)
    reserves_provided = "budget_reserves" in payload.model_fields_set
    if reserves_provided:
        try:
            effective_reserves = normalize_budget_reserves(payload.budget_reserves) if payload.budget_reserves is not None else None
        except ValueError as exc:
            _error(422, str(exc))
    else:
        effective_reserves = existing_reserves
    prefs_dict = trip_meta.get(LOGISTICS_PREFS_META_KEY)
    stored_travel_styles = list(trip_meta.get("_travel_style") or ())
    stored_preferences = list(trip_meta.get("_preferences") or ())
    resolved_logistics, schedule, logistics_warnings, rem_budget, logi_summary, activity_budget_ctx = _resolve_generation_logistics_and_schedule(
        destination_city=destination_city,
        start_date=start_d,
        end_date=end_d,
        party_size=party,
        total_budget=expected_budget,
        origin_city=initial_schedule.origin_city if initial_schedule is not None else None,
        existing_logistics=existing_logistics,
        existing_schedule=initial_schedule,
        preferences=prefs_dict,
        known_places=known_places,
        explicit_transport_only_days=(
            list(initial_schedule.explicit_transport_only_days)
            if (initial_schedule is not None and initial_schedule.explicit_transport_only_days)
            else None
        ),
        client_activity_windows=(
            list(initial_schedule.client_activity_windows)
            if (initial_schedule is not None and initial_schedule.client_activity_windows is not None)
            else None
        ),
        budget_reserves=effective_reserves,
    )
    db.rollback()

    # Phase 2: external AI, Weather and Maps calls outside DB transaction.
    forecast_cache: dict[tuple[float, float, date, date], list[dict[str, Any]]] = {}
    route_cache: dict[tuple[tuple[float, float], tuple[float, float], str], dict[str, Any]] = {}
    plan, gen_diag, report, forecasts = await _generate_plan_and_validate(
        destination_city=destination_city,
        start_date=start_d,
        end_date=end_d,
        total_budget=expected_budget,
        party_size=party,
        notes=payload.notes,
        known_places=known_places,
        schedule=schedule,
        logistics=resolved_logistics,
        budget_reserves=effective_reserves,
        remaining_budget_for_activities_vnd=rem_budget,
        logistics_summary=logi_summary,
        activity_budget_vnd=activity_budget_ctx,
        travel_styles=stored_travel_styles,
        preferences=stored_preferences,
        forecast_cache=forecast_cache,
        route_cache=route_cache,
    )
    selected_ids = {s.place_id for d in plan.days for s in d.stops}
    selected_snaps = {pid: known_places[pid] for pid in selected_ids if pid in known_places}
    for w in logistics_warnings:
        if w not in report.warnings:
            report.warnings.append(w)
    legs = await _compute_plan_legs(plan, selected_snaps, route_cache=route_cache) if selected_ids else {}
    checklist = _build_checklist(start_d, days_count, forecasts, list(selected_snaps.values()), destination_city, schedule=schedule)

    # Phase 3: short locked write transaction with optimistic concurrency verification.
    try:
        trip = _get_trip(db, trip_id, uid, lock=True)
        _owner(trip, uid)
        current_start, current_end = _trip_dates(trip)
        current_fp = _itinerary_fingerprint(q.list_itinerary_rows(db, trip.id))
        current_schedule = _trip_schedule(trip)
        current_schedule_fp = current_schedule.fingerprint() if current_schedule is not None else ""
        current_reserves_fp = budget_reserves_fingerprint(read_budget_reserves_meta(_meta(trip)))
        if (
            trip.status != expected_status
            or _revision(trip) != expected_revision
            or current_fp != expected_fp
            or current_schedule_fp != expected_schedule_fp
            or current_reserves_fp != expected_reserves_fp
            or _effective_generate_party_size(db, trip, payload) != party
            or (current_start, current_end) != (start_d, end_d)
            or float(trip.total_budget or 0) != expected_budget
        ):
            _error(409, "Chuyến đi đã thay đổi trong lúc tạo lịch trình. Vui lòng tải lại và thử lại.", code="CONCURRENT_MODIFICATION")
        verified_places = _get_verified_places(db, selected_ids, destination_city) if selected_ids else {}
        if selected_ids - verified_places.keys():
            _error(422, "Địa điểm chưa được xác minh")
        _write_plan_sync(db, trip, plan, verified_places, party, legs=legs)
        next_meta: dict[str, Any] = {
            **_meta(trip),
            "_party_size": party,
            "_warnings": _warnings(report),
            "_revision": expected_revision + 1,
        }
        if gen_diag is not None:
            next_meta[GENERATION_META_KEY] = gen_diag
        if schedule.has_constraints or schedule.origin_city is not None:
            next_meta[SCHEDULE_META_KEY] = schedule.to_storage_meta()
        if resolved_logistics is not None:
            next_meta[LOGISTICS_META_KEY] = resolved_logistics
        if reserves_provided:
            if effective_reserves is None:
                next_meta.pop(BUDGET_RESERVES_META_KEY, None)
            else:
                next_meta[BUDGET_RESERVES_META_KEY] = effective_reserves
        trip.budget_breakdown = next_meta
        trip.checklist_items = merge_checklist_items(
            trip.checklist_items,
            generated_base_labels=checklist,
            logistics=resolved_logistics if resolved_logistics is not None else read_logistics_meta(_meta(trip)),
        )
        _commit_or_rollback(db)
    except HTTPException:
        db.rollback()
        raise
    return {**_trip_detail(db, trip, report=report, forecasts=forecasts), "plan": plan.model_dump(mode="json"), "feasibility": report.as_dict()}


@router.put("/{trip_id}/manual-edit")
async def validate_manual_edit(trip_id: str, payload: ManualEdit | PlanSubmission, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    uid = user.id

    # Phase 1: short read & snapshot (no row lock held across external APIs).
    trip = _get_trip(db, trip_id, uid, lock=False)
    _editable(trip)
    start_d, end_d = _trip_dates(trip)
    schedule = _trip_schedule(trip)
    expected_schedule_fp = schedule.fingerprint() if schedule is not None else ""
    plan = _submission_to_plan(payload, schedule)
    if len(plan.days) != _days_count_from_dates(start_d, end_d):
        _error(422, "Số ngày lịch trình không khớp chuyến đi")
    expected_revision = _revision(trip)
    if payload.expected_revision is not None and expected_revision != payload.expected_revision:
        _error(409, "Lịch trình đã thay đổi từ thao tác khác. Vui lòng tải lại và thử lại.", code="CONCURRENT_MODIFICATION")
    expected_status = trip.status
    expected_budget = float(trip.total_budget or 0)
    destination_city = trip.destination_city or ""
    party = _party_size(db, trip, payload.party_size if isinstance(payload, PlanSubmission) else 1)
    trip_meta = _meta(trip)
    trip_logistics = read_logistics_meta(trip_meta) if LOGISTICS_META_KEY in trip_meta else None
    trip_reserves = read_budget_reserves_meta(trip_meta)
    expected_reserves_fp = budget_reserves_fingerprint(trip_reserves)
    prior = q.list_itinerary_rows(db, trip.id)
    if isinstance(payload, ManualEdit):
        prior_ids = {r.id for r in prior}
        supplied_ids = [item.item_id for d in payload.days for item in d.items if item.item_id]
        unknown_item_ids = set(supplied_ids) - prior_ids
        if unknown_item_ids:
            foreign = (
                db.query(Itinerary.id)
                .filter(Itinerary.id.in_(unknown_item_ids), Itinerary.trip_id != trip.id)
                .first()
            )
            if foreign is not None:
                _error(422, "item_id không thuộc chuyến đi hiện tại.", code="FOREIGN_ITEM_ID")
            _error(
                409,
                "item_id không tồn tại hoặc đã bị xóa khỏi lịch trình. Vui lòng tải lại trước khi lưu.",
                code="STALE_ITEM_ID",
            )
    expected_fp = _itinerary_fingerprint(prior)
    unchanged_visits = frozenset(
        (r.day_number, r.place_id, r.start_time, r.end_time) for r in prior
    ) if isinstance(payload, ManualEdit) else frozenset()
    place_ids = {s.place_id for d in plan.days for s in d.stops}
    place_snaps = {pid: _PlaceSnapshot.from_orm(p) for pid, p in _get_verified_places(db, place_ids, destination_city).items()} if place_ids else {}
    if isinstance(payload, ManualEdit) and place_ids:
        missing_place_ids = place_ids - place_snaps.keys()
        if missing_place_ids:
            other_city_place = (
                db.query(Place)
                .filter(Place.id.in_(missing_place_ids), Place.verification_status == "verified")
                .first()
            )
            if other_city_place is not None and _city(other_city_place.city or "").casefold() != _city(destination_city).casefold():
                _error(
                    422,
                    f"Địa điểm '{other_city_place.name}' thuộc {other_city_place.city}, không khớp điểm đến {destination_city} của chuyến đi.",
                    code="PLACE_CITY_MISMATCH",
                )
    db.rollback()

    # Phase 2: external Weather & Maps verification outside DB transaction.
    forecast_cache: dict[tuple[float, float, date, date], list[dict[str, Any]]] = {}
    route_cache: dict[tuple[tuple[float, float], tuple[float, float], str], dict[str, Any]] = {}
    report, forecasts = await _check_plan_snapshot(
        plan,
        place_snaps,
        start_date=start_d,
        end_date=end_d,
        total_budget=expected_budget,
        party_size=party,
        schedule=schedule,
        unchanged_visits=unchanged_visits,
        logistics=trip_logistics,
        budget_reserves=trip_reserves,
        user_notes=str(trip_meta.get("_notes") or ""),
        forecast_cache=forecast_cache,
        route_cache=route_cache,
    )
    if isinstance(payload, PlanSubmission):
        return {"status": "DRAFT", "plan": plan.model_dump(mode="json"), "feasibility": report.as_dict()}
    _require_feasible(report)
    legs = await _compute_plan_legs(plan, place_snaps, route_cache=route_cache) if place_ids else {}
    ids = {(d.day_number, i): item.item_id for d in payload.days for i, item in enumerate(d.items) if item.item_id}

    # Phase 3: short locked write transaction with concurrency check.
    try:
        trip = _get_trip(db, trip_id, uid, lock=True)
        _editable(trip)
        current_start, current_end = _trip_dates(trip)
        current_fp = _itinerary_fingerprint(q.list_itinerary_rows(db, trip.id))
        current_schedule = _trip_schedule(trip)
        current_schedule_fp = current_schedule.fingerprint() if current_schedule is not None else ""
        current_reserves_fp = budget_reserves_fingerprint(read_budget_reserves_meta(_meta(trip)))
        if (
            trip.status != expected_status
            or _revision(trip) != expected_revision
            or current_fp != expected_fp
            or current_schedule_fp != expected_schedule_fp
            or current_reserves_fp != expected_reserves_fp
            or _party_size(db, trip) != party
            or (current_start, current_end) != (start_d, end_d)
            or float(trip.total_budget or 0) != expected_budget
        ):
            _error(409, "Lịch trình đã được cập nhật bởi thao tác khác. Vui lòng tải lại và thử lại.", code="CONCURRENT_MODIFICATION")
        verified_places = _get_verified_places(db, place_ids, destination_city) if place_ids else {}
        if place_ids - verified_places.keys():
            _error(422, "Địa điểm chưa được xác minh")
        _write_plan_sync(db, trip, plan, verified_places, party, legs=legs, existing_ids=ids)
        _store_meta(trip, _revision=expected_revision + 1, _warnings=_warnings(report))
        _commit_or_rollback(db)
    except HTTPException:
        db.rollback()
        raise
    return {"saved": True, "updated_trip": _trip_detail(db, trip, report=report, forecasts=forecasts), "feasibility_warnings": _warnings(report)}


@router.post("/{trip_id}/replan-feedback", dependencies=[Depends(require_ai_rate_limit)])
async def replan_feedback(
    trip_id: str,
    payload: ReplanFeedbackRequest | FrontendFeedback,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    uid = user.id
    forecast_cache: dict[tuple[float, float, date, date], list[dict[str, Any]]] = {}
    route_cache: dict[tuple[tuple[float, float], tuple[float, float], str], dict[str, Any]] = {}

    if isinstance(payload, ReplanFeedbackRequest):
        # Read-only preview: never acquire a DB write lock.
        trip = _get_trip(db, trip_id, uid, lock=False)
        _editable(trip)
        start_d, end_d = _trip_dates(trip)
        schedule = _trip_schedule(trip)
        if payload.plan.expected_revision is not None and payload.plan.expected_revision != _revision(trip):
            _error(409, "Lịch trình đã thay đổi. Vui lòng tải lại trước khi xem đề xuất.", code="CONCURRENT_MODIFICATION")
        plan = _submission_to_plan(payload.plan, schedule)
        party = _party_size(db, trip, payload.plan.party_size)
        expected_budget = float(trip.total_budget or 0)
        if payload.day_number > len(plan.days):
            _error(422, "Ngày không hợp lệ")
        if schedule is not None and payload.day_number in schedule.transport_only_days:
            _error(409, "Không thể đổi điểm tham quan trong ngày chỉ di chuyển")
        day = plan.days[payload.day_number - 1]
        if payload.stop_index >= len(day.stops) or day.stops[payload.stop_index].place_id != payload.rejected_place_id:
            _error(409, "Phản hồi không khớp địa điểm")
        stored_rows = q.list_itinerary_rows(db, trip.id)
        # The preview can reorder stops. Match the persisted visit independently of its client index.
        for row in stored_rows:
            if row.day_number != payload.day_number or row.place_id != payload.rejected_place_id:
                continue
            if row.status not in (None, "PENDING") or db.query(ActivityCheckin.id).filter(
                ActivityCheckin.itinerary_id == row.id
            ).first() is not None:
                _error(409, "Không thể đề xuất thay đổi điểm đã hoàn thành hoặc đã check-in.")
        trip_meta_preview = _meta(trip)
        trip_logistics = read_logistics_meta(trip_meta_preview) if LOGISTICS_META_KEY in trip_meta_preview else None
        trip_reserves = read_budget_reserves_meta(trip_meta_preview)
        affected_orm = db.get(Place, payload.rejected_place_id)
        if not affected_orm:
            _error(404, "Không tìm thấy địa điểm")
        affected = _PlaceSnapshot.from_orm(affected_orm)
        candidates = [
            _PlaceSnapshot.from_orm(p)
            for p in db.query(Place)
            .filter(Place.verification_status == "verified", Place.city.ilike(f"%{_city(trip.destination_city or '')}%"))
            .all()
        ]
        plan_place_ids = {s.place_id for d in plan.days for s in d.stops}
        base_places = {pid: _PlaceSnapshot.from_orm(p) for pid, p in _get_verified_places(db, plan_place_ids, trip.destination_city or "").items()}
        for c in candidates:
            base_places[c.id] = c
        db.rollback()

        forecasts = await _get_forecasts(start_d, end_d, [affected], forecast_cache=forecast_cache)

        async def check(candidate: PlanDraft):
            cand_ids = {s.place_id for d in candidate.days for s in d.stops}
            cand_places = {pid: base_places[pid] for pid in cand_ids if pid in base_places}
            rep, _ = await _check_plan_snapshot(
                candidate,
                cand_places,
                start_date=start_d,
                end_date=end_d,
                total_budget=expected_budget,
                party_size=party,
                forecasts=forecasts,
                schedule=schedule,
                logistics=trip_logistics,
                budget_reserves=trip_reserves,
                user_notes=str(trip_meta_preview.get("_notes") or ""),
                forecast_cache=forecast_cache,
                route_cache=route_cache,
            )
            return rep

        rain = any(x in payload.feedback_reason.casefold() for x in ("mưa", "rain", "ngoài trời", "outdoor"))
        preview_styles = list(trip_meta_preview.get("_travel_style") or ())
        preview_prefs = list(trip_meta_preview.get("_preferences") or ())
        preview_profile = (
            {"travel_styles": preview_styles, "food_preferences": preview_prefs}
            if (preview_styles or preview_prefs)
            else None
        )
        edit_ranking = EditRanking(payload.feedback_reason)
        edit_ranking.verify_place_id = payload.verify_place_id
        if payload.verify_place_id and payload.plan.expected_revision is None:
            _error(422, "Cần phiên bản lịch trình để kiểm tra lại địa điểm.")
        result = await propose_replacement(
            plan,
            day_number=payload.day_number,
            stop_index=payload.stop_index,
            affected_place=affected,
            candidates=candidates,
            check_feasible=check,
            trigger="rain" if rain else "feedback",
            visit_date=trip_day_date(start_d, payload.day_number),
            profile=preview_profile,
            preview_only=True,
            edit_ranking=edit_ranking,
            max_attempts=20,
            verification_timeout_seconds=34.0 if payload.verify_place_id else 12.0,
        )
        if payload.verify_place_id and result.plan is not None and result.candidate.id != payload.verify_place_id:
            _error(409, "Địa điểm đã thay đổi. Vui lòng xem lại đề xuất.")
        if result.plan is None:
            messages = {
                "NO_MATCH": "Không có điểm phù hợp sau khi lọc lịch và giờ mở cửa. Hãy chọn điểm hoặc giờ khác.",
                "TIMEOUT": "Chưa kiểm tra xong trong thời gian chờ. Lịch vẫn giữ nguyên.",
                "NETWORK": "Chưa kết nối được dịch vụ kiểm tra. Hãy thử lại.",
                "RATE_LIMIT": "Dịch vụ kiểm tra đang giới hạn lượt gọi. Vui lòng thử lại sau.",
                "ROUTE_UNVERIFIED": "Chưa xác minh được thời gian di chuyển. Hãy kiểm tra đường đi trước khi chọn.",
            }
            # Retain the model's actual pick independently from the validation result.
            considered = edit_ranking.first_pick
            return {
                "status": "no_replacement",
                "preview_version": "R4",
                "considered_by_gemini": (
                    {"name": considered.name, "reason": edit_ranking.reasons[considered.id]}
                    if considered is not None and considered != result.reference else None
                ),
                "reason": result.reason,
                "message": messages.get(result.reason, "Chưa xác minh đủ giờ mở cửa, chi phí, thời tiết hoặc thời gian đi lại cho phương án mới."),
                "edit_ai": edit_ranking.public(result.reference),
                "reference_place_id": result.reference.id if result.reference is not None else None,
                "reference_name": result.reference.name if result.reference is not None else None,
            }
        return {
            "status": "DRAFT",
            "plan": result.plan.model_dump(mode="json"),
            "replacement_place_id": result.candidate.id,
            "preview_version": "R4",
            "edit_ai": edit_ranking.public(result.candidate),
            "replacement_place": place_public(result.candidate, visit_date=trip_day_date(start_d, payload.day_number)),
            "budget_certain": result.report.budget_certain,
            "feasibility": result.report.as_dict(),
        }

    # FrontendFeedback path: regenerate DRAFT with short read -> external AI/Weather/Maps -> short locked write.
    trip = _get_trip(db, trip_id, uid, lock=False)
    _editable(trip)
    _owner(trip, uid)
    if trip.status != "DRAFT":
        _error(409, "Dùng manual-edit hoặc resolve-conflict cho lịch đã áp dụng")
    start_d, end_d = _trip_dates(trip)
    days_count = _days_count_from_dates(start_d, end_d)
    schedule = _trip_schedule(trip)
    expected_schedule_fp = schedule.fingerprint() if schedule is not None else ""
    rows = q.list_itinerary_rows(db, trip.id)
    old = {r.id: r for r in rows}
    requested = set(payload.rejected_item_ids)
    if requested - old.keys():
        _error(422, "item_id không thuộc chuyến đi")
    excluded = {old[i].place_id for i in requested}
    required = {r.place_id for r in rows if r.id not in requested} - excluded if requested else set()
    trip_meta = _meta(trip)
    notes = "\n".join([trip_meta.get("_notes", ""), "Phản hồi: " + "; ".join(payload.selected_reasons), payload.custom_feedback])
    party = _party_size(db, trip)
    expected_revision = _revision(trip)
    expected_status = trip.status
    expected_budget = float(trip.total_budget or 0)
    expected_fp = _itinerary_fingerprint(rows)
    destination_city = trip.destination_city or ""
    existing_logistics = read_logistics_meta(trip_meta) if LOGISTICS_META_KEY in trip_meta else None
    existing_reserves = read_budget_reserves_meta(trip_meta)
    expected_reserves_fp = budget_reserves_fingerprint(existing_reserves)
    stored_travel_styles = list(trip_meta.get("_travel_style") or ())
    stored_preferences = list(trip_meta.get("_preferences") or ())
    activity_budget_ctx = compute_activity_budget_context(
        total_budget=expected_budget,
        party_size=party,
        logistics=existing_logistics,
        budget_reserves=existing_reserves,
    )
    rem_budget = (
        float(activity_budget_ctx["remaining_max_vnd"])
        if (activity_budget_ctx["logistics_cost_status"] != "NONE" or existing_reserves is not None or expected_budget == 0)
        else (float(expected_budget) if expected_budget > 0 else None)
    )
    logi_summary = build_logistics_summary_for_ai(existing_logistics)
    known_places = {} if (schedule is not None and schedule.is_all_transport_only) else _load_generation_candidates(db, destination_city, required_ids=required)
    db.rollback()

    # Phase 2: external calls outside DB transaction.
    plan, gen_diag, report, forecasts = await _generate_plan_and_validate(
        destination_city=destination_city,
        start_date=start_d,
        end_date=end_d,
        total_budget=expected_budget,
        party_size=party,
        notes=notes,
        known_places=known_places,
        required_ids=required,
        excluded_ids=excluded,
        schedule=schedule,
        logistics=existing_logistics,
        budget_reserves=existing_reserves,
        remaining_budget_for_activities_vnd=rem_budget,
        logistics_summary=logi_summary,
        activity_budget_vnd=activity_budget_ctx,
        travel_styles=stored_travel_styles,
        preferences=stored_preferences,
        forecast_cache=forecast_cache,
        route_cache=route_cache,
    )
    selected_ids = {s.place_id for d in plan.days for s in d.stops}
    selected_snaps = {pid: known_places[pid] for pid in selected_ids if pid in known_places}
    legs = await _compute_plan_legs(plan, selected_snaps, route_cache=route_cache) if selected_ids else {}
    checklist = _build_checklist(start_d, days_count, forecasts, list(selected_snaps.values()), destination_city, schedule=schedule)

    # Phase 3: short locked write transaction with concurrency detection.
    try:
        trip = _get_trip(db, trip_id, uid, lock=True)
        _editable(trip)
        _owner(trip, uid)
        current_fp = _itinerary_fingerprint(q.list_itinerary_rows(db, trip.id))
        current_schedule = _trip_schedule(trip)
        current_schedule_fp = current_schedule.fingerprint() if current_schedule is not None else ""
        current_reserves_fp = budget_reserves_fingerprint(read_budget_reserves_meta(_meta(trip)))
        if (
            trip.status != expected_status
            or _revision(trip) != expected_revision
            or current_fp != expected_fp
            or current_schedule_fp != expected_schedule_fp
            or current_reserves_fp != expected_reserves_fp
            or _party_size(db, trip) != party
            or float(trip.total_budget or 0) != expected_budget
        ):
            _error(409, "Lịch trình đã thay đổi trong lúc tạo phương án mới. Vui lòng tải lại và thử lại.", code="CONCURRENT_MODIFICATION")
        verified_places = _get_verified_places(db, selected_ids, destination_city) if selected_ids else {}
        if selected_ids - verified_places.keys():
            _error(422, "Địa điểm chưa được xác minh")
        _write_plan_sync(db, trip, plan, verified_places, party, legs=legs)
        meta_updates: dict[str, Any] = {
            "_party_size": party,
            "_warnings": _warnings(report),
            "_revision": expected_revision + 1,
        }
        if gen_diag is not None:
            meta_updates[GENERATION_META_KEY] = gen_diag
        _store_meta(trip, **meta_updates)
        trip.checklist_items = merge_checklist_items(
            trip.checklist_items,
            generated_base_labels=checklist,
            logistics=read_logistics_meta(_meta(trip)),
        )
        _commit_or_rollback(db)
    except HTTPException:
        db.rollback()
        raise
    return {**_trip_detail(db, trip, report=report, forecasts=forecasts), "replan_summary": "Đã tạo lịch nháp mới theo phản hồi."}


@router.post("/{trip_id}/apply")
async def apply_trip_plan(
    trip_id: str,
    payload: PlanSubmission | EmptyApply | None = Body(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    uid = user.id
    req_expected_revision = getattr(payload, "expected_revision", None)
    if isinstance(payload, EmptyApply):
        payload = None

    # Phase 1: short read & snapshot.
    trip = _get_trip(db, trip_id, uid, lock=False)
    _owner(trip, uid)
    _editable(trip)
    if req_expected_revision is not None and _revision(trip) != req_expected_revision:
        _error(409, "Lịch trình đã thay đổi từ thao tác khác. Vui lòng tải lại trước khi áp dụng.", code="CONCURRENT_MODIFICATION")
    if trip.status == "ACTIVE":
        if payload is not None:
            _error(409, "Lịch đã áp dụng; dùng manual-edit")
        return _trip_detail(db, trip)
    start_d, end_d = _trip_dates(trip)
    days_count = _days_count_from_dates(start_d, end_d)
    schedule = _trip_schedule(trip)
    expected_schedule_fp = schedule.fingerprint() if schedule is not None else ""
    apply_meta = _meta(trip)
    trip_logistics = read_logistics_meta(apply_meta) if LOGISTICS_META_KEY in apply_meta else None
    trip_reserves = read_budget_reserves_meta(apply_meta)
    expected_reserves_fp = budget_reserves_fingerprint(trip_reserves)
    rows = q.list_itinerary_rows(db, trip.id)
    if payload is not None:
        plan = _submission_to_plan(payload, schedule)
    else:
        plan = _stored_plan(
            rows,
            days_count=days_count,
            transport_only_days=schedule.transport_only_days if (schedule is not None and schedule.has_constraints) else None,
            allow_all_transport=bool(schedule is not None and schedule.is_all_transport_only),
        )
    if len(plan.days) != days_count:
        _error(422, "Số ngày lịch trình không khớp chuyến đi")
    party = _party_size(db, trip, payload.party_size if payload else 1)
    expected_revision = _revision(trip)
    expected_status = trip.status
    expected_budget = float(trip.total_budget or 0)
    expected_fp = _itinerary_fingerprint(rows)
    destination_city = trip.destination_city or ""
    place_ids = {s.place_id for d in plan.days for s in d.stops}
    place_snaps = {pid: _PlaceSnapshot.from_orm(p) for pid, p in _get_verified_places(db, place_ids, destination_city).items()} if place_ids else {}
    db.rollback()

    # Phase 2: external Weather & Maps verification outside DB transaction.
    forecast_cache: dict[tuple[float, float, date, date], list[dict[str, Any]]] = {}
    route_cache: dict[tuple[tuple[float, float], tuple[float, float], str], dict[str, Any]] = {}
    report, forecasts = await _check_plan_snapshot(
        plan,
        place_snaps,
        start_date=start_d,
        end_date=end_d,
        total_budget=expected_budget,
        party_size=party,
        schedule=schedule,
        logistics=trip_logistics,
        budget_reserves=trip_reserves,
        user_notes=str(apply_meta.get("_notes") or ""),
        forecast_cache=forecast_cache,
        route_cache=route_cache,
    )
    _require_feasible(report)
    # R1.3 / R2: Reject activating a trip whose nightly accommodation coverage is definitively below party_size
    # (never sum capacity across unrelated nights; preserve explicit UNKNOWN when capacity data is missing).
    accom_cap = evaluate_accommodation_nightly_capacity(
        trip_logistics,
        party_size=party,
        start_date=start_d,
        days_count=days_count,
    )
    if accom_cap["has_insufficient_coverage"]:
        night_parts = []
        for entry in accom_cap["insufficient_nights"]:
            if entry.get("night"):
                night_parts.append(f"đêm {entry['night']}: {entry['known_capacity']}/{party} khách")
            else:
                night_parts.append(f"{entry['known_capacity']}/{party} khách")
        detail_str = f" ({', '.join(night_parts)})" if night_parts else ""
        _error(
            409,
            f"Sức chứa lưu trú theo đêm hiện tại không đủ cho {party} khách{detail_str}. "
            "Vui lòng bổ sung phòng trước khi áp dụng lịch trình.",
            code="INSUFFICIENT_ACCOMMODATION_CAPACITY",
            accommodation_capacity_status=accom_cap["status"],
            insufficient_nights=accom_cap["insufficient_nights"],
        )
    legs = await _compute_plan_legs(plan, place_snaps, route_cache=route_cache) if (payload is not None and place_ids) else None

    # Phase 3: short locked write transaction with strict snapshot verification (R02 & R04).
    try:
        trip = _get_trip(db, trip_id, uid, lock=True)
        _owner(trip, uid)
        _editable(trip)
        current_start, current_end = _trip_dates(trip)
        current_rows = q.list_itinerary_rows(db, trip.id)
        current_schedule = _trip_schedule(trip)
        current_schedule_fp = current_schedule.fingerprint() if current_schedule is not None else ""
        current_reserves_fp = budget_reserves_fingerprint(read_budget_reserves_meta(_meta(trip)))
        requested_party = payload.party_size if payload else 1
        if (
            trip.status != expected_status
            or _revision(trip) != expected_revision
            or _itinerary_fingerprint(current_rows) != expected_fp
            or current_schedule_fp != expected_schedule_fp
            or current_reserves_fp != expected_reserves_fp
            or _party_size(db, trip, requested_party) != party
            or (current_start, current_end) != (start_d, end_d)
            or float(trip.total_budget or 0) != expected_budget
        ):
            _error(409, "Lịch trình đã thay đổi trong lúc áp dụng. Vui lòng tải lại và thử lại.", code="CONCURRENT_MODIFICATION")
        verified_places = _get_verified_places(db, place_ids, destination_city) if place_ids else {}
        if place_ids - verified_places.keys():
            _error(422, "Địa điểm chưa được xác minh")
        if payload is not None:
            _write_plan_sync(db, trip, plan, verified_places, party, legs=legs or {})
        else:
            old_party = int(_meta(trip).get("_party_size", party))
            for row in current_rows:
                place = verified_places.get(row.place_id)
                if place is not None:
                    exact_dec, _ = estimate_itinerary_stop_cost(
                        place,
                        party_size=party,
                        stored_cost=row.estimated_cost,
                        previous_party_size=old_party,
                    )
                    row.estimated_cost = float(exact_dec) if exact_dec is not None else None
        trip.status = "ACTIVE"
        _store_meta(
            trip,
            _party_size=party,
            _applied_at=datetime.now(timezone.utc).isoformat(),
            _warnings=_warnings(report),
            _revision=expected_revision + 1,
        )
        _commit_or_rollback(db)
    except HTTPException:
        db.rollback()
        raise
    return {**_trip_detail(db, trip, report=report, forecasts=forecasts), "warnings": report.warnings}


@router.post("/{trip_id}/invite")
def invite_group(
    trip_id: str,
    payload: InviteRequest = Body(default_factory=InviteRequest),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    trip = _get_trip(db, trip_id, user, dates=False)
    _editable(trip)
    if payload.expires_in_hours is not None:
        _error(422, "Schema DB hiện chưa hỗ trợ hạn mã mời")
    links = build_invite_links(trip.invite_code)
    return {
        "trip_id": trip.id,
        "invite_code": trip.invite_code,
        **links,
        "qr_data_url": generate_invite_qr(links["invite_link"]),
        "expires_at": None,
        "members": q.list_trip_members(db, trip),
    }


@router.post("/{trip_id}/items/{item_id}/checkin")
async def check_in(
    trip_id: str,
    item_id: str,
    payload: CheckinRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Use server clock, catalog coordinates, exact 300m threshold and unique constraint."""
    uid = user.id
    actor_name = (user.full_name or user.email or "Một thành viên").strip()

    # Phase 1: short read & validation without holding row lock across external APIs.
    trip = _get_trip(db, trip_id, uid, lock=False)
    if trip.status != "ACTIVE":
        _error(409, "Chỉ check-in chuyến đi ACTIVE")
    start_d, _ = _trip_dates(trip)
    rows = q.list_itinerary_rows(db, trip.id)
    item = next((r for r in rows if r.id == item_id), None)
    if item is None:
        _error(404, "Không tìm thấy điểm trong chuyến đi")
    if item.status in ("COMPLETED", "SKIPPED"):
        _error(409, "Điểm đã kết thúc hoặc bị bỏ qua")
    if db.query(ActivityCheckin.id).filter(ActivityCheckin.itinerary_id == item_id, ActivityCheckin.user_id == uid).first():
        _error(409, "Bạn đã check-in tại điểm này", code="ALREADY_CHECKED_IN")
    now = datetime.now(LOCAL_TZ)
    day = start_d + timedelta(days=item.day_number - 1)
    if now.date() != day:
        _error(409, "Chỉ check-in vào đúng ngày tham quan")
    place = db.get(Place, item.place_id)
    place_coords = _coordinates(place) if place else None
    if not place or place.verification_status != "verified" or place_coords is None:
        _error(422, "Chưa có tọa độ địa điểm đã xác minh")
    place_name = place.name
    try:
        distance = calculate_haversine_meters(payload.latitude, payload.longitude, place_coords[0], place_coords[1])
    except (ValueError, TypeError):
        _error(422, "Tọa độ địa điểm không hợp lệ")
    if payload.accuracy_meters is not None and payload.accuracy_meters > 100:
        _error(422, "GPS chưa đủ chính xác; thử định vị lại", code="GPS_LOW_ACCURACY")
    if distance > CHECKIN_RADIUS_METERS:
        _error(
            400,
            f"Bạn cách {place.name} khoảng {round(distance)}m; yêu cầu trong 300m",
            code="CHECKIN_OUT_OF_RANGE",
            distance_meters=round(distance, 2),
            max_allowed=300,
        )
    members = _member_ids(db, trip)
    previous = q.count_item_checkins(db, item_id, members)
    try:
        actual = now.hour * 60 + now.minute
        start = _minutes(item.start_time)
        _minutes(item.end_time)
    except ValueError:
        _error(409, "Khung giờ của điểm chưa hợp lệ")

    late = actual > start
    updates: list[dict[str, Any]] = []
    warnings: list[str] = []
    schedule = _trip_schedule(trip)
    expected_schedule_fp = schedule.fingerprint() if schedule is not None else ""
    expected_revision = _revision(trip)
    expected_fp = _itinerary_fingerprint(rows)
    trip_budget = float(trip.total_budget or 0)
    party = _party_size(db, trip)
    trip_logistics = read_logistics_meta(_meta(trip)) if LOGISTICS_META_KEY in _meta(trip) else None
    places_snap: dict[str, _PlaceSnapshot] = {}
    stops_to_check: list[dict[str, Any]] = []
    item_day_number = item.day_number

    if late and previous == 0:
        places_snap = {pid: _PlaceSnapshot.from_orm(p) for pid, p in _all_places(db, {r.place_id for r in rows if r.place_id}).items()}
        protected = {r[0] for r in db.query(ActivityCheckin.itinerary_id).filter(ActivityCheckin.itinerary_id.in_([x.id for x in rows])).distinct().all()}
        protected |= {r[0] for r in db.query(Expense.itinerary_id).filter(Expense.trip_id == trip.id, Expense.itinerary_id.isnot(None)).all()}
        row_snaps = [_ItinerarySnapshot.from_orm(r) for r in rows]
        windows_by_day = schedule.windows_by_day if (schedule is not None and schedule.has_constraints) else None
        updates, warnings = propose_delayed_schedule(
            row_snaps,
            item_id,
            actual,
            places_snap,
            protected,
            windows_by_day=windows_by_day,
            start_date=start_d,
        )
        if updates:
            change = {u["item_id"]: u for u in updates}
            day_rows = [r for r in row_snaps if r.day_number == item_day_number]
            stops_to_check = [
                {
                    "place_id": r.place_id,
                    "start_time": change.get(r.id, {}).get("start_time", r.start_time),
                    "end_time": change.get(r.id, {}).get("end_time", r.end_time),
                }
                for r in day_rows
            ]
    db.rollback()

    # Phase 2: external feasibility check outside DB transaction when shifting schedule.
    if updates and stops_to_check:
        forecast_cache: dict[tuple[float, float, date, date], list[dict[str, Any]]] = {}
        route_cache: dict[tuple[tuple[float, float], tuple[float, float], str], dict[str, Any]] = {}
        forecasts = await _get_forecasts(day, day, list(places_snap.values()), forecast_cache=forecast_cache)
        single_day_constraints: dict[str, Any] | None = None
        if (schedule is not None and schedule.has_constraints) or trip_logistics is not None:
            single_day_constraints = {}
            if schedule is not None and schedule.has_constraints:
                single_day_constraints["activity_windows"] = schedule.single_day_activity_windows(item_day_number)
                single_day_constraints["fixed_events"] = schedule.serialized_fixed_events()
            if trip_logistics is not None:
                single_day_constraints["logistics"] = trip_logistics
        report = await check_plan_feasibility(
            [stops_to_check],
            places_snap,
            start_date=day,
            total_budget=trip_budget,
            party_size=party,
            forecasts=forecasts,
            route_provider=_make_route_provider(route_cache),
            hard_constraints=single_day_constraints,
        )
        if not report.feasible:
            warnings.extend(report.issues)
            updates = []
        else:
            warnings.extend(report.warnings)

    # Phase 3: short locked write transaction.
    try:
        trip = _get_trip(db, trip_id, uid, lock=True)
        if trip.status != "ACTIVE":
            _error(409, "Chỉ check-in chuyến đi ACTIVE")
        current_rows = q.list_itinerary_rows(db, trip.id)
        current_item = next((r for r in current_rows if r.id == item_id), None)
        if current_item is None:
            _error(404, "Không tìm thấy điểm trong chuyến đi")
        if current_item.status in ("COMPLETED", "SKIPPED"):
            _error(409, "Điểm đã kết thúc hoặc bị bỏ qua")
        if db.query(ActivityCheckin.id).filter(ActivityCheckin.itinerary_id == item_id, ActivityCheckin.user_id == uid).first():
            _error(409, "Bạn đã check-in tại điểm này", code="ALREADY_CHECKED_IN")

        current_members = _member_ids(db, trip)
        current_previous = q.count_item_checkins(db, item_id, current_members)
        current_schedule = _trip_schedule(trip)
        current_schedule_fp = current_schedule.fingerprint() if current_schedule is not None else ""
        applied_updates: list[dict[str, Any]] = []
        if updates:
            if (
                _revision(trip) == expected_revision
                and _itinerary_fingerprint(current_rows) == expected_fp
                and current_schedule_fp == expected_schedule_fp
                and current_previous == 0
            ):
                change = {u["item_id"]: u for u in updates}
                for row in current_rows:
                    if row.id in change:
                        row.start_time = change[row.id]["start_time"]
                        row.end_time = change[row.id]["end_time"]
                applied_updates = updates
            else:
                warnings.append("Lịch trình vừa thay đổi từ thao tác khác nên chưa tự dời giờ.")

        record = q.record_activity_checkin(
            db,
            current_item.id,
            uid,
            payload.latitude,
            payload.longitude,
            now.astimezone(timezone.utc).replace(tzinfo=None),
        )
        current_item.status = "IN_PROGRESS"
        count = q.count_item_checkins(db, item_id, current_members)

        # R05: notify all other group members of check-in progress (never include personal GPS coordinates).
        for member_uid in current_members:
            if member_uid == uid:
                continue
            db.add(
                Notification(
                    trip_id=trip.id,
                    user_id=member_uid,
                    type="GROUP",
                    title="Thành viên đã check-in",
                    message=f"{actor_name} đã check-in tại {place_name}. Đã có {count}/{len(current_members)} thành viên có mặt.",
                    action_payload={
                        "event": "member_checkin",
                        "item_id": current_item.id,
                        "actor_user_id": uid,
                        "checked_in_count": count,
                        "total_members": len(current_members),
                        "time_status": "DELAYED" if late else "ON_TIME",
                    },
                    is_read=False,
                )
            )

        # Separate schedule-delay / schedule-adjustment notification for the group.
        if late and current_previous == 0:
            for member_uid in current_members:
                db.add(
                    Notification(
                        trip_id=trip.id,
                        user_id=member_uid,
                        type="CHECKIN",
                        title="Check-in trễ",
                        message=(
                            f"Lịch trình đã dời {actual - start} phút."
                            if applied_updates
                            else "Đã check-in nhưng chưa thể tự dời lịch. Hãy kiểm tra lại quỹ thời gian."
                        ),
                        action_payload={
                            "event": "schedule_delay",
                            "item_id": current_item.id,
                            "schedule_adjusted": bool(applied_updates),
                        },
                        is_read=False,
                    )
                )
        if applied_updates:
            _store_meta(trip, _revision=_revision(trip) + 1)
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        db.rollback()
        _error(409, "Bạn đã check-in hoặc dữ liệu vừa thay đổi", code="ALREADY_CHECKED_IN")
    except SQLAlchemyError:
        db.rollback()
        _error(500, "Không thể ghi nhận check-in lúc này. Vui lòng thử lại.")

    return {
        "trip_id": trip.id,
        "item_id": current_item.id,
        "checked_in": True,
        "checked_in_at": _iso(record.checked_in_at),
        "distance_meters": round(distance, 2),
        "checked_in_count": count,
        "total_members": len(current_members),
        "progress_label": f"{count}/{len(current_members)} thành viên đã đến",
        "time_status": "DELAYED" if late else "ON_TIME",
        "schedule_adjusted": bool(applied_updates),
        "updated_items": applied_updates,
        "warnings": list(dict.fromkeys(warnings)),
    }


@router.get("/{trip_id}/items/{item_id}/checkin")
def checkin_progress(trip_id: str, item_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    trip = _get_trip(db, trip_id, user, dates=False)
    if not db.query(Itinerary.id).filter(Itinerary.id == item_id, Itinerary.trip_id == trip.id).first():
        _error(404, "Không tìm thấy điểm trong chuyến đi")
    ids = _member_ids(db, trip)
    count = q.count_item_checkins(db, item_id, ids)
    record = db.query(ActivityCheckin).filter(ActivityCheckin.itinerary_id == item_id, ActivityCheckin.user_id == user.id).first()
    return {
        "trip_id": trip.id,
        "item_id": item_id,
        "user_checked_in": record is not None,
        "checked_in_at": _iso(record.checked_in_at) if record else None,
        "checked_in_count": count,
        "total_members": len(ids),
        "progress_label": f"{count}/{len(ids)} thành viên đã đến",
    }


async def _suggest_incident_snapshot(
    *,
    plan: PlanDraft,
    row_snaps: list[_ItinerarySnapshot],
    item: _ItinerarySnapshot,
    place: _PlaceSnapshot,
    candidates: list[_PlaceSnapshot],
    catalog: dict[str, _PlaceSnapshot],
    start_date: date,
    end_date: date,
    total_budget: float,
    party_size: int,
    trigger: str,
    forecasts: list[dict[str, Any]],
    forecast_cache: dict[tuple[float, float, date, date], list[dict[str, Any]]],
    route_cache: dict[tuple[tuple[float, float], tuple[float, float], str], dict[str, Any]],
    schedule: ResolvedSchedule | None = None,
    logistics: dict[str, Any] | None = None,
    budget_reserves: dict[str, Any] | None = None,
    profile: dict[str, Any] | None = None,
):
    same_day = [r for r in row_snaps if r.day_number == item.day_number]
    index = next(i for i, r in enumerate(same_day) if r.id == item.id)

    async def check(candidate: PlanDraft):
        cand_ids = {s.place_id for d in candidate.days for s in d.stops}
        cand_places = {pid: catalog[pid] for pid in cand_ids if pid in catalog and catalog[pid].verification_status == "verified"}
        report, _ = await _check_plan_snapshot(
            candidate,
            cand_places,
            start_date=start_date,
            end_date=end_date,
            total_budget=total_budget,
            party_size=party_size,
            forecasts=forecasts,
            incident=True,
            schedule=schedule,
            logistics=logistics,
            budget_reserves=budget_reserves,
            forecast_cache=forecast_cache,
            route_cache=route_cache,
        )
        if trigger == "traffic" and index > 0:
            stops = candidate.days[item.day_number - 1].stops
            leg = await _route_between(cand_places.get(stops[index - 1].place_id), cand_places.get(stops[index].place_id), route_cache=route_cache)
            if not leg.get("verified") or leg.get("traffic_status") != "NORMAL":
                report.feasible = False
                report.issues.append("Chưa xác minh được tuyến thay thế không ùn tắc")
        return report

    return await propose_replacement(
        plan,
        day_number=item.day_number,
        stop_index=index,
        affected_place=place,
        candidates=candidates,
        check_feasible=check,
        trigger=trigger,
        radius_km=5,
        max_attempts=5,
        visit_date=trip_day_date(start_date, item.day_number),
        profile=profile,
    )


@router.post("/{trip_id}/notices/refresh")
async def refresh_smart_notices(trip_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Explicit refresh; only real provider evidence creates or upgrades weather/traffic warnings."""
    uid = user.id

    # Phase 1: short read & snapshot (no row lock held across Weather/Maps calls).
    trip = _get_trip(db, trip_id, uid, lock=False)
    if trip.status != "ACTIVE":
        _error(409, "Chỉ cập nhật cảnh báo cho lịch ACTIVE")
    start_d, end_d = _trip_dates(trip)
    days_count = _days_count_from_dates(start_d, end_d)
    schedule = _trip_schedule(trip)
    expected_schedule_fp = schedule.fingerprint() if schedule is not None else ""
    rows = q.list_itinerary_rows(db, trip.id)
    row_snaps = [_ItinerarySnapshot.from_orm(r) for r in rows]
    expected_revision = _revision(trip)
    expected_fp = _itinerary_fingerprint(rows)
    places = {pid: _PlaceSnapshot.from_orm(p) for pid, p in _all_places(db, {r.place_id for r in rows if r.place_id}).items()}
    candidates = [
        _PlaceSnapshot.from_orm(p)
        for p in db.query(Place)
        .filter(Place.verification_status == "verified", Place.city.ilike(f"%{_city(trip.destination_city or '')}%"))
        .all()
    ]
    catalog = {**places, **{c.id: c for c in candidates}}
    members = _member_ids(db, trip)
    party = _party_size(db, trip)
    total_budget = float(trip.total_budget or 0)
    notice_meta = _meta(trip)
    trip_logistics = read_logistics_meta(notice_meta) if LOGISTICS_META_KEY in notice_meta else None
    trip_reserves = read_budget_reserves_meta(notice_meta)
    expected_reserves_fp = budget_reserves_fingerprint(trip_reserves)
    notice_styles = list(notice_meta.get("_travel_style") or ())
    notice_prefs = list(notice_meta.get("_preferences") or ())
    notice_profile = (
        {"travel_styles": notice_styles, "food_preferences": notice_prefs}
        if (notice_styles or notice_prefs)
        else None
    )
    protected = {r[0] for r in db.query(ActivityCheckin.itinerary_id).filter(ActivityCheckin.itinerary_id.in_([r.id for r in rows])).distinct().all()} if rows else set()
    existing = db.query(Notification).filter(Notification.trip_id == trip.id, Notification.type.in_(["WEATHER", "TRAFFIC", "CLOSED"])).all()
    existing_snaps = [_NoticeSnapshot.from_orm(n) for n in existing]
    existing_by_trigger: dict[tuple[str | None, str | None, str | None], list[_NoticeSnapshot]] = {}
    for snap in existing_snaps:
        tkey = (
            snap.action_payload.get("item_id"),
            snap.action_payload.get("affected_place_id"),
            snap.action_payload.get("trigger"),
        )
        existing_by_trigger.setdefault(tkey, []).append(snap)
    stored_plan = (
        _stored_plan(
            row_snaps,
            days_count=days_count,
            transport_only_days=schedule.transport_only_days if (schedule is not None and schedule.has_constraints) else None,
            allow_all_transport=bool(schedule is not None and schedule.is_all_transport_only),
        )
        if row_snaps
        else None
    )
    db.rollback()

    # Phase 2: external Weather & Maps checks outside DB transaction.
    now = datetime.now(LOCAL_TZ)
    today = now.date()
    now_mins = now.hour * 60 + now.minute
    forecast_cache: dict[tuple[float, float, date, date], list[dict[str, Any]]] = {}
    route_cache: dict[tuple[tuple[float, float], tuple[float, float], str], dict[str, Any]] = {}
    forecasts = await _get_forecasts(start_d, end_d, list(places.values()), forecast_cache=forecast_cache)
    byday = {x.get("date"): x for x in forecasts}

    previous_by_day: dict[int, _ItinerarySnapshot] = {}
    checked = 0
    available_weather = sum(bool(x.get("available")) for x in forecasts)
    traffic_checked = 0
    pending_creates: list[dict[str, Any]] = []
    pending_updates: list[dict[str, Any]] = []

    for item in row_snaps:
        previous = previous_by_day.get(item.day_number)
        previous_by_day[item.day_number] = item
        place = places.get(item.place_id or "")
        day = start_d + timedelta(days=item.day_number - 1)
        if not place or item.id in protected or item.status not in ("PENDING", None) or day < today:
            continue
        try:
            if day == today and _minutes(item.end_time) <= now_mins:
                continue
        except ValueError:
            continue
        checked += 1
        triggers: list[tuple[str, str, str | None]] = []
        forecast = byday.get(day.isoformat())
        if forecast and forecast.get("available") and forecast.get("rain_probability_percent") is not None and float(forecast["rain_probability_percent"]) >= 70:
            raw_samples = forecast.get("rain_samples") if isinstance(forecast.get("rain_samples"), list) else []
            item_start_m, item_end_m = _minutes(item.start_time), _minutes(item.end_time)
            near_samples = [
                s
                for s in raw_samples
                if isinstance(s, dict)
                and isinstance(s.get("percent"), (int, float))
                and s["percent"] >= 70
                and item_start_m - 90 <= _minutes(str(s.get("time") or "")) <= item_end_m + 90
            ]
            if raw_samples and not near_samples:
                rain_evidence = None
            elif near_samples:
                sample_desc = ", ".join(f"{s['time']} ({s['percent']}%)" for s in near_samples)
                rain_evidence = f"Dự báo ngày {day.isoformat()} có mốc mưa cao quanh khung tham quan: {sample_desc}."
            else:
                rain_evidence = f"Ngày {item.day_number} ({day.isoformat()}) có khả năng mưa tối đa {forecast['rain_probability_percent']}% (dự báo theo ngày, chưa có giờ cụ thể)."
            if rain_evidence is not None and _place_category(place) != "accommodation":
                if place.is_indoor is False:
                    triggers.append(("rain", rain_evidence, None))
                elif place.is_indoor is None:
                    triggers.append((
                        "rain",
                        f"{rain_evidence} Địa điểm chưa xác định không gian trong nhà/ngoài trời.",
                        None,
                    ))
        if day == today and previous and places.get(previous.place_id or ""):
            route = await _route_between(places[previous.place_id], place, route_cache=route_cache)
            if route.get("traffic_status") in ("HEAVY", "NORMAL"):
                traffic_checked += 1
            if route.get("traffic_status") == "HEAVY":
                provider_label = _routing_provider_label(route.get("source"))
                triggers.append((
                    "traffic",
                    f"{provider_label} hiện báo chậm khoảng {route['traffic_delay_mins']} phút trên chặng này.",
                    route.get("source"),
                ))
        if place.verification_status != "verified":
            triggers.append((
                "closure",
                "Địa điểm không còn trạng thái đã xác minh; cần kiểm tra lại, chưa khẳng định đã đóng cửa.",
                None,
            ))
        else:
            hours_eval = evaluate_opening_hours(place, _minutes(item.start_time), _minutes(item.end_time), visit_date=day)
            if hours_eval.fits is False:
                triggers.append((
                    "closure",
                    hours_eval.reason or f"{place.name} không mở cửa vào khung giờ đã xếp.",
                    None,
                ))

        for trigger, evidence, traffic_source in triggers:
            if stored_plan is None:
                continue
            tkey = (item.id, item.place_id, trigger)
            prior_for_trigger = existing_by_trigger.get(tkey, [])
            prior_users = {n.user_id for n in prior_for_trigger}
            missing_members = [member_uid for member_uid in members if member_uid not in prior_users]
            # R01: allow re-evaluating unresolved/undismissed notices that still lack a verified replacement.
            upgradeable = [
                n
                for n in prior_for_trigger
                if not (n.action_payload.get("resolved") or n.action_payload.get("dismissed"))
                and not (n.action_payload.get("suggested_place_id") and n.action_payload.get("verified"))
            ]
            if not missing_members and not upgradeable:
                continue

            suggestion = await _suggest_incident_snapshot(
                plan=stored_plan,
                row_snaps=row_snaps,
                item=item,
                place=place,
                candidates=candidates,
                catalog=catalog,
                start_date=start_d,
                end_date=end_d,
                total_budget=total_budget,
                party_size=party,
                trigger=trigger,
                forecasts=forecasts,
                forecast_cache=forecast_cache,
                route_cache=route_cache,
                schedule=schedule,
                logistics=trip_logistics,
                budget_reserves=trip_reserves,
                profile=notice_profile,
            )
            candidate = suggestion.candidate if suggestion else None
            is_verified = bool(candidate is not None and suggestion and suggestion.report and suggestion.report.verified)
            if trigger == "closure":
                if place.verification_status != "verified":
                    title = "Cần xác minh địa điểm"
                    message = f"Kiểm tra lại {place.name}."
                else:
                    title, message = format_replan_notice("closure", place.name, candidate.name if is_verified else None)
            else:
                title, message = format_replan_notice(trigger, place.name, candidate.name if is_verified else None)
            action: dict[str, Any] = {
                "item_id": item.id,
                "affected_place_id": item.place_id,
                "trigger": trigger,
                "suggested_place_id": candidate.id if is_verified else None,
                "verified": is_verified,
                "resolved": False,
                "start_time": item.start_time,
                "end_time": item.end_time,
            }
            if traffic_source:
                action["traffic_provider"] = traffic_source
            notice_spec = {
                "item_id": item.id,
                "place_id": item.place_id,
                "start_time": item.start_time,
                "end_time": item.end_time,
                "trigger": trigger,
                "notice_type": {"rain": "WEATHER", "traffic": "TRAFFIC", "closure": "CLOSED"}[trigger],
                "title": title,
                "message": message + " " + evidence,
                "action": action,
            }
            if missing_members:
                pending_creates.append(notice_spec)
            if upgradeable and is_verified:
                pending_updates.append(notice_spec)

    # Phase 3: short locked write transaction to persist non-stale, deduplicated notices and upgrades.
    created = 0
    updated = 0
    try:
        trip = _get_trip(db, trip_id, uid, lock=True)
        if trip.status != "ACTIVE":
            _error(409, "Chỉ cập nhật cảnh báo cho lịch ACTIVE")
        current_rows_list = q.list_itinerary_rows(db, trip.id)
        current_fp = _itinerary_fingerprint(current_rows_list)
        current_revision = _revision(trip)
        current_schedule = _trip_schedule(trip)
        current_schedule_fp = current_schedule.fingerprint() if current_schedule is not None else ""
        current_reserves_fp = budget_reserves_fingerprint(read_budget_reserves_meta(_meta(trip)))
        # R01: never persist suggestions calculated against an outdated itinerary/revision/schedule/reserves.
        if (
            current_revision == expected_revision
            and current_fp == expected_fp
            and current_schedule_fp == expected_schedule_fp
            and current_reserves_fp == expected_reserves_fp
        ):
            current_rows = {r.id: r for r in current_rows_list}
            current_members = _member_ids(db, trip)
            current_protected = (
                {r[0] for r in db.query(ActivityCheckin.itinerary_id).filter(ActivityCheckin.itinerary_id.in_(current_rows)).distinct().all()}
                if current_rows
                else set()
            )
            current_existing = db.query(Notification).filter(Notification.trip_id == trip.id, Notification.type.in_(["WEATHER", "TRAFFIC", "CLOSED"])).all()
            current_by_key: dict[tuple[str, str | None, str | None, str | None], Notification] = {}
            for existing_row in current_existing:
                ep = existing_row.action_payload or {}
                dkey = (existing_row.user_id, ep.get("item_id"), ep.get("affected_place_id"), ep.get("trigger"))
                current_by_key[dkey] = existing_row

            for upd in pending_updates:
                live_item = current_rows.get(upd["item_id"])
                if (
                    live_item is None
                    or live_item.id in current_protected
                    or live_item.status not in ("PENDING", None)
                    or live_item.place_id != upd["place_id"]
                    or live_item.start_time != upd["start_time"]
                    or live_item.end_time != upd["end_time"]
                ):
                    continue
                for member_uid in current_members:
                    dkey = (member_uid, upd["item_id"], upd["place_id"], upd["trigger"])
                    live_notice = current_by_key.get(dkey)
                    if live_notice is None:
                        continue
                    live_payload = dict(live_notice.action_payload or {})
                    if live_payload.get("resolved") or live_payload.get("dismissed"):
                        continue
                    if live_payload.get("suggested_place_id") and live_payload.get("verified"):
                        continue
                    # Preserve notification.id and each member's is_read flag.
                    live_notice.title = upd["title"]
                    live_notice.message = upd["message"]
                    live_notice.action_payload = {**live_payload, **upd["action"]}
                    updated += 1

            for notice in pending_creates:
                live_item = current_rows.get(notice["item_id"])
                if (
                    live_item is None
                    or live_item.id in current_protected
                    or live_item.status not in ("PENDING", None)
                    or live_item.place_id != notice["place_id"]
                    or live_item.start_time != notice["start_time"]
                    or live_item.end_time != notice["end_time"]
                ):
                    continue
                for member_uid in current_members:
                    dkey = (member_uid, notice["item_id"], notice["place_id"], notice["trigger"])
                    if dkey in current_by_key:
                        continue
                    new_row = Notification(
                        trip_id=trip.id,
                        user_id=member_uid,
                        type=notice["notice_type"],
                        title=notice["title"],
                        message=notice["message"],
                        action_payload=notice["action"].copy(),
                        is_read=False,
                    )
                    db.add(new_row)
                    created += 1
                    current_by_key[dkey] = new_row
        _commit_or_rollback(db)
    except HTTPException:
        db.rollback()
        raise

    return {
        "trip_id": trip.id,
        "created": created,
        "updated": updated,
        "items_checked": checked,
        "weather_days_available": available_weather,
        "traffic_legs_checked": traffic_checked,
        "unread_count": q.count_unread_notifications(db, uid, trip.id),
    }


@router.post("/{trip_id}/resolve-conflict", dependencies=[Depends(require_ai_rate_limit)])
async def resolve_conflict(
    trip_id: str,
    payload: ResolveConflictRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    uid = user.id

    if not payload.accept_alternative:
        # Dismiss path: pure short DB write (no external API calls).
        try:
            trip = _get_trip(db, trip_id, uid, lock=True)
            if trip.status != "ACTIVE":
                _error(409, "Chỉ xử lý lịch ACTIVE")
            if payload.expected_revision is not None and _revision(trip) != payload.expected_revision:
                _error(409, "Lịch trình đã thay đổi từ thao tác khác. Vui lòng tải lại trước khi xử lý.", code="CONCURRENT_MODIFICATION")
            notice = db.query(Notification).filter(
                Notification.id == payload.notification_id,
                Notification.user_id == uid,
                Notification.trip_id == trip.id,
            ).first()
            if not notice:
                _error(404, "Không tìm thấy thông báo")
            action = dict(notice.action_payload or {})
            item_id = action.get("item_id")
            if action.get("resolved") or action.get("dismissed"):
                _error(409, "Thông báo đã xử lý")
            if not item_id or notice.type not in {"WEATHER", "TRAFFIC", "CLOSED"}:
                _error(422, "Thông báo không phải đề xuất đổi điểm")
            if payload.item_id and payload.item_id != item_id:
                _error(409, "item_id không khớp thông báo")
            notice.action_payload = {**action, "dismissed": True}
            notice.is_read = True
            _commit_or_rollback(db)
        except HTTPException:
            db.rollback()
            raise
        return {
            "resolved": False,
            "dismissed": True,
            "notification_id": str(notice.id),
            "updated_trip": _trip_detail(db, trip),
            "unread_count": q.count_unread_notifications(db, uid, trip.id),
        }

    # Accept path: Phase 1 short read & snapshot.
    trip = _get_trip(db, trip_id, uid, lock=False)
    if trip.status != "ACTIVE":
        _error(409, "Chỉ xử lý lịch ACTIVE")
    if payload.expected_revision is not None and _revision(trip) != payload.expected_revision:
        _error(409, "Lịch trình đã thay đổi từ thao tác khác. Vui lòng tải lại trước khi áp dụng.", code="CONCURRENT_MODIFICATION")
    start_d, end_d = _trip_dates(trip)
    notice = db.query(Notification).filter(
        Notification.id == payload.notification_id,
        Notification.user_id == uid,
        Notification.trip_id == trip.id,
    ).first()
    if not notice:
        _error(404, "Không tìm thấy thông báo")
    action = dict(notice.action_payload or {})
    item_id = action.get("item_id")
    if action.get("resolved") or action.get("dismissed"):
        _error(409, "Thông báo đã xử lý")
    if not item_id or notice.type not in {"WEATHER", "TRAFFIC", "CLOSED"}:
        _error(422, "Thông báo không phải đề xuất đổi điểm")
    if payload.item_id and payload.item_id != item_id:
        _error(409, "item_id không khớp thông báo")

    rows = q.list_itinerary_rows(db, trip.id)
    item = next((r for r in rows if r.id == item_id), None)
    if not item or item.place_id != action.get("affected_place_id") or item.start_time != action.get("start_time") or item.end_time != action.get("end_time"):
        _error(409, "Lịch trình đã thay đổi; làm mới thông báo")
    if item.status not in (None, "PENDING") or db.query(ActivityCheckin.id).filter(ActivityCheckin.itinerary_id == item.id).first():
        _error(409, "Điểm đã check-in hoặc kết thúc")

    now = datetime.now(LOCAL_TZ)
    visit_day = start_d + timedelta(days=item.day_number - 1)
    try:
        item_end_mins = _minutes(item.end_time)
    except ValueError:
        _error(409, "Khung giờ của điểm chưa hợp lệ")
    if visit_day < now.date() or (visit_day == now.date() and item_end_mins <= now.hour * 60 + now.minute):
        _error(409, "Điểm đã qua thời gian tham quan")

    candidate_orm = db.get(Place, action.get("suggested_place_id")) if action.get("suggested_place_id") else None
    if not candidate_orm or candidate_orm.verification_status != "verified" or _coordinates(candidate_orm) is None:
        _error(409, "Chưa có phương án thay thế hợp lệ")
    if action.get("trigger") == "rain" and candidate_orm.is_indoor is not True:
        _error(409, "Phương án không còn phù hợp thời tiết")
    if evaluate_opening_hours(candidate_orm, _minutes(item.start_time), item_end_mins, visit_date=visit_day).fits is False:
        _error(409, "Địa điểm thay thế đóng cửa trong khung giờ này")
    if any(r.place_id == candidate_orm.id for r in rows):
        _error(409, "Địa điểm thay thế đã có trong lịch trình")

    days_count = _days_count_from_dates(start_d, end_d)
    schedule = _trip_schedule(trip)
    expected_schedule_fp = schedule.fingerprint() if schedule is not None else ""
    plan = _stored_plan(
        rows,
        days_count=days_count,
        transport_only_days=schedule.transport_only_days if (schedule is not None and schedule.has_constraints) else None,
        allow_all_transport=bool(schedule is not None and schedule.is_all_transport_only),
    )
    same_day = [r for r in rows if r.day_number == item.day_number]
    index = next(i for i, r in enumerate(same_day) if r.id == item.id)
    data = plan.model_dump()
    data["days"][item.day_number - 1]["stops"][index].update(
        place_id=candidate_orm.id,
        ai_reason="Đổi điểm theo Smart Notice đã được xác nhận.",
    )
    new_plan = PlanDraft.model_validate(
        data,
        context={"transport_only_days": set(schedule.transport_only_days)} if (schedule is not None and schedule.has_constraints) else None,
    )
    party = _party_size(db, trip)
    expected_revision = _revision(trip)
    expected_fp = _itinerary_fingerprint(rows)
    expected_budget = float(trip.total_budget or 0)
    resolve_meta = _meta(trip)
    trip_logistics = read_logistics_meta(resolve_meta) if LOGISTICS_META_KEY in resolve_meta else None
    trip_reserves = read_budget_reserves_meta(resolve_meta)
    expected_reserves_fp = budget_reserves_fingerprint(trip_reserves)
    destination_city = trip.destination_city or ""
    ids_map = {(r.day_number, r.order_index): r.id for r in rows}
    prev_place_id = same_day[index - 1].place_id if index > 0 else None
    candidate_id = candidate_orm.id
    candidate_name = candidate_orm.name
    candidate_snap = _PlaceSnapshot.from_orm(candidate_orm)
    new_place_ids = {s.place_id for d in new_plan.days for s in d.stops}
    place_snaps = {pid: _PlaceSnapshot.from_orm(p) for pid, p in _get_verified_places(db, new_place_ids, destination_city).items()}
    db.rollback()

    # Phase 2: external Weather & Maps verification outside DB transaction.
    forecast_cache: dict[tuple[float, float, date, date], list[dict[str, Any]]] = {}
    route_cache: dict[tuple[tuple[float, float], tuple[float, float], str], dict[str, Any]] = {}
    report, forecasts = await _check_plan_snapshot(
        new_plan,
        place_snaps,
        start_date=start_d,
        end_date=end_d,
        total_budget=expected_budget,
        party_size=party,
        incident=True,
        schedule=schedule,
        logistics=trip_logistics,
        budget_reserves=trip_reserves,
        user_notes=str(resolve_meta.get("_notes") or ""),
        forecast_cache=forecast_cache,
        route_cache=route_cache,
    )
    if action.get("trigger") == "traffic" and index > 0:
        leg = await _route_between(place_snaps.get(prev_place_id or ""), candidate_snap, route_cache=route_cache)
        if not leg.get("verified") or leg.get("traffic_status") != "NORMAL":
            _error(409, "Chưa xác minh được tuyến thay thế không ùn tắc")
    _require_feasible(report)
    legs = await _compute_plan_legs(new_plan, place_snaps, route_cache=route_cache)

    # Phase 3: short locked write transaction with re-verification.
    try:
        trip = _get_trip(db, trip_id, uid, lock=True)
        if trip.status != "ACTIVE":
            _error(409, "Chỉ xử lý lịch ACTIVE")
        live_notice = db.query(Notification).filter(
            Notification.id == payload.notification_id,
            Notification.user_id == uid,
            Notification.trip_id == trip.id,
        ).first()
        if not live_notice:
            _error(404, "Không tìm thấy thông báo")
        live_action = dict(live_notice.action_payload or {})
        if live_action.get("resolved") or live_action.get("dismissed"):
            _error(409, "Thông báo đã xử lý")

        current_rows = q.list_itinerary_rows(db, trip.id)
        current_schedule = _trip_schedule(trip)
        current_schedule_fp = current_schedule.fingerprint() if current_schedule is not None else ""
        current_reserves_fp = budget_reserves_fingerprint(read_budget_reserves_meta(_meta(trip)))
        if (
            _revision(trip) != expected_revision
            or _itinerary_fingerprint(current_rows) != expected_fp
            or current_schedule_fp != expected_schedule_fp
            or current_reserves_fp != expected_reserves_fp
            or float(trip.total_budget or 0) != expected_budget
        ):
            _error(409, "Lịch trình đã thay đổi trong lúc xử lý; vui lòng làm mới thông báo.", code="CONCURRENT_MODIFICATION")
        if db.query(ActivityCheckin.id).filter(ActivityCheckin.itinerary_id == item_id).first():
            _error(409, "Điểm đã check-in hoặc kết thúc")

        verified_places = _get_verified_places(db, new_place_ids, destination_city)
        if new_place_ids - verified_places.keys():
            _error(409, "Chưa có phương án thay thế hợp lệ")
        _write_plan_sync(db, trip, new_plan, verified_places, party, legs=legs, existing_ids=ids_map)

        for other in db.query(Notification).filter(Notification.trip_id == trip.id).all():
            p = dict(other.action_payload or {})
            if p.get("item_id") == item_id and p.get("affected_place_id") == action.get("affected_place_id") and other.type in {"WEATHER", "TRAFFIC", "CLOSED"}:
                other.action_payload = {**p, "resolved": True, "resolved_place_id": candidate_id}
                if other.user_id == uid:
                    other.is_read = True
        _store_meta(trip, _revision=expected_revision + 1, _warnings=_warnings(report))
        _commit_or_rollback(db)
    except HTTPException:
        db.rollback()
        raise

    return {
        "resolved": True,
        "notification_id": str(payload.notification_id),
        "replaced_item_id": item_id,
        "summary": f"Đã thay bằng {candidate_name}",
        "updated_trip": _trip_detail(db, trip, report=report, forecasts=forecasts),
        "unread_count": q.count_unread_notifications(db, uid, trip.id),
    }


def _expense_public(exp: Expense) -> dict:
    return {
        "expense_id": exp.id,
        "trip_id": exp.trip_id,
        "payer_id": exp.payer_id,
        "title": exp.title,
        "amount": float(exp.amount),
        "category": exp.category,
        "itinerary_id": exp.itinerary_id,
        "split_type": exp.split_type,
        "created_at": _iso(exp.created_at),
        "splits": [{"user_id": s.user_id, "owed_amount": float(s.owed_amount), "is_settled": s.is_settled} for s in exp.splits],
    }


@router.patch("/{trip_id}/checklist")
def update_trip_checklist(
    trip_id: str,
    payload: ChecklistUpdateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """BE04.5-01: Update shared trip checklist (owner or active member) with OCC revision & system protection."""
    trip = _get_trip(db, trip_id, user, lock=True, dates=False)
    _editable(trip)
    current_rev = _revision(trip)
    incoming = [
        {**item.model_dump(exclude_unset=True), "checked": item.checked, "category": item.category}
        for item in payload.checklist
    ]
    try:
        next_items, changed = apply_checklist_update(
            trip.checklist_items,
            incoming,
            actor_user_id=user.id,
            current_revision=current_rev,
            expected_revision=payload.expected_revision,
        )
    except ChecklistError as exc:
        db.rollback()
        _error(exc.status_code, exc.message, code=exc.code)

    next_rev = current_rev
    if changed:
        next_rev = current_rev + 1
        trip.checklist_items = next_items
        _store_meta(trip, _revision=next_rev)
        _commit_or_rollback(db)
    else:
        db.rollback()

    return {
        "trip_id": trip.id,
        "revision": next_rev,
        "checklist": format_checklist_public(next_items),
    }


def _expenses_summary(db: Session, trip: Trip) -> dict:
    return compute_expenses_ledger(db, trip, expense_formatter=_expense_public)


@router.get("/{trip_id}/expenses")
def get_expenses(trip_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return _expenses_summary(db, _get_trip(db, trip_id, user, dates=False))


@router.post("/{trip_id}/expenses", status_code=201)
def add_expense(trip_id: str, payload: ExpenseRequest, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    trip = _get_trip(db, trip_id, user, lock=True, dates=False)
    _editable(trip)
    members = set(_member_ids(db, trip))
    payer = payload.payer_id or user.id
    if payer not in members:
        _error(422, "Người trả tiền không thuộc nhóm")
    if payer != user.id and trip.owner_id != user.id:
        _error(403, "Chỉ chủ nhóm được ghi khoản chi thay thành viên khác")
    if payload.itinerary_id and not db.query(Itinerary.id).filter(Itinerary.id == payload.itinerary_id, Itinerary.trip_id == trip.id).first():
        _error(422, "Điểm chi tiêu không thuộc chuyến đi")
    try:
        if payload.split_type == "EQUAL":
            ids = payload.participant_ids or sorted(members)
            if not set(ids) <= members:
                raise ValueError("Thành viên chia tiền không thuộc chuyến đi")
            shares = split_equal(payload.amount, ids)
        else:
            custom = {s.user_id: s.amount for s in payload.splits or []}
            if not set(custom) <= members:
                raise ValueError("Thành viên chia tiền không thuộc chuyến đi")
            shares = split_custom(payload.amount, custom)
    except ValueError as exc:
        expense_messages = {
            "Custom shares must equal total amount": "Tổng các phần chia phải bằng đúng tổng số tiền khoản chi.",
            "Custom shares cannot be empty": "Danh sách chia tiền tùy chỉnh không được để trống.",
            "Participants must be non-empty and unique": "Danh sách thành viên chia tiền không hợp lệ hoặc bị trùng.",
            "Invalid money amount": "Số tiền khoản chi không hợp lệ.",
            "Money supports at most two decimal places": "Số tiền chỉ hỗ trợ tối đa 2 chữ số thập phân.",
        }
        raw_msg = str(exc)
        _error(422, expense_messages.get(raw_msg, raw_msg))
    exp = q.create_expense_and_splits(
        db,
        trip_id=trip.id,
        payer_id=payer,
        title=payload.title,
        amount=payload.amount,
        category=payload.category,
        split_type=payload.split_type,
        shares=shares,
        itinerary_id=payload.itinerary_id,
    )
    bump_finance_revision(trip)
    _commit_or_rollback(db)
    return {"expense": _expense_public(exp), **_expenses_summary(db, trip)}


@router.delete("/{trip_id}/expenses/{expense_id}")
def delete_trip_expense(
    trip_id: str,
    expense_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """BE04.5-04: Delete an unsettled expense (owner or payer only) and return recalculated ledger."""
    trip = _get_trip(db, trip_id, user, lock=True, dates=False)
    _editable(trip)
    try:
        delete_trip_expense_impl(
            db,
            trip=trip,
            expense_id=expense_id,
            actor_user_id=user.id,
        )
    except FinanceError as exc:
        db.rollback()
        _error(exc.status_code, exc.message, code=exc.code)
    _commit_or_rollback(db)
    return {
        "deleted": True,
        "deleted_expense_id": expense_id,
        **_expenses_summary(db, trip),
    }


@router.patch("/{trip_id}/settlements/{settlement_id}")
def confirm_trip_settlement(
    trip_id: str,
    settlement_id: str,
    payload: SettlementConfirmRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """BE04.5-05: Confirm full debt settlement (creditor-only, idempotent, ledger-bound)."""
    trip = _get_trip(db, trip_id, user, lock=True, dates=False)
    _editable(trip)
    try:
        settlement_row, created_now = confirm_trip_settlement_impl(
            db,
            trip=trip,
            settlement_id=settlement_id,
            actor_user_id=user.id,
            requested_amount=payload.amount,
            requested_from_user_id=payload.from_user_id,
            requested_to_user_id=payload.to_user_id,
            expected_ledger_version=payload.expected_ledger_version,
        )
    except FinanceError as exc:
        db.rollback()
        _error(exc.status_code, exc.message, code=exc.code)
    if created_now:
        _commit_or_rollback(db, conflict_on_integrity="Giao dịch công nợ vừa được xác nhận đồng thời. Vui lòng tải lại.")
    else:
        db.rollback()
    return {
        "settlement": format_settlement_public(settlement_row),
        "already_settled": not created_now,
        **_expenses_summary(db, trip),
    }


@router.get("/{trip_id}/export/pdf")
@router.get("/{trip_id}/pdf", include_in_schema=False)
def download_pdf(trip_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    trip = _get_trip(db, trip_id, user, dates=False)
    detail = _trip_detail(db, trip)
    if not detail["days"]:
        _error(409, "Chưa có lịch trình để xuất")
    detail["expenses_summary"] = _expenses_summary(db, trip)
    try:
        content = export_trip_pdf(detail)
    except (ImportError, RuntimeError) as exc:
        logger.warning("PDF export unavailable (%s)", type(exc).__name__)
        _error(503, "Tính năng xuất PDF hiện chưa sẵn sàng trên máy chủ.")
    return Response(
        content=content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="TripWise-{trip.id}.pdf"', "Cache-Control": "private, no-store"},
    )
