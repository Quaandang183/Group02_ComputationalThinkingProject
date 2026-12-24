"""Deterministic local repair (Stage B), catalog-based planner (Stage C),
curated template fallback (Stage D), and hybrid orchestrator for reliable
TripWise itinerary generation.

All stages share the exact same production validation rules as Stage A (Gemini)
and NEVER invent place metadata, coordinates, opening hours, or prices.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from functools import lru_cache
import json
import logging
import math
from pathlib import Path
import re
import time as time_mod
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from app.core.config import settings
from app.modules.planning.feasibility_checker import (
    _SAME_LOCATION_KM,
    _coordinates,
    _minutes,
    _price,
    _required_transition_gap,
    _trip_fixed_event_nodes,
    activity_windows,
    estimate_route,
    opening_hours_fit,
)
from app.modules.planning.json_schemas import PlanningResponse
from app.modules.planning.logistics_service import is_food_place
from app.modules.planning.opening_hours_service import (
    available_intervals_for_day,
    coerce_visit_date,
    trip_day_date,
)
from app.modules.planning.place_cost_service import estimate_place_cost, to_decimal_money
from app.modules.planning.planning_service import (
    GeminiAttemptOutcome,
    _PlanValidationError,
    attempt_gemini_plan,
    validate_plan_draft_against_context,
)
from app.modules.planning.schedule_constraints import (
    DEFAULT_DAILY_ACTIVITY_END_MINS,
    apply_daily_scheduling_cutoff,
    format_clock,
    format_end_clock,
    resolve_daily_scheduling_cutoff,
)
from app.modules.recommendation.reranker import (
    can_repeat_across_days,
    normalized,
    rank_places,
    tags,
)
from app.modules.tool_usage.maps_service import haversine_km

logger = logging.getLogger(__name__)

GenerationSource = Literal[
    "GEMINI",
    "GEMINI_REPAIRED",
    "LOCAL_PLANNER",
    "CURATED_TEMPLATE",
    "NONE",
]

_LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
_TEMPLATES_PATH = Path(__file__).resolve().parent / "curated_templates.json"
_TRANSIT_LABELS = frozenset({
    "flight", "bus", "train", "intercity_transport", "chuyến bay", "xe khách", "tàu hỏa",
})
_FOOD_TOKENS = ("ẩm thực", "nhà hàng", "quán ăn", "quán nướng", "lẩu", "quán chay", "food", "restaurant", "dining")
_CAFE_TOKENS = ("cà phê", "cafe", "café", "coffee", "trà", "bakery")
_SUNRISE_TOKENS_RE = re.compile(r"\b(?:săn\s*mây|san\s*may|bình\s*minh|binh\s*minh|dậy\s*sớm|day\s*som|sunrise)\b", re.IGNORECASE)
_NO_EARLY_MORNING_RE = re.compile(
    r"(?:không|khong|tránh|tranh|đừng|dung|no|not|don['’]t)\s+(?:muốn\s+)?(?:dậy|day|đi|di|bắt\s*đầu)\s*(?:quá\s*|qua\s*)?(?:sớm|som)|"
    r"\b(?:dậy\s*muộn|day\s*muon|ngủ\s*nướng|ngu\s*nuong|late\s*start|no\s+early\s+morning)\b",
    re.IGNORECASE,
)
_NEGATION_RE = re.compile(r"\b(?:không|khong|tránh|tranh|đừng|dung|no|not|don['’]t|avoid)\b", re.IGNORECASE)
_CONJUNCTION_RE = re.compile(r"\b(?:và|va|nhưng|nhung|mà|ma|rồi|roi|and|but)\b", re.IGNORECASE)
_CLAUSE_SPLIT_RE = re.compile(r"[\n.;,!?]+")

_FALLBACK_NOTICES_VI: dict[str, str | None] = {
    "GEMINI": None,
    "GEMINI_REPAIRED": "TripWise đã tự động điều chỉnh một số điểm dừng để khớp khung giờ và danh mục xác minh.",
    "LOCAL_PLANNER": "TripWise đã tạo lịch trình đề xuất từ danh mục địa điểm phù hợp.",
    "CURATED_TEMPLATE": "TripWise đã tạo lịch trình đề xuất từ mẫu hành trình phù hợp và danh mục địa điểm xác minh.",
    "NONE": None,
}

_MAX_REPAIR_ATTEMPTS = 2
_DEFAULT_OFFSITE_BUFFER_MINS = 25
_MIN_SLOT_DURATION_MINS = 45
_DEFAULT_STOP_DURATION_MINS = 90


@dataclass(frozen=True)
class ReliablePlanResult:
    """Unified result of the 4-stage hybrid planning pipeline."""

    response: PlanningResponse
    generation_source: GenerationSource
    diagnostics: dict[str, Any]


@dataclass
class _PlacedStop:
    place_id: str
    start_m: int
    end_m: int
    ai_reason: str
    coords: tuple[float, float] | None
    cost_min: Decimal
    is_strict_lb: bool
    is_food: bool
    is_required: bool
    is_managed_accom: bool


@lru_cache(maxsize=1)
def _load_curated_templates() -> list[dict[str, Any]]:
    if not _TEMPLATES_PATH.is_file():
        return []
    try:
        raw = json.loads(_TEMPLATES_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    templates = raw.get("templates") if isinstance(raw, Mapping) else None
    return [t for t in templates if isinstance(t, dict)] if isinstance(templates, list) else []


def parse_morning_preferences(user_notes: str | None) -> tuple[int, bool]:
    """Return (morning_start_floor_mins, wants_sunrise) from user_notes deterministically.

    - "Không dậy quá sớm" / "dậy muộn" -> (08:30 = 510, False)
    - Non-negated "săn mây" / "dậy sớm" / "bình minh" -> (05:00 = 300, True)
    - Ordinary trip -> (08:00 = 480, False)
    """
    notes = str(user_notes or "").strip()
    if not notes:
        return 8 * 60, False
    no_early = bool(_NO_EARLY_MORNING_RE.search(notes))
    wants_sunrise = False
    if not no_early:
        for clause in _CLAUSE_SPLIT_RE.split(notes):
            low = clause.strip().lower()
            if not low:
                continue
            for m in _SUNRISE_TOKENS_RE.finditer(low):
                prefix = low[:m.start()]
                local_prefix = _CONJUNCTION_RE.split(prefix)[-1]
                if not _NEGATION_RE.search(local_prefix[-24:]):
                    wants_sunrise = True
                    break
    if no_early:
        return 8 * 60 + 30, False
    if wants_sunrise:
        return 5 * 60, True
    return 8 * 60, False


def _is_food(place: Mapping[str, Any]) -> bool:
    cat = normalized(place.get("category") or place.get("source_category") or "")
    return any(tok in cat for tok in _FOOD_TOKENS) or is_food_place(place)


def _is_cafe(place: Mapping[str, Any]) -> bool:
    cat = normalized(place.get("category") or place.get("source_category") or "")
    return any(tok in cat for tok in _CAFE_TOKENS)


def _is_lodging(place: Mapping[str, Any]) -> bool:
    return can_repeat_across_days(place)


def _place_duration_mins(place: Mapping[str, Any], *, default_mins: int = _DEFAULT_STOP_DURATION_MINS) -> int:
    raw = place.get("avg_duration_mins")
    if isinstance(raw, int) and not isinstance(raw, bool) and 30 <= raw <= 240:
        return raw
    if _is_food(place):
        return 60
    if _is_cafe(place):
        return 75
    return default_mins


def _estimate_travel_mins(
    a: tuple[float, float] | None,
    b: tuple[float, float] | None,
    *,
    route_lookup: Mapping[tuple[tuple[float, float], tuple[float, float]], int] | None = None,
    extra_buffer_mins: int = 10,
    snap_5: bool = True,
) -> int:
    if a is None or b is None:
        return 20 if extra_buffer_mins > 0 else 15
    if a == b:
        return 0 if not snap_5 else 5
    if route_lookup is not None and (a, b) in route_lookup:
        exact = max(0, int(route_lookup[(a, b)]))
        buffered = min(90, exact + max(0, extra_buffer_mins))
        return (((buffered + 4) // 5) * 5) if (snap_5 and extra_buffer_mins > 0) else buffered
    if haversine_km(a, b) <= _SAME_LOCATION_KM:
        return 0
    route = estimate_route(a, b)
    dur = max(1, math.ceil(float(route.get("duration_mins") or 15)))
    if extra_buffer_mins <= 0 and not snap_5:
        return dur
    buffered = min(65, max(dur, dur + max(0, extra_buffer_mins)))
    return (((buffered + 4) // 5) * 5) if snap_5 else buffered


def _fixed_transition_travel_mins(
    a: tuple[float, float] | None,
    b: tuple[float, float] | None,
    *,
    route_lookup: Mapping[tuple[tuple[float, float], tuple[float, float]], int] | None = None,
    extra_buffer_mins: int = 0,
) -> int:
    """Compute FIXED <-> STOP travel minutes matching feasibility_checker without double-counting."""
    if a is None or b is None:
        return 0
    if haversine_km(a, b) <= _SAME_LOCATION_KM:
        return 0
    if route_lookup is not None and (a, b) in route_lookup:
        return max(1, int(route_lookup[(a, b)])) + max(0, extra_buffer_mins)
    route = estimate_route(a, b)
    dur = max(1, math.ceil(float(route.get("duration_mins") or 10)))
    return min(90, dur + max(0, extra_buffer_mins))


def _build_trip_fixed_nodes_from_context(
    context: Mapping[str, Any],
    start_date: date | None,
    expected_days: int,
) -> list[dict[str, Any]]:
    if start_date is None:
        return []
    raw_fixed = context.get("fixed_events")
    raw_logi = context.get("logistics") or context.get("logistics_summary")
    return _trip_fixed_event_nodes(
        raw_fixed,
        raw_logi if isinstance(raw_logi, Mapping) else None,
        trip_start_date=start_date,
        days_count=expected_days,
    )


def _fixed_blocked_intervals_for_place_on_day(
    place_coords: tuple[float, float] | None,
    fixed_nodes: Sequence[Mapping[str, Any]],
    visit_date: date | None,
    *,
    route_lookup: Mapping[tuple[tuple[float, float], tuple[float, float]], int] | None = None,
    extra_buffer_mins: int = 0,
) -> list[tuple[int, int]]:
    """Project all FIXED<->STOP transition requirements onto visit_date [0, 1440) without double-counting buffers."""
    if not fixed_nodes or visit_date is None:
        return []
    day_origin = datetime.combine(visit_date, time.min, tzinfo=_LOCAL_TZ)
    day_end = day_origin + timedelta(days=1)
    stop_stub = {"event_type": "SIGHTSEEING_ACTIVITY", "buffer_before_mins": 0, "buffer_after_mins": 0}
    blocked: list[tuple[int, int]] = []

    for fn in fixed_nodes:
        f_start: datetime = fn["start_at"]
        f_end: datetime = fn["end_at"]
        # Mirror feasibility_checker overnight sleep skip (>= 180 mins across different dates)
        if f_end.date() != visit_date and f_end <= day_origin and (day_origin - f_end).total_seconds() >= 180 * 60:
            continue
        if f_start.date() != visit_date and f_start >= day_end and (f_start - day_end).total_seconds() >= 180 * 60:
            continue

        f_start_c = fn.get("start_coords")
        f_end_c = fn.get("end_coords")
        ev_type = str(fn.get("event_type") or "")
        if place_coords is not None and f_start_c is not None:
            t_before = _fixed_transition_travel_mins(
                place_coords, f_start_c, route_lookup=route_lookup, extra_buffer_mins=extra_buffer_mins
            )
            req_before = _required_transition_gap(stop_stub, dict(fn), t_before)
        elif ev_type in ("HOTEL_CHECKIN", "HOTEL_CHECKOUT", "LUGGAGE_DROP", "MEETING", "RETURN_TRANSPORT", "TRANSFER"):
            # Never assume 0m travel for a place lacking GPS coordinates adjacent to an off-site fixed event.
            req_before = _required_transition_gap(stop_stub, dict(fn), 15 + max(0, extra_buffer_mins))
        else:
            req_before = max(0, int(fn.get("buffer_before_mins") or 0))

        if f_end_c is not None and place_coords is not None:
            t_after = _fixed_transition_travel_mins(
                f_end_c, place_coords, route_lookup=route_lookup, extra_buffer_mins=extra_buffer_mins
            )
            req_after = _required_transition_gap(dict(fn), stop_stub, t_after)
        elif ev_type in ("HOTEL_CHECKIN", "HOTEL_CHECKOUT", "LUGGAGE_DROP", "OUTBOUND_TRANSPORT", "MEETING", "TRANSFER"):
            req_after = _required_transition_gap(dict(fn), stop_stub, 15 + max(0, extra_buffer_mins))
        else:
            req_after = max(0, int(fn.get("buffer_after_mins") or 0))

        blk_s_dt = f_start - timedelta(minutes=req_before)
        blk_e_dt = f_end + timedelta(minutes=req_after)
        seg_s = max(blk_s_dt, day_origin)
        seg_e = min(blk_e_dt, day_end)
        if seg_s < seg_e:
            b_s = int((seg_s - day_origin).total_seconds() // 60)
            b_e = min(1440, math.ceil((seg_e - day_origin).total_seconds() / 60))
            if b_s < b_e:
                blocked.append((b_s, b_e))
    return blocked


def classify_feasibility_issues(
    issues: Sequence[str],
    *,
    activity_budget: Mapping[str, Any] | None = None,
) -> tuple[str, str]:
    """Classify concrete feasibility rejection issues into structured reason_code + concise Vietnamese message.

    Only reports budget insufficiency when budget is the sole proven blocking family.
    Distinguishes accommodation capacity, time/routing/opening-hours, catalog, and multi-constraint rejections.
    """
    cleaned = [str(x).strip() for x in (issues or ()) if str(x or "").strip()]
    if not cleaned:
        if isinstance(activity_budget, Mapping) and activity_budget.get("logistics_exceeds_budget"):
            msg = str(activity_budget.get("budget_status_message") or "").strip() or (
                "Ngân sách chưa đủ cho chi phí phương tiện và lưu trú tối thiểu của chuyến đi."
            )
            return "BUDGET_EXCEEDED_LOGISTICS", msg
        return (
            "INFEASIBLE_MULTI_CONSTRAINT",
            "Chưa tìm được lịch trình thỏa mãn đồng thời các ràng buộc hiện tại của chuyến đi.",
        )

    sub_families: set[str] = set()
    top_groups: set[str] = set()
    first_by_family: dict[str, str] = {}

    def _record(top: str, sub: str, msg: str) -> None:
        top_groups.add(top)
        sub_families.add(sub)
        first_by_family.setdefault(sub, msg)
        first_by_family.setdefault(top, msg)

    for msg in cleaned:
        low = msg.casefold()
        matched = False
        if (
            "không đủ sức chứa" in low
            or "sức chứa lưu trú" in low
            or "phòng/căn ×" in low
            or "chưa đủ chỗ" in low
            or "không đủ chỗ" in low
        ):
            _record("CAPACITY", "CAPACITY", msg)
            matched = True
        if (
            "vượt ngân sách" in low
            or "vượt quá ngân sách" in low
            or "ngân sách chưa đủ" in low
            or "ngân sách hoạt động còn lại không đủ" in low
            or ("chi phí dự kiến" in low and "ngân sách" in low and "vượt" in low)
        ):
            _record("BUDGET", "BUDGET", msg)
            matched = True
        if "giờ kết thúc hoạt động trong ngày" in low or "giới hạn kết thúc ngày" in low:
            _record("TIME", "DAILY_CUTOFF", msg)
            matched = True
        elif "chặng trở về" in low or "chuyến về" in low or "tập trung xe về" in low or "tập trung khởi hành" in low:
            _record("TIME", "RETURN_TRANSPORT", msg)
            matched = True
        elif "nhận phòng" in low or "trả phòng" in low:
            _record("TIME", "CHECKIN_CHECKOUT", msg)
            matched = True
        elif "ngoài giờ mở cửa" in low or "đóng cửa" in low:
            _record("TIME", "OPENING_HOURS", msg)
            matched = True
        elif (
            "không đủ thời gian di chuyển" in low
            or "trùng giờ" in low
            or "ngoài khung giờ hoạt động" in low
            or "trùng với lịch cố định" in low
            or "ngày chỉ di chuyển" in low
            or "trước khi đến điểm du lịch" in low
            or "ngoài hoặc bắc qua" in low
        ):
            _record("TIME", "INSUFFICIENT_TIME", msg)
            matched = True
        if "thiếu địa điểm bắt buộc" in low or "địa điểm đã bị loại" in low:
            _record("CATALOG", "REQUIRED_PLACE", msg)
            matched = True
        elif "không tìm thấy điểm" in low or "chưa được xác minh" in low:
            _record("CATALOG", "CATALOG", msg)
            matched = True
        if not matched:
            _record("OTHER", "OTHER", msg)

    if len(top_groups) >= 2 or "OTHER" in top_groups:
        return "INFEASIBLE_MULTI_CONSTRAINT", cleaned[0]
    if top_groups == {"CAPACITY"}:
        return "ACCOMMODATION_CAPACITY_INSUFFICIENT", first_by_family["CAPACITY"]
    if top_groups == {"BUDGET"}:
        is_logi = isinstance(activity_budget, Mapping) and bool(activity_budget.get("logistics_exceeds_budget"))
        return ("BUDGET_EXCEEDED_LOGISTICS" if is_logi else "BUDGET_INSUFFICIENT"), first_by_family["BUDGET"]
    if top_groups == {"CATALOG"}:
        if "REQUIRED_PLACE" in sub_families:
            return "REQUIRED_PLACE_INVALID", first_by_family["REQUIRED_PLACE"]
        return "INSUFFICIENT_PLACES", first_by_family["CATALOG"]
    if top_groups == {"TIME"}:
        if sub_families == {"DAILY_CUTOFF"}:
            return "DAILY_CUTOFF_EXCEEDED", first_by_family["DAILY_CUTOFF"]
        if sub_families == {"RETURN_TRANSPORT"}:
            return "RETURN_TRANSPORT_CONFLICT", first_by_family["RETURN_TRANSPORT"]
        if sub_families == {"CHECKIN_CHECKOUT"}:
            return "CHECKIN_CHECKOUT_CONFLICT", first_by_family["CHECKIN_CHECKOUT"]
        if sub_families == {"OPENING_HOURS"}:
            return "OUTSIDE_OPENING_HOURS", first_by_family["OPENING_HOURS"]
        return "INSUFFICIENT_TIME", first_by_family["TIME"]
    return "INFEASIBLE_MULTI_CONSTRAINT", cleaned[0]


def _snap_up_5(minutes: int) -> int:
    return ((minutes + 4) // 5) * 5


def _place_cost_tuple(
    place: Mapping[str, Any],
    *,
    party_size: int,
    managed_accom_ids: set[str],
) -> tuple[Decimal, bool, bool]:
    pid = str(place.get("id") or "")
    if pid in managed_accom_ids:
        return Decimal("0.00"), False, False
    est = estimate_place_cost(place, party_size=party_size)
    food = is_food_place(place)
    if est.known_exact is not None:
        return est.known_exact, False, food
    if (est.is_range or est.is_lower_bound) and est.min_total is not None:
        return est.min_total, bool(est.is_lower_bound and est.operator == ">"), food
    return Decimal("0.00"), False, food


def _compute_budget_usage(
    stops: Sequence[_PlacedStop],
    *,
    meals_reserve_cap: Decimal,
    meals_inc_itinerary_food: bool,
) -> tuple[Decimal, bool]:
    non_food = Decimal("0.00")
    food = Decimal("0.00")
    non_food_slb = False
    food_slb = False
    for st in stops:
        if st.is_managed_accom:
            continue
        if st.is_food:
            food += st.cost_min
            if st.is_strict_lb:
                food_slb = True
        else:
            non_food += st.cost_min
            if st.is_strict_lb:
                non_food_slb = True
    if meals_inc_itinerary_food:
        overshoot = max(Decimal("0.00"), food - meals_reserve_cap)
        total = non_food + overshoot
        strict_lb = non_food_slb or (food_slb and food >= meals_reserve_cap)
    else:
        total = non_food + food
        strict_lb = non_food_slb or food_slb
    return total, strict_lb


def _within_activity_budget(
    stops: Sequence[_PlacedStop],
    *,
    activity_budget_cap: Decimal | None,
    meals_reserve_cap: Decimal,
    meals_inc_itinerary_food: bool,
) -> bool:
    if activity_budget_cap is None:
        return True
    total, strict_lb = _compute_budget_usage(
        stops,
        meals_reserve_cap=meals_reserve_cap,
        meals_inc_itinerary_food=meals_inc_itinerary_food,
    )
    if total > activity_budget_cap:
        return False
    if strict_lb and total >= activity_budget_cap:
        return False
    return True


def _grounded_reason_vi(place: Mapping[str, Any], role: str = "sightseeing") -> str:
    name = str(place.get("name") or "Địa điểm").strip()[:100]
    cat = str(place.get("category") or place.get("source_category") or "").strip()[:60]
    if role == "lunch":
        return f"Dùng bữa trưa và nghỉ ngơi tại {name} phù hợp lịch trình trong ngày."
    if role == "evening_dining":
        return f"Thưởng thức bữa tối tại {name} trong khung giờ buổi tối."
    if role in ("evening_cafe", "cafe"):
        return f"Thư giãn và thưởng thức đồ uống tại {name} sau khi tham quan."
    if role == "sunrise_optional":
        return f"Trải nghiệm không khí sáng sớm tại {name} trong khung giờ mở cửa."
    if cat:
        return f"Tham quan {name} ({cat}) phù hợp sở thích và khung giờ rảnh."
    return f"Ghé thăm {name} phù hợp lộ trình và thời gian rảnh trong ngày."


def _parse_fixed_event_boundaries_by_day(
    fixed_events: Sequence[Mapping[str, Any]] | None,
    start_date: date | None,
    expected_days: int,
) -> dict[int, list[tuple[int, int, str, tuple[float, float] | None]]]:
    """Map day_number -> list of (start_m, end_m, event_type, end_or_start_coords)."""
    by_day: dict[int, list[tuple[int, int, str, tuple[float, float] | None]]] = {
        d: [] for d in range(1, expected_days + 1)
    }
    if not fixed_events or start_date is None:
        return by_day
    for ev in fixed_events:
        if not isinstance(ev, Mapping):
            continue
        raw_s = ev.get("start_at")
        raw_e = ev.get("end_at")
        if not isinstance(raw_s, str) or not isinstance(raw_e, str):
            continue
        try:
            s_dt = datetime.fromisoformat(raw_s.replace("Z", "+00:00")).astimezone(_LOCAL_TZ)
            e_dt = datetime.fromisoformat(raw_e.replace("Z", "+00:00")).astimezone(_LOCAL_TZ)
        except ValueError:
            continue
        ev_type = str(ev.get("event_type") or "")
        end_coords = _coordinates({"latitude": ev.get("end_latitude") or ev.get("latitude"), "longitude": ev.get("end_longitude") or ev.get("longitude")})
        for d in range(1, expected_days + 1):
            day_d = start_date + timedelta(days=d - 1)
            day_start = datetime.combine(day_d, time.min, tzinfo=_LOCAL_TZ)
            day_end = day_start + timedelta(days=1)
            seg_s = max(s_dt, day_start)
            seg_e = min(e_dt, day_end)
            if seg_s >= seg_e:
                continue
            sm = int((seg_s - day_start).total_seconds() // 60)
            em = min(1440, math.ceil((seg_e - day_start).total_seconds() / 60))
            by_day[d].append((sm, em, ev_type, end_coords))
    return by_day


def _apply_fixed_event_margins(
    day_windows: Sequence[tuple[int, int]],
    day_fixed: Sequence[tuple[int, int, str, tuple[float, float] | None]],
    *,
    margin_mins: int = _DEFAULT_OFFSITE_BUFFER_MINS,
) -> list[tuple[int, int]]:
    """Shrink window edges adjacent to fixed logistics events to leave safe off-site travel buffers."""
    if not day_fixed:
        return [(a, b) for a, b in day_windows if a < b]
    fixed_ends = {em for _, em, et, _ in day_fixed if et in ("OUTBOUND_TRANSPORT", "HOTEL_CHECKIN", "HOTEL_CHECKOUT", "MEETING", "TRANSFER")}
    fixed_starts = {sm for sm, _, et, _ in day_fixed if et in ("RETURN_TRANSPORT", "HOTEL_CHECKIN", "HOTEL_CHECKOUT", "MEETING", "TRANSFER")}
    buffered: list[tuple[int, int]] = []
    for a, b in day_windows:
        if a >= b:
            continue
        new_a = a + margin_mins if a in fixed_ends else a
        new_b = b - margin_mins if b in fixed_starts else b
        if new_b - new_a >= _MIN_SLOT_DURATION_MINS:
            buffered.append((new_a, new_b))
        elif b - a >= _MIN_SLOT_DURATION_MINS:
            # Tight window: preserve exact window bounds rather than dropping a feasible short slot.
            buffered.append((a, b))
    return buffered


def _build_verified_candidate_pool(
    context: Mapping[str, Any],
    *,
    allowed_place_ids: set[str],
    excluded_place_ids: set[str],
    required_place_ids: set[str],
    expected_days: int,
    start_date: date | None,
    windows: Mapping[int, list[tuple[int, int]]] | None,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Build deterministic ranked pool from ALL verified, allowed, non-excluded places."""
    raw = context.get("places", ())
    if not isinstance(raw, (list, tuple)):
        return [], {}
    allowed_clean = set(allowed_place_ids) - set(excluded_place_ids)
    notes_lines = str(context.get("user_notes") or "").splitlines()
    styles = next((line.partition(":")[2].split(",") for line in reversed(notes_lines) if line.startswith("Phong cách:")), ())
    food_pref = next((line.partition(":")[2].split(",") for line in reversed(notes_lines) if line.startswith("Sở thích:")), ())
    profile = context.get("profile") or {
        "travel_styles": context.get("travel_styles") or styles,
        "food_preferences": context.get("preferences") or food_pref,
    }
    anchor = _coordinates(context.get("location_anchor"))

    filtered: list[dict[str, Any]] = []
    raw_by_id: dict[str, dict[str, Any]] = {}
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        pid = item.get("id")
        if not isinstance(pid, str) or pid not in allowed_clean:
            continue
        if item.get("verification_status", "verified") != "verified":
            continue
        cat = item.get("category") or item.get("source_category")
        labels = {normalized(lbl) for lbl in str(cat or "").split(",") if lbl.strip()}
        if labels & _TRANSIT_LABELS or item.get("kind") == "intercity_transport":
            continue
        place = dict(item)
        place["repeatable_across_days"] = can_repeat_across_days(place)
        if windows is not None:
            avail_days: list[int] = []
            for d, periods in windows.items():
                vd = trip_day_date(start_date, d)
                day_ivs = available_intervals_for_day(place, vd)
                if day_ivs is not None and len(day_ivs) == 0:
                    continue
                eff_ivs = day_ivs if day_ivs is not None else [(0, 1440)]
                if any(min(b, ends) - max(a, starts) >= 30 for a, b in periods for starts, ends in eff_ivs):
                    avail_days.append(d)
            if not avail_days and pid not in required_place_ids:
                continue
            place["available_days"] = sorted(avail_days)
        raw_by_id[pid] = place
        filtered.append(place)

    ranked = rank_places(filtered, profile)
    raw_party = context.get("party_size", 1)
    party_size = raw_party if (isinstance(raw_party, int) and not isinstance(raw_party, bool) and raw_party >= 1) else 1

    def sort_key(rp):
        p = rp.place
        pid = rp.place_id
        coords = _coordinates(p)
        dist = haversine_km(anchor, coords) if anchor and coords else 999.0
        est = estimate_place_cost(p, party_size=party_size)
        cost_val = float(est.known_exact) if est.known_exact is not None else (float(est.min_total) if est.min_total is not None else 0.0)
        is_non_req_lodging = bool(p.get("repeatable_across_days") and pid not in required_place_ids)
        rating = _price(p.get("rating_score")) or 0.0
        return (
            pid not in required_place_ids,
            is_non_req_lodging,
            rp.disliked_tag_matches,
            -rp.rank_score,
            round(dist, 2),
            cost_val,
            -rating,
            pid,
        )

    ordered = [rp.place for rp in sorted(ranked, key=sort_key)]
    return ordered, raw_by_id


def _find_slot_in_day(
    place: Mapping[str, Any],
    *,
    day_windows: Sequence[tuple[int, int]],
    existing_stops: Sequence[_PlacedStop],
    visit_date: date | None,
    desired_start: int | None,
    duration_mins: int,
    min_start: int = 0,
    max_end: int = DEFAULT_DAILY_ACTIVITY_END_MINS,
    fixed_nodes: Sequence[Mapping[str, Any]] = (),
    route_lookup: Mapping[tuple[tuple[float, float], tuple[float, float]], int] | None = None,
    extra_buffer_mins: int = 5,
) -> tuple[int, int] | None:
    """Find a deterministic, conflict-free [start_m, end_m) fitting window, opening hours, fixed-event transitions, and stop travel buffers."""
    dur = max(_MIN_SLOT_DURATION_MINS, min(180, duration_mins))
    day_open_ivs = available_intervals_for_day(place, visit_date)
    if day_open_ivs is not None and len(day_open_ivs) == 0:
        return None
    open_ivs = day_open_ivs if day_open_ivs is not None else [(0, 1440)]
    place_coords = _coordinates(place)

    # Intersect day_windows with [min_start, max_end] and opening intervals
    candidate_spans: list[tuple[int, int]] = []
    for wa, wb in day_windows:
        ca, cb = max(wa, min_start), min(wb, max_end)
        if ca >= cb:
            continue
        for oa, ob in open_ivs:
            ia, ib = max(ca, oa), min(cb, ob)
            if ib - ia >= _MIN_SLOT_DURATION_MINS:
                candidate_spans.append((ia, ib))
    if not candidate_spans:
        return None

    # Subtract FIXED<->STOP transition blocks (checkout, checkin, return meeting/transport, overnight buses) without double-counting buffers
    fixed_blocks = _fixed_blocked_intervals_for_place_on_day(
        place_coords,
        fixed_nodes,
        visit_date,
        route_lookup=route_lookup,
        extra_buffer_mins=extra_buffer_mins,
    )
    if fixed_blocks:
        trimmed_spans: list[tuple[int, int]] = []
        for sa, sb in candidate_spans:
            segs = [(sa, sb)]
            for blk_s, blk_e in fixed_blocks:
                nxt_segs: list[tuple[int, int]] = []
                for fa, fb in segs:
                    if blk_e <= fa or blk_s >= fb:
                        nxt_segs.append((fa, fb))
                    else:
                        if fa < blk_s:
                            nxt_segs.append((fa, blk_s))
                        if blk_e < fb:
                            nxt_segs.append((blk_e, fb))
                segs = nxt_segs
            for fa, fb in segs:
                if fb - fa >= _MIN_SLOT_DURATION_MINS:
                    trimmed_spans.append((fa, fb))
        candidate_spans = trimmed_spans
        if not candidate_spans:
            return None

    sorted_existing = sorted(existing_stops, key=lambda s: (s.start_m, s.end_m))
    snap_grid = extra_buffer_mins > 0
    # Build free sub-intervals around existing stops with geographic travel buffers
    free_slots: list[tuple[int, int]] = []
    for sa, sb in candidate_spans:
        segs = [(sa, sb)]
        for ex in sorted_existing:
            buf_before = _estimate_travel_mins(
                place_coords,
                ex.coords,
                route_lookup=route_lookup,
                extra_buffer_mins=extra_buffer_mins,
                snap_5=snap_grid,
            )
            buf_after = _estimate_travel_mins(
                ex.coords,
                place_coords,
                route_lookup=route_lookup,
                extra_buffer_mins=extra_buffer_mins,
                snap_5=snap_grid,
            )
            blk_s = ex.start_m - buf_before
            blk_e = ex.end_m + buf_after
            nxt: list[tuple[int, int]] = []
            for fa, fb in segs:
                if blk_e <= fa or blk_s >= fb:
                    nxt.append((fa, fb))
                else:
                    if fa < blk_s:
                        nxt.append((fa, blk_s))
                    if blk_e < fb:
                        nxt.append((blk_e, fb))
            segs = nxt
        for fa, fb in segs:
            if fb - fa >= _MIN_SLOT_DURATION_MINS:
                free_slots.append((fa, fb))

    if not free_slots:
        return None

    # Sort free slots by closeness to desired_start (or chronological if None)
    if desired_start is not None:
        free_slots.sort(key=lambda iv: (0 if iv[0] <= desired_start <= iv[1] - _MIN_SLOT_DURATION_MINS else 1, abs(iv[0] - desired_start), iv[0]))
    else:
        free_slots.sort(key=lambda iv: iv[0])

    for fa, fb in free_slots:
        avail_len = fb - fa
        use_dur = min(dur, avail_len)
        if use_dur < _MIN_SLOT_DURATION_MINS:
            continue
        if desired_start is not None and fa <= desired_start and desired_start + use_dur <= fb:
            start_m = _snap_up_5(desired_start)
            if start_m + use_dur > fb:
                start_m = fa
        else:
            start_m = _snap_up_5(fa)
            if start_m + use_dur > fb:
                start_m = fa
        end_m = start_m + use_dur
        if end_m > fb or end_m > max_end or start_m >= end_m or end_m >= 1440:
            continue
        if opening_hours_fit(place, start_m, end_m, visit_date=visit_date) is False:
            continue
        return start_m, end_m
    return None


def _placed_days_to_json(
    placed_by_day: Mapping[int, Sequence[_PlacedStop]],
    expected_days: int,
) -> str:
    days_out = []
    for d in range(1, expected_days + 1):
        day_stops = sorted(placed_by_day.get(d, ()), key=lambda s: (s.start_m, s.end_m))
        days_out.append({
            "day_number": d,
            "stops": [
                {
                    "place_id": st.place_id,
                    "start_time": format_clock(st.start_m),
                    "end_time": format_clock(st.end_m),
                    "ai_reason": st.ai_reason,
                }
                for st in day_stops
            ],
        })
    return json.dumps({"status": "draft", "plan": {"days": days_out}, "failure": None}, ensure_ascii=False)


def _select_best_candidate_for_slot(
    candidates: Sequence[dict[str, Any]],
    *,
    day_num: int,
    day_windows: Sequence[tuple[int, int]],
    existing_day_stops: Sequence[_PlacedStop],
    all_placed_stops: Sequence[_PlacedStop],
    used_global: set[str],
    used_today: set[str],
    visit_date: date | None,
    desired_start: int | None,
    duration_mins: int,
    min_start: int,
    max_end: int,
    party_size: int,
    managed_accom_ids: set[str],
    activity_budget_cap: Decimal | None,
    meals_reserve_cap: Decimal,
    meals_inc_itinerary_food: bool,
    preferred_tags: Sequence[str] = (),
    prefer_food: bool = False,
    prefer_cafe: bool = False,
    anchor_coords: tuple[float, float] | None = None,
    allow_lodging: bool = False,
    fixed_nodes: Sequence[Mapping[str, Any]] = (),
    route_lookup: Mapping[tuple[tuple[float, float], tuple[float, float]], int] | None = None,
    extra_buffer_mins: int = 5,
) -> tuple[dict[str, Any], int, int] | None:
    """Pick the best deterministic candidate fitting slot, opening hours, clustering, and budget."""
    tag_set = {normalized(t) for t in preferred_tags if t}
    scored: list[tuple[tuple, dict[str, Any], int, int]] = []

    for idx, place in enumerate(candidates):
        pid = place["id"]
        if pid in used_today:
            continue
        if pid in used_global and not place.get("repeatable_across_days"):
            continue
        if not allow_lodging and _is_lodging(place):
            continue
        avail_days = place.get("available_days")
        if avail_days is not None and day_num not in avail_days:
            continue

        cost_min, is_slb, is_food_flag = _place_cost_tuple(
            place, party_size=party_size, managed_accom_ids=managed_accom_ids
        )
        prospective = _PlacedStop(
            place_id=pid,
            start_m=0,
            end_m=60,
            ai_reason="",
            coords=_coordinates(place),
            cost_min=cost_min,
            is_strict_lb=is_slb,
            is_food=is_food_flag,
            is_required=False,
            is_managed_accom=pid in managed_accom_ids,
        )
        if not _within_activity_budget(
            [*all_placed_stops, prospective],
            activity_budget_cap=activity_budget_cap,
            meals_reserve_cap=meals_reserve_cap,
            meals_inc_itinerary_food=meals_inc_itinerary_food,
        ):
            continue

        dur = _place_duration_mins(place, default_mins=duration_mins)
        slot = _find_slot_in_day(
            place,
            day_windows=day_windows,
            existing_stops=existing_day_stops,
            visit_date=visit_date,
            desired_start=desired_start,
            duration_mins=dur,
            min_start=min_start,
            max_end=max_end,
            fixed_nodes=fixed_nodes,
            route_lookup=route_lookup,
            extra_buffer_mins=extra_buffer_mins,
        )
        if slot is None:
            continue

        cat_text = normalized(f"{place.get('category') or ''} {place.get('name') or ''} {' '.join(place.get('tags') or ())}")
        tag_hits = sum(1 for t in tag_set if t in cat_text) if tag_set else 0
        role_mismatch = 0
        if prefer_food and not _is_food(place):
            role_mismatch = 1
        elif prefer_cafe and not _is_cafe(place):
            role_mismatch = 1
        elif not prefer_food and not prefer_cafe and _is_food(place):
            role_mismatch = 1

        coords = _coordinates(place)
        dist_km = haversine_km(anchor_coords, coords) if (anchor_coords and coords) else 15.0
        dist_bucket = int(dist_km // 3.0)
        key = (
            role_mismatch,
            -tag_hits,
            dist_bucket,
            idx,
            pid,
        )
        scored.append((key, place, slot[0], slot[1]))
        # Bounded candidate evaluation for deterministic speed
        if len(scored) >= 24 and role_mismatch == 0 and tag_hits > 0:
            break

    if not scored:
        return None
    scored.sort(key=lambda x: x[0])
    _, best_place, s_m, e_m = scored[0]
    return best_place, s_m, e_m


# ---------------------------------------------------------------------------
# Stage B — Deterministic Local Repair
# ---------------------------------------------------------------------------
def repair_gemini_draft(
    raw_draft_dict: Mapping[str, Any] | None,
    *,
    context: Mapping[str, Any],
    allowed_place_ids: set[str],
    expected_days: int,
    required: set[str],
    excluded: set[str],
    windows: Mapping[int, list[tuple[int, int]]] | None,
    effective_no_activity_days: set[int],
    cutoff_empty_days: set[int],
    cutoff_mins: int,
    managed_accom_ids: set[str],
    activity_budget_cap: Decimal | None,
    meals_reserve_cap: Decimal,
    meals_inc_itinerary_food: bool,
    route_lookup: Mapping[tuple[tuple[float, float], tuple[float, float]], int] | None = None,
) -> tuple[PlanningResponse | None, int]:
    """Deterministically repair a structurally recoverable Gemini draft without calling Gemini.

    - Preserves already-valid stops and their AI reasons.
    - Replaces disallowed/excluded/duplicate/closed/out-of-window/over-budget stops with trusted
      candidates and replaces stale AI descriptions with grounded Vietnamese reasons.
    - Never fuzzy-matches unknown IDs or fabricates place attributes.
    - Revalidates strictly via ``validate_plan_draft_against_context``.
    """
    if not isinstance(raw_draft_dict, Mapping):
        return None, 0
    raw_plan = raw_draft_dict.get("plan")
    if not isinstance(raw_plan, Mapping):
        return None, 0
    raw_days = raw_plan.get("days")
    if not isinstance(raw_days, list):
        return None, 0

    start_date = coerce_visit_date(context.get("start_date"))
    raw_party = context.get("party_size", 1)
    party_size = raw_party if (isinstance(raw_party, int) and not isinstance(raw_party, bool) and raw_party >= 1) else 1
    candidates, raw_by_id = _build_verified_candidate_pool(
        context,
        allowed_place_ids=allowed_place_ids,
        excluded_place_ids=excluded,
        required_place_ids=required,
        expected_days=expected_days,
        start_date=start_date,
        windows=windows,
    )
    if not candidates or required - raw_by_id.keys():
        return None, 0

    fixed_nodes = _build_trip_fixed_nodes_from_context(context, start_date, expected_days)
    morning_floor, _ = parse_morning_preferences(context.get("user_notes"))
    active_days = [d for d in range(1, expected_days + 1) if d not in effective_no_activity_days]

    raw_stops_by_day: dict[int, list[Mapping[str, Any]]] = {d: [] for d in range(1, expected_days + 1)}
    for idx, day_obj in enumerate(raw_days, start=1):
        if not isinstance(day_obj, Mapping):
            continue
        dn = day_obj.get("day_number")
        day_num = dn if (type(dn) is int and 1 <= dn <= expected_days) else (idx if idx <= expected_days else None)
        if day_num is None or day_num in effective_no_activity_days:
            continue
        stops_list = day_obj.get("stops")
        if isinstance(stops_list, list):
            raw_stops_by_day[day_num].extend(st for st in stops_list if isinstance(st, Mapping))

    for attempt_idx in range(1, _MAX_REPAIR_ATTEMPTS + 1):
        extra_buf = 5 if attempt_idx == 1 else 0
        placed_by_day: dict[int, list[_PlacedStop]] = {d: [] for d in range(1, expected_days + 1)}
        all_placed: list[_PlacedStop] = []
        used_global: set[str] = set()
        needs_replacement: list[tuple[int, int | None, int, bool, bool]] = []

        # Pass 1: Keep all strictly valid stops from the Gemini draft; record slots needing repair.
        for d in active_days:
            vd = trip_day_date(start_date, d)
            day_win = [(a, b) for a, b in (list(windows.get(d, ())) if windows is not None else [(0, cutoff_mins)]) if a < b]
            used_today: set[str] = set()
            for raw_st in raw_stops_by_day.get(d, ()):
                pid = str(raw_st.get("place_id") or "").strip()
                raw_reason = str(raw_st.get("ai_reason") or "").strip()
                desired_s: int | None = None
                desired_dur = _DEFAULT_STOP_DURATION_MINS
                try:
                    s_m = _minutes(raw_st.get("start_time"))
                    e_m = _minutes(raw_st.get("end_time"))
                    if s_m < e_m:
                        desired_s = s_m
                        desired_dur = max(_MIN_SLOT_DURATION_MINS, min(180, e_m - s_m))
                except ValueError:
                    s_m, e_m = -1, -1

                place = raw_by_id.get(pid)
                if place is None or pid in excluded or pid in used_today or (pid in used_global and not place.get("repeatable_across_days")):
                    needs_replacement.append((d, desired_s, desired_dur, False, False))
                    continue

                cost_min, is_slb, is_food_flag = _place_cost_tuple(place, party_size=party_size, managed_accom_ids=managed_accom_ids)
                # Check if original slot is already valid & within budget + fixed-event & stop travel buffers
                slot_ok = False
                if s_m >= 0 and e_m > s_m and e_m <= cutoff_mins and any(a <= s_m < e_m <= b for a, b in day_win):
                    if opening_hours_fit(place, s_m, e_m, visit_date=vd) is not False:
                        coords = _coordinates(place)
                        fixed_blks = _fixed_blocked_intervals_for_place_on_day(
                            coords,
                            fixed_nodes,
                            vd,
                            route_lookup=route_lookup,
                            extra_buffer_mins=extra_buf,
                        )
                        conflicts_fixed = any(not (e_m <= bs or s_m >= be) for bs, be in fixed_blks)
                        conflicts_existing = any(
                            not (
                                e_m + _estimate_travel_mins(coords, ex.coords, route_lookup=route_lookup, extra_buffer_mins=extra_buf, snap_5=(extra_buf > 0)) <= ex.start_m
                                or ex.end_m + _estimate_travel_mins(ex.coords, coords, route_lookup=route_lookup, extra_buffer_mins=extra_buf, snap_5=(extra_buf > 0)) <= s_m
                            )
                            for ex in placed_by_day[d]
                        )
                        if not conflicts_fixed and not conflicts_existing:
                            cand_stop = _PlacedStop(
                                place_id=pid,
                                start_m=s_m,
                                end_m=e_m,
                                ai_reason=raw_reason[:500] if raw_reason else _grounded_reason_vi(place),
                                coords=coords,
                                cost_min=cost_min,
                                is_strict_lb=is_slb,
                                is_food=is_food_flag,
                                is_required=pid in required,
                                is_managed_accom=pid in managed_accom_ids,
                            )
                            if _within_activity_budget(
                                [*all_placed, cand_stop],
                                activity_budget_cap=activity_budget_cap,
                                meals_reserve_cap=meals_reserve_cap,
                                meals_inc_itinerary_food=meals_inc_itinerary_food,
                            ):
                                placed_by_day[d].append(cand_stop)
                                all_placed.append(cand_stop)
                                used_today.add(pid)
                                used_global.add(pid)
                                slot_ok = True

                if not slot_ok:
                    # Try rescheduling this SAME valid place into an open slot on day `d` first
                    resched = _find_slot_in_day(
                        place,
                        day_windows=day_win,
                        existing_stops=placed_by_day[d],
                        visit_date=vd,
                        desired_start=desired_s,
                        duration_mins=_place_duration_mins(place, default_mins=desired_dur),
                        min_start=max(morning_floor, day_win[0][0]) if (day_win and day_win[-1][1] - max(morning_floor, day_win[0][0]) >= _MIN_SLOT_DURATION_MINS) else (day_win[0][0] if day_win else morning_floor),
                        max_end=cutoff_mins,
                        fixed_nodes=fixed_nodes,
                        route_lookup=route_lookup,
                        extra_buffer_mins=extra_buf,
                    )
                    if resched is not None:
                        cand_stop = _PlacedStop(
                            place_id=pid,
                            start_m=resched[0],
                            end_m=resched[1],
                            ai_reason=raw_reason[:500] if raw_reason else _grounded_reason_vi(place),
                            coords=_coordinates(place),
                            cost_min=cost_min,
                            is_strict_lb=is_slb,
                            is_food=is_food_flag,
                            is_required=pid in required,
                            is_managed_accom=pid in managed_accom_ids,
                        )
                        if _within_activity_budget(
                            [*all_placed, cand_stop],
                            activity_budget_cap=activity_budget_cap,
                            meals_reserve_cap=meals_reserve_cap,
                            meals_inc_itinerary_food=meals_inc_itinerary_food,
                        ):
                            placed_by_day[d].append(cand_stop)
                            all_placed.append(cand_stop)
                            used_today.add(pid)
                            used_global.add(pid)
                            continue
                    needs_replacement.append((d, desired_s, desired_dur, _is_food(place), _is_cafe(place)))

        # Pass 2: Place any missing required places first.
        missing_req = [rpid for rpid in sorted(required) if rpid not in used_global]
        req_ok = True
        for rpid in missing_req:
            rplace = raw_by_id.get(rpid)
            if rplace is None:
                req_ok = False
                break
            placed_req = False
            for d in active_days:
                vd = trip_day_date(start_date, d)
                day_win = [(a, b) for a, b in (list(windows.get(d, ())) if windows is not None else [(0, cutoff_mins)]) if a < b]
                slot = _find_slot_in_day(
                    rplace,
                    day_windows=day_win,
                    existing_stops=placed_by_day[d],
                    visit_date=vd,
                    desired_start=None,
                    duration_mins=_place_duration_mins(rplace),
                    min_start=0,
                    max_end=cutoff_mins,
                    fixed_nodes=fixed_nodes,
                    route_lookup=route_lookup,
                    extra_buffer_mins=extra_buf,
                )
                if slot is None:
                    continue
                c_min, is_slb, is_food_flag = _place_cost_tuple(rplace, party_size=party_size, managed_accom_ids=managed_accom_ids)
                st = _PlacedStop(
                    place_id=rpid, start_m=slot[0], end_m=slot[1],
                    ai_reason=_grounded_reason_vi(rplace),
                    coords=_coordinates(rplace), cost_min=c_min, is_strict_lb=is_slb,
                    is_food=is_food_flag, is_required=True, is_managed_accom=rpid in managed_accom_ids,
                )
                if _within_activity_budget(
                    [*all_placed, st],
                    activity_budget_cap=activity_budget_cap,
                    meals_reserve_cap=meals_reserve_cap,
                    meals_inc_itinerary_food=meals_inc_itinerary_food,
                ):
                    placed_by_day[d].append(st)
                    all_placed.append(st)
                    used_global.add(rpid)
                    placed_req = True
                    break
            if not placed_req:
                req_ok = False
                break
        if not req_ok:
            continue

        # Pass 3: Replace invalid stops with trusted candidates + ensure every active day has >= 1 stop.
        for d, desired_s, desired_dur, pref_food, pref_cafe in needs_replacement:
            vd = trip_day_date(start_date, d)
            day_win = [(a, b) for a, b in (list(windows.get(d, ())) if windows is not None else [(0, cutoff_mins)]) if a < b]
            used_today = {s.place_id for s in placed_by_day[d]}
            anchor = placed_by_day[d][-1].coords if placed_by_day[d] else _coordinates(context.get("location_anchor"))
            pick = _select_best_candidate_for_slot(
                candidates,
                day_num=d,
                day_windows=day_win,
                existing_day_stops=placed_by_day[d],
                all_placed_stops=all_placed,
                used_global=used_global,
                used_today=used_today,
                visit_date=vd,
                desired_start=desired_s,
                duration_mins=desired_dur,
                min_start=morning_floor if (desired_s is None or desired_s >= morning_floor) else desired_s,
                max_end=cutoff_mins,
                party_size=party_size,
                managed_accom_ids=managed_accom_ids,
                activity_budget_cap=activity_budget_cap,
                meals_reserve_cap=meals_reserve_cap,
                meals_inc_itinerary_food=meals_inc_itinerary_food,
                prefer_food=pref_food,
                prefer_cafe=pref_cafe,
                anchor_coords=anchor,
                fixed_nodes=fixed_nodes,
                route_lookup=route_lookup,
                extra_buffer_mins=extra_buf,
            )
            if pick is not None:
                p, sm, em = pick
                c_min, is_slb, is_food_flag = _place_cost_tuple(p, party_size=party_size, managed_accom_ids=managed_accom_ids)
                role = "lunch" if (pref_food and sm < 14 * 60) else ("evening_dining" if pref_food else ("cafe" if pref_cafe else "sightseeing"))
                st = _PlacedStop(
                    place_id=p["id"], start_m=sm, end_m=em,
                    ai_reason=_grounded_reason_vi(p, role),
                    coords=_coordinates(p), cost_min=c_min, is_strict_lb=is_slb,
                    is_food=is_food_flag, is_required=p["id"] in required, is_managed_accom=p["id"] in managed_accom_ids,
                )
                placed_by_day[d].append(st)
                all_placed.append(st)
                used_global.add(p["id"])

        for d in active_days:
            if placed_by_day[d]:
                continue
            vd = trip_day_date(start_date, d)
            day_win = [(a, b) for a, b in (list(windows.get(d, ())) if windows is not None else [(0, cutoff_mins)]) if a < b]
            pick = _select_best_candidate_for_slot(
                candidates,
                day_num=d,
                day_windows=day_win,
                existing_day_stops=placed_by_day[d],
                all_placed_stops=all_placed,
                used_global=used_global,
                used_today=set(),
                visit_date=vd,
                desired_start=None,
                duration_mins=90,
                min_start=max(morning_floor, day_win[0][0]) if (day_win and day_win[-1][1] - max(morning_floor, day_win[0][0]) >= _MIN_SLOT_DURATION_MINS) else (day_win[0][0] if day_win else 0),
                max_end=cutoff_mins,
                party_size=party_size,
                managed_accom_ids=managed_accom_ids,
                activity_budget_cap=activity_budget_cap,
                meals_reserve_cap=meals_reserve_cap,
                meals_inc_itinerary_food=meals_inc_itinerary_food,
                anchor_coords=_coordinates(context.get("location_anchor")),
                allow_lodging=(attempt_idx == _MAX_REPAIR_ATTEMPTS),
                fixed_nodes=fixed_nodes,
                route_lookup=route_lookup,
                extra_buffer_mins=extra_buf,
            )
            if pick is not None:
                p, sm, em = pick
                c_min, is_slb, is_food_flag = _place_cost_tuple(p, party_size=party_size, managed_accom_ids=managed_accom_ids)
                st = _PlacedStop(
                    place_id=p["id"], start_m=sm, end_m=em,
                    ai_reason=_grounded_reason_vi(p),
                    coords=_coordinates(p), cost_min=c_min, is_strict_lb=is_slb,
                    is_food=is_food_flag, is_required=p["id"] in required, is_managed_accom=p["id"] in managed_accom_ids,
                )
                placed_by_day[d].append(st)
                all_placed.append(st)
                used_global.add(p["id"])

        repaired_json = _placed_days_to_json(placed_by_day, expected_days)
        try:
            validated = validate_plan_draft_against_context(
                repaired_json,
                catalog=raw_by_id,
                raw_places_by_id=raw_by_id,
                expected_days=expected_days,
                start_date=start_date,
                party_size=party_size,
                required=required,
                excluded=excluded,
                windows=windows,
                effective_no_activity_days=effective_no_activity_days,
                cutoff_empty_days=cutoff_empty_days,
                cutoff_mins=cutoff_mins,
                managed_accom_ids=managed_accom_ids,
                activity_budget_cap=activity_budget_cap,
                meals_reserve_cap=meals_reserve_cap,
                meals_inc_itinerary_food=meals_inc_itinerary_food,
            )
            return validated, attempt_idx
        except (_PlanValidationError, KeyError, IndexError, AttributeError, TypeError, ValueError):
            continue

    return None, _MAX_REPAIR_ATTEMPTS


# ---------------------------------------------------------------------------
# Stage C — Deterministic Catalog-Based Local Planner
# ---------------------------------------------------------------------------
def _build_session_plan_for_day(
    day_windows: Sequence[tuple[int, int]],
    *,
    morning_floor: int,
    wants_sunrise: bool,
    cutoff_mins: int,
) -> list[dict[str, Any]]:
    """Build natural chronological session targets for one active day based on its actual windows."""
    if not day_windows:
        return []
    sessions: list[dict[str, Any]] = []
    earliest_w = day_windows[0][0]
    latest_w = min(day_windows[-1][1], cutoff_mins)

    # Sunrise slot ONLY if requested AND window genuinely covers early morning (<= 06:00)
    if wants_sunrise and earliest_w <= 6 * 60:
        sessions.append({"role": "sunrise_optional", "desired_start": max(earliest_w, 5 * 60), "duration": 90, "min_start": earliest_w, "prefer_food": False, "prefer_cafe": False, "tags": ("săn mây", "đồi", "thiên nhiên", "cầu đất")})

    # Morning sightseeing (respecting "Không dậy quá sớm" floor)
    morning_start = max(earliest_w, morning_floor)
    if morning_start + 60 <= min(latest_w, 12 * 60):
        sessions.append({"role": "morning_attraction", "desired_start": morning_start, "duration": 105, "min_start": morning_start, "prefer_food": False, "prefer_cafe": False, "tags": ()})

    # Lunch if day spans midday
    if any(a <= 13 * 60 and b >= 11 * 60 + 30 for a, b in day_windows):
        sessions.append({"role": "lunch", "desired_start": 11 * 60 + 30, "duration": 60, "min_start": max(earliest_w, 11 * 60), "prefer_food": True, "prefer_cafe": False, "tags": ("ẩm thực", "quán ăn", "nhà hàng")})

    # Afternoon sightseeing (including post-check-in window after 14:45!)
    if any(b >= 15 * 60 + 30 and a <= 17 * 60 for a, b in day_windows):
        aft_start = 15 * 60 + 15 if any(a >= 14 * 60 + 30 and a <= 15 * 60 + 30 for a, _ in day_windows) else 14 * 60
        sessions.append({"role": "afternoon_attraction", "desired_start": aft_start, "duration": 90, "min_start": max(earliest_w, 13 * 60 + 30), "prefer_food": False, "prefer_cafe": False, "tags": ()})

    # Evening dinner if window reaches evening (post-check-in up to cutoff)
    if latest_w >= 19 * 60 and any(b >= 18 * 60 + 45 for _, b in day_windows):
        sessions.append({"role": "evening_dining", "desired_start": 18 * 60, "duration": 75, "min_start": 17 * 60 + 30, "prefer_food": True, "prefer_cafe": False, "tags": ("ẩm thực", "lẩu", "nướng", "nhà hàng")})

    # Evening cafe / stroll before cutoff (22:00 default)
    if latest_w >= 20 * 60 + 30:
        sessions.append({"role": "evening_cafe", "desired_start": 19 * 60 + 45, "duration": 75, "min_start": 19 * 60 + 15, "prefer_food": False, "prefer_cafe": True, "tags": ("cà phê", "cafe", "chợ", "ngắm cảnh")})

    if not sessions:
        fallback_min_start = (
            max(earliest_w, morning_floor)
            if latest_w - max(earliest_w, morning_floor) >= _MIN_SLOT_DURATION_MINS
            else earliest_w
        )
        sessions.append({"role": "sightseeing", "desired_start": fallback_min_start, "duration": 90, "min_start": fallback_min_start, "prefer_food": False, "prefer_cafe": False, "tags": ()})
    return sessions


def build_local_catalog_plan(
    *,
    context: Mapping[str, Any],
    allowed_place_ids: set[str],
    expected_days: int,
    required: set[str],
    excluded: set[str],
    windows: Mapping[int, list[tuple[int, int]]] | None,
    effective_no_activity_days: set[int],
    cutoff_empty_days: set[int],
    cutoff_mins: int,
    managed_accom_ids: set[str],
    activity_budget_cap: Decimal | None,
    meals_reserve_cap: Decimal,
    meals_inc_itinerary_food: bool,
    custom_day_skeletons: Sequence[Mapping[str, Any]] | None = None,
    route_lookup: Mapping[tuple[tuple[float, float], tuple[float, float]], int] | None = None,
    failure_meta_sink: dict[str, Any] | None = None,
) -> tuple[PlanningResponse | None, str | None]:
    """Independent deterministic catalog-based planner (also powers Stage D template realization).

    Returns (validated PlanningResponse, None) on success, or (None, specific_vietnamese_reason).
    """
    def _record_failure(code: str, msg: str) -> tuple[None, str]:
        if failure_meta_sink is not None:
            failure_meta_sink["reason_code"] = code
            failure_meta_sink["message"] = msg
        return None, msg

    start_date = coerce_visit_date(context.get("start_date"))
    raw_party = context.get("party_size", 1)
    party_size = raw_party if (isinstance(raw_party, int) and not isinstance(raw_party, bool) and raw_party >= 1) else 1
    candidates, raw_by_id = _build_verified_candidate_pool(
        context,
        allowed_place_ids=allowed_place_ids,
        excluded_place_ids=excluded,
        required_place_ids=required,
        expected_days=expected_days,
        start_date=start_date,
        windows=windows,
    )
    active_days = [d for d in range(1, expected_days + 1) if d not in effective_no_activity_days]
    if not active_days:
        return _record_failure(
            "DAILY_CUTOFF_EXCEEDED" if cutoff_empty_days else "INSUFFICIENT_TIME",
            f"Không còn khung giờ tham quan hợp lệ trước giờ kết thúc ngày ({format_end_clock(cutoff_mins)}).",
        )
    if not candidates:
        return _record_failure(
            "INSUFFICIENT_PLACES",
            "Chưa đủ địa điểm đã xác minh trong danh mục phù hợp với ngày và khung giờ của chuyến đi.",
        )
    missing_required_catalog = required - raw_by_id.keys()
    if missing_required_catalog:
        return _record_failure(
            "REQUIRED_PLACE_INVALID",
            "Một hoặc nhiều địa điểm bắt buộc không có sẵn hoặc bị loại trừ trong danh mục xác minh.",
        )

    fixed_nodes = _build_trip_fixed_nodes_from_context(context, start_date, expected_days)
    morning_floor, wants_sunrise = parse_morning_preferences(context.get("user_notes"))
    anchor_default = _coordinates(context.get("location_anchor"))

    # Two bounded passes: pass 1 with +5m route cushion; pass 2 with exact 0m extra cushion (still enforcing exact travel time!).
    last_failure_code = "INFEASIBLE_MULTI_CONSTRAINT"
    last_failure_reason = "Chưa tìm được lịch trình hợp lệ thỏa mãn đồng thời khung giờ di chuyển và giờ mở cửa."
    for extra_buf in (5, 0):
        placed_by_day: dict[int, list[_PlacedStop]] = {d: [] for d in range(1, expected_days + 1)}
        all_placed: list[_PlacedStop] = []
        used_global: set[str] = set()

        # Step 1: Place all mandatory required stops first (most constrained days first)
        req_failed = False
        for rpid in sorted(required):
            rplace = raw_by_id[rpid]
            c_min, is_slb, is_food_flag = _place_cost_tuple(rplace, party_size=party_size, managed_accom_ids=managed_accom_ids)
            placed_req = False
            any_slot_found = False
            for d in active_days:
                vd = trip_day_date(start_date, d)
                day_win = [(a, b) for a, b in (list(windows.get(d, ())) if windows is not None else [(0, cutoff_mins)]) if a < b]
                slot = _find_slot_in_day(
                    rplace,
                    day_windows=day_win,
                    existing_stops=placed_by_day[d],
                    visit_date=vd,
                    desired_start=None,
                    duration_mins=_place_duration_mins(rplace),
                    min_start=0,
                    max_end=cutoff_mins,
                    fixed_nodes=fixed_nodes,
                    route_lookup=route_lookup,
                    extra_buffer_mins=extra_buf,
                )
                if slot is None:
                    continue
                any_slot_found = True
                st = _PlacedStop(
                    place_id=rpid, start_m=slot[0], end_m=slot[1],
                    ai_reason=_grounded_reason_vi(rplace),
                    coords=_coordinates(rplace), cost_min=c_min, is_strict_lb=is_slb,
                    is_food=is_food_flag, is_required=True, is_managed_accom=rpid in managed_accom_ids,
                )
                if _within_activity_budget(
                    [*all_placed, st],
                    activity_budget_cap=activity_budget_cap,
                    meals_reserve_cap=meals_reserve_cap,
                    meals_inc_itinerary_food=meals_inc_itinerary_food,
                ):
                    placed_by_day[d].append(st)
                    all_placed.append(st)
                    used_global.add(rpid)
                    placed_req = True
                    break
            if not placed_req:
                req_failed = True
                if any_slot_found:
                    last_failure_code = "REQUIRED_PLACES_OVER_BUDGET"
                    last_failure_reason = "Ngân sách hoạt động còn lại không đủ cho các địa điểm bắt buộc đã chọn."
                else:
                    last_failure_code = "INSUFFICIENT_TIME"
                    last_failure_reason = (
                        "Không thể xếp địa điểm bắt buộc vào khung giờ mở cửa và khoảng thời gian di chuyển hiện tại."
                    )
                break
        if req_failed:
            continue

        # Step 2: Fill each active day's morning / lunch / afternoon (post-check-in) / evening sessions
        for active_idx, d in enumerate(active_days):
            vd = trip_day_date(start_date, d)
            day_win = [(a, b) for a, b in (list(windows.get(d, ())) if windows is not None else [(0, cutoff_mins)]) if a < b]
            if not day_win:
                continue

            if custom_day_skeletons:
                skel = custom_day_skeletons[active_idx % len(custom_day_skeletons)]
                sessions = []
                for slot_def in skel.get("slots", ()):
                    role = str(slot_def.get("role") or "sightseeing")
                    if role == "sunrise_optional" and not (wants_sunrise and day_win[0][0] <= 6 * 60):
                        continue
                    try:
                        t_start = _minutes(slot_def.get("target_start"))
                    except ValueError:
                        t_start = morning_floor
                    if role != "sunrise_optional" and t_start < morning_floor:
                        t_start = morning_floor
                    if t_start >= cutoff_mins - _MIN_SLOT_DURATION_MINS:
                        continue
                    sessions.append({
                        "role": role,
                        "desired_start": t_start,
                        "duration": int(slot_def.get("duration_mins") or 90),
                        "min_start": day_win[0][0] if role == "sunrise_optional" else max(day_win[0][0], morning_floor),
                        "prefer_food": role in ("lunch", "evening_dining"),
                        "prefer_cafe": role in ("evening_cafe", "cafe"),
                        "tags": tuple(slot_def.get("preferred_tags") or ()),
                    })
            else:
                sessions = _build_session_plan_for_day(
                    day_win,
                    morning_floor=morning_floor,
                    wants_sunrise=wants_sunrise,
                    cutoff_mins=cutoff_mins,
                )

            for sess in sessions:
                used_today = {s.place_id for s in placed_by_day[d]}
                anchor = placed_by_day[d][-1].coords if placed_by_day[d] else anchor_default
                pick = _select_best_candidate_for_slot(
                    candidates,
                    day_num=d,
                    day_windows=day_win,
                    existing_day_stops=placed_by_day[d],
                    all_placed_stops=all_placed,
                    used_global=used_global,
                    used_today=used_today,
                    visit_date=vd,
                    desired_start=sess["desired_start"],
                    duration_mins=sess["duration"],
                    min_start=sess["min_start"],
                    max_end=cutoff_mins,
                    party_size=party_size,
                    managed_accom_ids=managed_accom_ids,
                    activity_budget_cap=activity_budget_cap,
                    meals_reserve_cap=meals_reserve_cap,
                    meals_inc_itinerary_food=meals_inc_itinerary_food,
                    preferred_tags=sess.get("tags", ()),
                    prefer_food=bool(sess.get("prefer_food")),
                    prefer_cafe=bool(sess.get("prefer_cafe")),
                    anchor_coords=anchor,
                    fixed_nodes=fixed_nodes,
                    route_lookup=route_lookup,
                    extra_buffer_mins=extra_buf,
                )
                if pick is not None:
                    p, sm, em = pick
                    c_min, is_slb, is_food_flag = _place_cost_tuple(p, party_size=party_size, managed_accom_ids=managed_accom_ids)
                    st = _PlacedStop(
                        place_id=p["id"], start_m=sm, end_m=em,
                        ai_reason=_grounded_reason_vi(p, sess["role"]),
                        coords=_coordinates(p), cost_min=c_min, is_strict_lb=is_slb,
                        is_food=is_food_flag, is_required=p["id"] in required, is_managed_accom=p["id"] in managed_accom_ids,
                    )
                    placed_by_day[d].append(st)
                    all_placed.append(st)
                    used_global.add(p["id"])

            # Ensure active day is never left empty if ANY valid candidate fits its actual window
            if not placed_by_day[d]:
                pick_any = _select_best_candidate_for_slot(
                    candidates,
                    day_num=d,
                    day_windows=day_win,
                    existing_day_stops=placed_by_day[d],
                    all_placed_stops=all_placed,
                    used_global=used_global,
                    used_today=set(),
                    visit_date=vd,
                    desired_start=None,
                    duration_mins=60,
                    min_start=day_win[0][0],
                    max_end=cutoff_mins,
                    party_size=party_size,
                    managed_accom_ids=managed_accom_ids,
                    activity_budget_cap=activity_budget_cap,
                    meals_reserve_cap=meals_reserve_cap,
                    meals_inc_itinerary_food=meals_inc_itinerary_food,
                    anchor_coords=anchor_default,
                    allow_lodging=(extra_buf == 0),
                    fixed_nodes=fixed_nodes,
                    route_lookup=route_lookup,
                    extra_buffer_mins=extra_buf,
                )
                if pick_any is not None:
                    p, sm, em = pick_any
                    c_min, is_slb, is_food_flag = _place_cost_tuple(p, party_size=party_size, managed_accom_ids=managed_accom_ids)
                    st = _PlacedStop(
                        place_id=p["id"], start_m=sm, end_m=em,
                        ai_reason=_grounded_reason_vi(p),
                        coords=_coordinates(p), cost_min=c_min, is_strict_lb=is_slb,
                        is_food=is_food_flag, is_required=p["id"] in required, is_managed_accom=p["id"] in managed_accom_ids,
                    )
                    placed_by_day[d].append(st)
                    all_placed.append(st)
                    used_global.add(p["id"])

        # Step 3: Validate strictly with the exact same production validator as Gemini
        empty_active = [d for d in active_days if not placed_by_day[d]]
        if empty_active:
            # Determine with concrete evidence whether budget or time/hours prevented filling empty_active
            budget_blocked_days = 0
            time_blocked_days = 0
            for d_empty in empty_active:
                vd_e = trip_day_date(start_date, d_empty)
                dw_e = [(a, b) for a, b in (list(windows.get(d_empty, ())) if windows is not None else [(0, cutoff_mins)]) if a < b]
                unbounded_pick = (
                    _select_best_candidate_for_slot(
                        candidates,
                        day_num=d_empty,
                        day_windows=dw_e,
                        existing_day_stops=placed_by_day[d_empty],
                        all_placed_stops=all_placed,
                        used_global=used_global,
                        used_today=set(),
                        visit_date=vd_e,
                        desired_start=None,
                        duration_mins=60,
                        min_start=dw_e[0][0] if dw_e else 0,
                        max_end=cutoff_mins,
                        party_size=party_size,
                        managed_accom_ids=managed_accom_ids,
                        activity_budget_cap=None,
                        meals_reserve_cap=meals_reserve_cap,
                        meals_inc_itinerary_food=meals_inc_itinerary_food,
                        anchor_coords=anchor_default,
                        allow_lodging=True,
                        fixed_nodes=fixed_nodes,
                        route_lookup=route_lookup,
                        extra_buffer_mins=0,
                    )
                    if (dw_e and activity_budget_cap is not None)
                    else None
                )
                if unbounded_pick is not None:
                    budget_blocked_days += 1
                else:
                    time_blocked_days += 1

            if budget_blocked_days > 0 and time_blocked_days == 0:
                last_failure_code = "BUDGET_INSUFFICIENT"
                last_failure_reason = "Ngân sách còn lại sau phương tiện và lưu trú chưa đủ cho các điểm tham quan phù hợp."
            elif time_blocked_days > 0 and budget_blocked_days == 0:
                last_failure_code = "INSUFFICIENT_TIME"
                last_failure_reason = (
                    "Khung giờ rảnh và thời gian di chuyển giữa các mốc cố định chưa đủ để xếp điểm tham quan mở cửa phù hợp."
                )
            else:
                last_failure_code = "INFEASIBLE_MULTI_CONSTRAINT"
                last_failure_reason = (
                    "Chưa tìm được lịch trình thỏa mãn đồng thời khung giờ di chuyển, giờ mở cửa và ngân sách hiện tại."
                )
            continue

        candidate_json = _placed_days_to_json(placed_by_day, expected_days)
        try:
            validated = validate_plan_draft_against_context(
                candidate_json,
                catalog=raw_by_id,
                raw_places_by_id=raw_by_id,
                expected_days=expected_days,
                start_date=start_date,
                party_size=party_size,
                required=required,
                excluded=excluded,
                windows=windows,
                effective_no_activity_days=effective_no_activity_days,
                cutoff_empty_days=cutoff_empty_days,
                cutoff_mins=cutoff_mins,
                managed_accom_ids=managed_accom_ids,
                activity_budget_cap=activity_budget_cap,
                meals_reserve_cap=meals_reserve_cap,
                meals_inc_itinerary_food=meals_inc_itinerary_food,
            )
            return validated, None
        except _PlanValidationError as exc:
            if exc.reason_code == "EXCEEDS_ACTIVITY_BUDGET":
                last_failure_code = "BUDGET_INSUFFICIENT"
                last_failure_reason = "Tổng chi phí các điểm tham quan vượt phần ngân sách còn lại của chuyến đi."
            elif exc.reason_code == "OUTSIDE_OPENING_HOURS":
                last_failure_code = "OUTSIDE_OPENING_HOURS"
                last_failure_reason = "Các điểm tham quan phù hợp hiện không mở cửa trong khung giờ rảnh của chuyến đi."
            elif exc.reason_code == "OUTSIDE_ACTIVITY_WINDOW":
                last_failure_code = "INSUFFICIENT_TIME"
                last_failure_reason = "Khung giờ hoạt động khả dụng không đủ để xếp lịch tham quan hợp lệ."
            else:
                last_failure_code = "INFEASIBLE_MULTI_CONSTRAINT"
                last_failure_reason = "Chưa tìm được lịch trình hợp lệ thỏa mãn đồng thời các ràng buộc hiện tại."
            logger.debug("Local catalog planner attempt (extra_buf=%d) rejected by validator: %s", extra_buf, exc.reason_code)
            continue
        except (KeyError, IndexError, AttributeError, TypeError, ValueError) as exc:
            last_failure_code = "INFEASIBLE_MULTI_CONSTRAINT"
            last_failure_reason = "Chưa tìm được lịch trình hợp lệ thỏa mãn đồng thời các ràng buộc hiện tại."
            logger.debug("Local catalog planner attempt (extra_buf=%d) rejected by validator: %s", extra_buf, type(exc).__name__)
            continue

    return _record_failure(last_failure_code, last_failure_reason)


# ---------------------------------------------------------------------------
# Stage D — Curated Adaptable Destination Templates
# ---------------------------------------------------------------------------
def _select_curated_template(
    context: Mapping[str, Any],
    *,
    active_days_count: int,
) -> dict[str, Any] | None:
    templates = _load_curated_templates()
    if not templates:
        return None
    dest = normalized(context.get("destination_city") or "")
    pref_tokens = tags(context.get("travel_styles")) | tags(context.get("preferences"))
    notes_low = normalized(context.get("user_notes") or "")
    raw_budget = _price(context.get("total_budget_vnd"))
    raw_party = context.get("party_size", 1)
    party = raw_party if (isinstance(raw_party, int) and not isinstance(raw_party, bool) and raw_party >= 1) else 1
    budget_per_person = (raw_budget / party) if raw_budget is not None else None
    is_budget_tier = bool(
        (budget_per_person is not None and budget_per_person <= 1_800_000)
        or "tiết kiệm" in notes_low
        or "budget" in notes_low
    )

    best: tuple[tuple, dict[str, Any]] | None = None
    for tmpl in templates:
        dest_keys = [normalized(k) for k in (tmpl.get("destination_keys") or ())]
        exact_dest = any(k != "*" and k in dest for k in dest_keys)
        wildcard_dest = "*" in dest_keys
        if not exact_dest and not wildcard_dest:
            continue
        t_themes = {normalized(t) for t in (tmpl.get("themes") or ())}
        theme_hits = len(pref_tokens & t_themes) + sum(1 for t in t_themes if t and t in notes_low)
        day_diff = abs(int(tmpl.get("target_active_days") or active_days_count) - active_days_count)
        budget_match = 1 if (is_budget_tier and tmpl.get("budget_tier") == "budget") else 0
        score = (
            0 if exact_dest else 1,
            -budget_match,
            -theme_hits,
            day_diff,
            str(tmpl.get("template_id") or ""),
        )
        if best is None or score < best[0]:
            best = (score, tmpl)
    return best[1] if best is not None else None


def build_curated_template_plan(
    *,
    context: Mapping[str, Any],
    allowed_place_ids: set[str],
    expected_days: int,
    required: set[str],
    excluded: set[str],
    windows: Mapping[int, list[tuple[int, int]]] | None,
    effective_no_activity_days: set[int],
    cutoff_empty_days: set[int],
    cutoff_mins: int,
    managed_accom_ids: set[str],
    activity_budget_cap: Decimal | None,
    meals_reserve_cap: Decimal,
    meals_inc_itinerary_food: bool,
    route_lookup: Mapping[tuple[tuple[float, float], tuple[float, float]], int] | None = None,
    failure_meta_sink: dict[str, Any] | None = None,
) -> tuple[PlanningResponse | None, str | None, str | None]:
    """Adapt a curated destination skeleton dynamically to the verified live catalog and revalidate."""
    active_days_count = max(1, expected_days - len(effective_no_activity_days))
    tmpl = _select_curated_template(context, active_days_count=active_days_count)
    if tmpl is None:
        return None, None, "Chưa có mẫu hành trình phù hợp cho điểm đến này."
    days_skel = tmpl.get("days") if isinstance(tmpl.get("days"), list) else []
    if not days_skel:
        return None, None, "Mẫu hành trình không có khung ngày hợp lệ."
    resp, err = build_local_catalog_plan(
        context=context,
        allowed_place_ids=allowed_place_ids,
        expected_days=expected_days,
        required=required,
        excluded=excluded,
        windows=windows,
        effective_no_activity_days=effective_no_activity_days,
        cutoff_empty_days=cutoff_empty_days,
        cutoff_mins=cutoff_mins,
        managed_accom_ids=managed_accom_ids,
        activity_budget_cap=activity_budget_cap,
        meals_reserve_cap=meals_reserve_cap,
        meals_inc_itinerary_food=meals_inc_itinerary_food,
        custom_day_skeletons=days_skel,
        route_lookup=route_lookup,
        failure_meta_sink=failure_meta_sink,
    )
    return resp, str(tmpl.get("template_id") or ""), err


async def _warm_route_lookup_for_plan(
    resp: PlanningResponse,
    *,
    raw_places_by_id: Mapping[str, Mapping[str, Any]],
    fixed_nodes: Sequence[Mapping[str, Any]],
    start_date: date | None,
    route_provider: Callable[..., Awaitable[dict[str, Any]]] | None,
    route_lookup: dict[tuple[tuple[float, float], tuple[float, float]], int],
) -> bool:
    """Query route_provider only for actual adjacent legs of ``resp``. Returns True if any new route duration exceeded estimate."""
    if route_provider is None or resp.plan is None:
        return False

    pairs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    stop_nodes: list[dict[str, Any]] = []

    for day in resp.plan.days:
        day_d = trip_day_date(start_date, day.day_number)
        day_origin = datetime.combine(day_d, time.min, tzinfo=_LOCAL_TZ) if day_d is not None else None
        prev_coords: tuple[float, float] | None = None
        for idx, st in enumerate(day.stops):
            pl = raw_places_by_id.get(st.place_id)
            c = _coordinates(pl)
            if prev_coords is not None and c is not None and haversine_km(prev_coords, c) > _SAME_LOCATION_KM:
                pairs.append((prev_coords, c))
            prev_coords = c
            if day_origin is not None:
                try:
                    sm, em = _minutes(st.start_time), _minutes(st.end_time)
                except ValueError:
                    continue
                stop_nodes.append({
                    "kind": "STOP",
                    "start_at": day_origin + timedelta(minutes=sm),
                    "end_at": day_origin + timedelta(minutes=em),
                    "start_coords": c,
                    "end_coords": c,
                })

    if fixed_nodes and stop_nodes:
        merged = sorted(
            [*fixed_nodes, *stop_nodes],
            key=lambda item: (item["start_at"], item["end_at"], 0 if item.get("kind") == "FIXED" else 1),
        )
        for prev_n, next_n in zip(merged, merged[1:]):
            if prev_n.get("kind") == "STOP" and next_n.get("kind") == "STOP":
                continue
            a_c, b_c = prev_n.get("end_coords"), next_n.get("start_coords")
            if a_c is not None and b_c is not None and haversine_km(a_c, b_c) > _SAME_LOCATION_KM:
                pairs.append((a_c, b_c))

    changed = False
    for a_c, b_c in dict.fromkeys(pairs):
        if (a_c, b_c) in route_lookup:
            continue
        try:
            r = await route_provider(a_c, b_c, "driving")
            dur_val = _price(r.get("duration_mins"))
            if dur_val is None or _price(r.get("distance_km")) is None:
                raise ValueError("Missing route measurements")
            exact_mins = max(1, math.ceil(float(dur_val)))
        except Exception:
            est = estimate_route(a_c, b_c)
            exact_mins = max(1, math.ceil(float(est.get("duration_mins") or 10)))
        est_default = max(1, math.ceil(float(estimate_route(a_c, b_c).get("duration_mins") or 10)))
        route_lookup[(a_c, b_c)] = exact_mins
        if exact_mins > est_default:
            changed = True
    return changed


def _reconcile_plan_optional_stops_for_travel(
    resp: PlanningResponse,
    *,
    context: Mapping[str, Any],
    allowed_place_ids: set[str],
    expected_days: int,
    required: set[str],
    excluded: set[str],
    windows: Mapping[int, list[tuple[int, int]]] | None,
    effective_no_activity_days: set[int],
    cutoff_empty_days: set[int],
    cutoff_mins: int,
    managed_accom_ids: set[str],
    activity_budget_cap: Decimal | None,
    meals_reserve_cap: Decimal,
    meals_inc_itinerary_food: bool,
    route_lookup: Mapping[tuple[tuple[float, float], tuple[float, float]], int],
) -> PlanningResponse | None:
    """When exact route durations reveal a tight-window travel conflict, try shifting, replacing,
    or dropping optional stops in deterministic order (never moving fixed events, dropping required
    stops, or relaxing opening hours), then re-validate the entire schedule."""
    if resp.plan is None:
        return None
    start_date = coerce_visit_date(context.get("start_date"))
    raw_party = context.get("party_size", 1)
    party_size = raw_party if (isinstance(raw_party, int) and not isinstance(raw_party, bool) and raw_party >= 1) else 1
    candidates, raw_by_id = _build_verified_candidate_pool(
        context,
        allowed_place_ids=allowed_place_ids,
        excluded_place_ids=excluded,
        required_place_ids=required,
        expected_days=expected_days,
        start_date=start_date,
        windows=windows,
    )
    if not candidates:
        return None
    fixed_nodes = _build_trip_fixed_nodes_from_context(context, start_date, expected_days)
    morning_floor, _ = parse_morning_preferences(context.get("user_notes"))
    active_days = [d for d in range(1, expected_days + 1) if d not in effective_no_activity_days]

    placed_by_day: dict[int, list[_PlacedStop]] = {d: [] for d in range(1, expected_days + 1)}
    all_placed: list[_PlacedStop] = []
    used_global: set[str] = set()

    for day in resp.plan.days:
        d = day.day_number
        if d in effective_no_activity_days:
            continue
        vd = trip_day_date(start_date, d)
        day_win = [(a, b) for a, b in (list(windows.get(d, ())) if windows is not None else [(0, cutoff_mins)]) if a < b]
        # Order: place required stops on this day first so optional stops never crowd out required ones
        ordered_raw = sorted(day.stops, key=lambda st: (0 if st.place_id in required else 1, _minutes(st.start_time)))
        for st in ordered_raw:
            place = raw_by_id.get(st.place_id)
            if place is None:
                continue
            orig_s, orig_e = _minutes(st.start_time), _minutes(st.end_time)
            dur = max(_MIN_SLOT_DURATION_MINS, min(180, orig_e - orig_s))
            # 1) Try keeping or shifting this stop within valid windows + exact route gaps + opening hours
            shifted = _find_slot_in_day(
                place,
                day_windows=day_win,
                existing_stops=placed_by_day[d],
                visit_date=vd,
                desired_start=orig_s,
                duration_mins=dur,
                min_start=day_win[0][0] if (st.place_id in required or orig_s < morning_floor) else max(day_win[0][0], morning_floor),
                max_end=cutoff_mins,
                fixed_nodes=fixed_nodes,
                route_lookup=route_lookup,
                extra_buffer_mins=0,
            )
            if shifted is not None:
                c_min, is_slb, is_food_flag = _place_cost_tuple(place, party_size=party_size, managed_accom_ids=managed_accom_ids)
                cand_st = _PlacedStop(
                    place_id=st.place_id,
                    start_m=shifted[0],
                    end_m=shifted[1],
                    ai_reason=st.ai_reason,
                    coords=_coordinates(place),
                    cost_min=c_min,
                    is_strict_lb=is_slb,
                    is_food=is_food_flag,
                    is_required=st.place_id in required,
                    is_managed_accom=st.place_id in managed_accom_ids,
                )
                if _within_activity_budget(
                    [*all_placed, cand_st],
                    activity_budget_cap=activity_budget_cap,
                    meals_reserve_cap=meals_reserve_cap,
                    meals_inc_itinerary_food=meals_inc_itinerary_food,
                ):
                    placed_by_day[d].append(cand_st)
                    all_placed.append(cand_st)
                    used_global.add(st.place_id)
                    continue

            if st.place_id in required:
                return None

            # 2) Optional stop doesn't fit: try replacing with a closer candidate that fits exact route gaps
            used_today = {x.place_id for x in placed_by_day[d]}
            anchor = placed_by_day[d][-1].coords if placed_by_day[d] else _coordinates(context.get("location_anchor"))
            repl = _select_best_candidate_for_slot(
                candidates,
                day_num=d,
                day_windows=day_win,
                existing_day_stops=placed_by_day[d],
                all_placed_stops=all_placed,
                used_global=used_global,
                used_today=used_today,
                visit_date=vd,
                desired_start=orig_s,
                duration_mins=dur,
                min_start=day_win[0][0] if orig_s < morning_floor else max(day_win[0][0], morning_floor),
                max_end=cutoff_mins,
                party_size=party_size,
                managed_accom_ids=managed_accom_ids,
                activity_budget_cap=activity_budget_cap,
                meals_reserve_cap=meals_reserve_cap,
                meals_inc_itinerary_food=meals_inc_itinerary_food,
                prefer_food=_is_food(place),
                prefer_cafe=_is_cafe(place),
                anchor_coords=anchor,
                fixed_nodes=fixed_nodes,
                route_lookup=route_lookup,
                extra_buffer_mins=0,
            )
            if repl is not None:
                rp, rsm, rem = repl
                c_min, is_slb, is_food_flag = _place_cost_tuple(rp, party_size=party_size, managed_accom_ids=managed_accom_ids)
                repl_st = _PlacedStop(
                    place_id=rp["id"],
                    start_m=rsm,
                    end_m=rem,
                    ai_reason=_grounded_reason_vi(rp),
                    coords=_coordinates(rp),
                    cost_min=c_min,
                    is_strict_lb=is_slb,
                    is_food=is_food_flag,
                    is_required=False,
                    is_managed_accom=rp["id"] in managed_accom_ids,
                )
                placed_by_day[d].append(repl_st)
                all_placed.append(repl_st)
                used_global.add(rp["id"])
            # 3) Otherwise drop this optional stop cleanly (if day still has >= 1 stop, or fill 1 stop below)

        if not placed_by_day[d] and day_win:
            pick_one = _select_best_candidate_for_slot(
                candidates,
                day_num=d,
                day_windows=day_win,
                existing_day_stops=placed_by_day[d],
                all_placed_stops=all_placed,
                used_global=used_global,
                used_today=set(),
                visit_date=vd,
                desired_start=None,
                duration_mins=60,
                min_start=day_win[0][0],
                max_end=cutoff_mins,
                party_size=party_size,
                managed_accom_ids=managed_accom_ids,
                activity_budget_cap=activity_budget_cap,
                meals_reserve_cap=meals_reserve_cap,
                meals_inc_itinerary_food=meals_inc_itinerary_food,
                anchor_coords=_coordinates(context.get("location_anchor")),
                allow_lodging=True,
                fixed_nodes=fixed_nodes,
                route_lookup=route_lookup,
                extra_buffer_mins=0,
            )
            if pick_one is not None:
                rp, rsm, rem = pick_one
                c_min, is_slb, is_food_flag = _place_cost_tuple(rp, party_size=party_size, managed_accom_ids=managed_accom_ids)
                one_st = _PlacedStop(
                    place_id=rp["id"],
                    start_m=rsm,
                    end_m=rem,
                    ai_reason=_grounded_reason_vi(rp),
                    coords=_coordinates(rp),
                    cost_min=c_min,
                    is_strict_lb=is_slb,
                    is_food=is_food_flag,
                    is_required=rp["id"] in required,
                    is_managed_accom=rp["id"] in managed_accom_ids,
                )
                placed_by_day[d].append(one_st)
                all_placed.append(one_st)
                used_global.add(rp["id"])

    if any(not placed_by_day[d] for d in active_days) or (required - used_global):
        return None

    reconciled_json = _placed_days_to_json(placed_by_day, expected_days)
    try:
        return validate_plan_draft_against_context(
            reconciled_json,
            catalog=raw_by_id,
            raw_places_by_id=raw_by_id,
            expected_days=expected_days,
            start_date=start_date,
            party_size=party_size,
            required=required,
            excluded=excluded,
            windows=windows,
            effective_no_activity_days=effective_no_activity_days,
            cutoff_empty_days=cutoff_empty_days,
            cutoff_mins=cutoff_mins,
            managed_accom_ids=managed_accom_ids,
            activity_budget_cap=activity_budget_cap,
            meals_reserve_cap=meals_reserve_cap,
            meals_inc_itinerary_food=meals_inc_itinerary_food,
        )
    except (_PlanValidationError, KeyError, IndexError, AttributeError, TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Hybrid 4-Stage Orchestrator (Stage A -> Stage B -> Stage C -> Stage D)
# ---------------------------------------------------------------------------
async def generate_reliable_plan(
    context: dict,
    *,
    allowed_place_ids: set[str],
    expected_days: int,
    required_place_ids: set[str] | None = None,
    excluded_place_ids: set[str] | None = None,
    enable_fallback: bool | None = None,
    post_validator: Callable[[PlanningResponse], Awaitable[str | None]] | None = None,
    route_provider: Callable[..., Awaitable[dict[str, Any]]] | None = None,
    post_rejection_sink: dict[str, Any] | None = None,
) -> ReliablePlanResult:
    """Run Stage A (Gemini) -> Stage B (Local Repair) -> Stage C (Catalog Planner) -> Stage D (Curated Template).

    - Uses typed failure codes (never matches Vietnamese strings).
    - Never bypasses auth, invalid 422 input, DB errors, safety refusals, or impossible constraints.
    - Every successful output from any stage passes identical production validation (+ optional ``post_validator``).
    """
    started = time_mod.monotonic()
    fallback_on = (
        bool(getattr(settings, "PLANNING_FALLBACK_ENABLED", True))
        if enable_fallback is None
        else bool(enable_fallback)
    )
    required = set(required_place_ids or ())
    excluded = set(excluded_place_ids or ())

    # Stage A: Primary Gemini structured generation
    outcome: GeminiAttemptOutcome = await attempt_gemini_plan(
        context,
        allowed_place_ids=allowed_place_ids,
        expected_days=expected_days,
        required_place_ids=required,
        excluded_place_ids=excluded,
    )

    def _make_diag(
        source: GenerationSource,
        *,
        fallback_reason: str | None,
        repair_attempts: int,
        validation_outcome: str,
        template_id: str | None = None,
        infeasible_reason_code: str | None = None,
    ) -> dict[str, Any]:
        diag: dict[str, Any] = {
            "generation_source": source,
            "fallback_reason_code": fallback_reason,
            "provider_attempts": outcome.provider_attempts,
            "local_repair_attempts": repair_attempts,
            "generation_duration_ms": int(round((time_mod.monotonic() - started) * 1000)),
            "validation_outcome": validation_outcome,
            "fallback_notice_vi": _FALLBACK_NOTICES_VI.get(source),
        }
        if template_id:
            diag["template_id"] = template_id
        if infeasible_reason_code:
            diag["infeasible_reason_code"] = infeasible_reason_code
        return diag

    def _infer_infeasible_reason_code(
        reason_text: str | None,
        *,
        structured_code: str | None = None,
    ) -> str:
        if structured_code:
            return structured_code
        ab = context.get("activity_budget_vnd")
        if isinstance(ab, Mapping) and ab.get("logistics_exceeds_budget"):
            return "BUDGET_EXCEEDED_LOGISTICS"
        low = str(reason_text or "").casefold()
        if outcome.cutoff_empty_days or "giới hạn kết thúc ngày" in low:
            return "DAILY_CUTOFF_EXCEEDED"
        if not outcome.catalog:
            return "EMPTY_CATALOG"
        if required - outcome.catalog.keys():
            return "REQUIRED_PLACE_INVALID"
        if "đồng thời" in low:
            return "INFEASIBLE_MULTI_CONSTRAINT"
        if "sức chứa" in low or "chưa đủ chỗ" in low or "không đủ chỗ" in low:
            return "ACCOMMODATION_CAPACITY_INSUFFICIENT"
        if (
            "vượt ngân sách" in low
            or "ngân sách chưa đủ" in low
            or "ngân sách còn lại" in low
            or "ngân sách hoạt động còn lại không đủ" in low
        ):
            return "BUDGET_INSUFFICIENT"
        if "giờ mở cửa" in low and "ngân sách" not in low:
            return "OUTSIDE_OPENING_HOURS"
        if ("khung giờ" in low or "thời gian di chuyển" in low) and "ngân sách" not in low:
            return "INSUFFICIENT_TIME"
        return "INFEASIBLE_MULTI_CONSTRAINT"

    start_date_ctx = coerce_visit_date(context.get("start_date"))
    fixed_nodes_ctx = _build_trip_fixed_nodes_from_context(context, start_date_ctx, expected_days)
    route_lookup: dict[tuple[tuple[float, float], tuple[float, float]], int] = {}

    async def _validate_or_reconcile_candidate(cand_resp: PlanningResponse) -> tuple[PlanningResponse | None, str | None]:
        """Warm exact route times for cand_resp; if post_validator fails on travel gaps, reconcile optional stops and re-check."""
        await _warm_route_lookup_for_plan(
            cand_resp,
            raw_places_by_id=outcome.raw_places_by_id,
            fixed_nodes=fixed_nodes_ctx,
            start_date=start_date_ctx,
            route_provider=route_provider,
            route_lookup=route_lookup,
        )
        if post_validator is None:
            return cand_resp, None
        err = await post_validator(cand_resp)
        if err is None:
            return cand_resp, None
        # Try shifting / replacing / dropping optional stops with exact learned route_lookup and re-validating full schedule
        reconciled = _reconcile_plan_optional_stops_for_travel(
            cand_resp,
            context=context,
            allowed_place_ids=allowed_place_ids,
            expected_days=expected_days,
            required=required,
            excluded=excluded,
            windows=outcome.effective_windows,
            effective_no_activity_days=outcome.effective_no_activity_days,
            cutoff_empty_days=outcome.cutoff_empty_days,
            cutoff_mins=outcome.cutoff_mins,
            managed_accom_ids=outcome.managed_accom_ids,
            activity_budget_cap=outcome.activity_budget_cap,
            meals_reserve_cap=outcome.meals_reserve_cap,
            meals_inc_itinerary_food=outcome.meals_inc_itinerary_food,
            route_lookup=route_lookup,
        )
        if reconciled is not None:
            await _warm_route_lookup_for_plan(
                reconciled,
                raw_places_by_id=outcome.raw_places_by_id,
                fixed_nodes=fixed_nodes_ctx,
                start_date=start_date_ctx,
                route_provider=route_provider,
                route_lookup=route_lookup,
            )
            err2 = await post_validator(reconciled)
            if err2 is None:
                return reconciled, None
        return None, err

    # Stage A returned a structurally valid PlanningResponse (either 'draft' or 'no_plan')
    stage_a_post_failure_reason: str | None = None
    raw_for_repair = outcome.raw_draft_dict
    if outcome.response is not None:
        if outcome.response.status == "draft":
            if post_validator is None:
                return ReliablePlanResult(
                    response=outcome.response,
                    generation_source="GEMINI" if outcome.provider_attempts > 0 else "LOCAL_PLANNER",
                    diagnostics=_make_diag(
                        "GEMINI" if outcome.provider_attempts > 0 else "LOCAL_PLANNER",
                        fallback_reason=None,
                        repair_attempts=0,
                        validation_outcome="VALID",
                    ),
                )
            post_err = await post_validator(outcome.response)
            if post_err is None:
                return ReliablePlanResult(
                    response=outcome.response,
                    generation_source="GEMINI" if outcome.provider_attempts > 0 else "LOCAL_PLANNER",
                    diagnostics=_make_diag(
                        "GEMINI" if outcome.provider_attempts > 0 else "LOCAL_PLANNER",
                        fallback_reason=None,
                        repair_attempts=0,
                        validation_outcome="VALID",
                    ),
                )
            # Gemini produced a schema-valid draft that failed downstream full feasibility (e.g. route/fixed-event gap)
            stage_a_post_failure_reason = post_err
            raw_for_repair = outcome.response.model_dump(mode="json")
        else:
            # Distinguish deterministic pre-Gemini infeasibility (provider_attempts == 0)
            # from provider-returned no_plan (provider_attempts > 0).
            if outcome.provider_attempts == 0 or not fallback_on:
                pre_reason = outcome.response.failure.reason if outcome.response.failure else None
                return ReliablePlanResult(
                    response=outcome.response,
                    generation_source="NONE",
                    diagnostics=_make_diag(
                        "NONE",
                        fallback_reason=None,
                        repair_attempts=0,
                        validation_outcome="INFEASIBLE",
                        infeasible_reason_code=_infer_infeasible_reason_code(pre_reason),
                    ),
                )
            # Provider returned no_plan while pre-Gemini checks found feasible catalog/windows:
            # fall through to Stage C (LOCAL_PLANNER) / Stage D (CURATED_TEMPLATE) with 0 extra Gemini calls.
            stage_a_post_failure_reason = "GEMINI_NO_PLAN"
            raw_for_repair = None

    # Stage A failed or failed downstream feasibility validation
    fallback_reason = stage_a_post_failure_reason or outcome.reason_code or "PROVIDER_FAILURE"

    # Never bypass safety refusals or explicit non-fallback errors
    if stage_a_post_failure_reason is None and not outcome.fallback_eligible:
        exc_non_fb = HTTPException(outcome.http_status or 502, detail=outcome.http_detail)
        if outcome.reason_code:
            exc_non_fb.reason_code = outcome.reason_code  # type: ignore[attr-defined]
        raise exc_non_fb from None

    if not fallback_on:
        if stage_a_post_failure_reason is not None and outcome.response is not None:
            return ReliablePlanResult(
                response=outcome.response,
                generation_source="GEMINI",
                diagnostics=_make_diag(
                    "GEMINI",
                    fallback_reason=stage_a_post_failure_reason,
                    repair_attempts=0,
                    validation_outcome="POST_VALIDATION_FAILED",
                ),
            )
        exc_disabled = HTTPException(outcome.http_status or 502, detail=outcome.http_detail)
        if outcome.reason_code:
            exc_disabled.reason_code = outcome.reason_code  # type: ignore[attr-defined]
        raise exc_disabled from None

    # Stage B: Deterministic local repair (0 extra Gemini calls)
    repair_attempts = 0
    if raw_for_repair is not None:
        repaired, repair_attempts = repair_gemini_draft(
            raw_for_repair,
            context=context,
            allowed_place_ids=allowed_place_ids,
            expected_days=expected_days,
            required=required,
            excluded=excluded,
            windows=outcome.effective_windows,
            effective_no_activity_days=outcome.effective_no_activity_days,
            cutoff_empty_days=outcome.cutoff_empty_days,
            cutoff_mins=outcome.cutoff_mins,
            managed_accom_ids=outcome.managed_accom_ids,
            activity_budget_cap=outcome.activity_budget_cap,
            meals_reserve_cap=outcome.meals_reserve_cap,
            meals_inc_itinerary_food=outcome.meals_inc_itinerary_food,
            route_lookup=route_lookup,
        )
        if repaired is not None:
            valid_repaired, _ = await _validate_or_reconcile_candidate(repaired)
            if valid_repaired is not None:
                logger.info(
                    "Hybrid planning recovered via Stage B (GEMINI_REPAIRED, reason=%s, repair_attempts=%d)",
                    fallback_reason,
                    repair_attempts,
                )
                return ReliablePlanResult(
                    response=valid_repaired,
                    generation_source="GEMINI_REPAIRED",
                    diagnostics=_make_diag(
                        "GEMINI_REPAIRED",
                        fallback_reason=fallback_reason,
                        repair_attempts=repair_attempts,
                        validation_outcome="VALID",
                    ),
                )

    # Stage C: Independent deterministic catalog-based local planner (0 extra Gemini calls)
    local_failure_meta: dict[str, Any] = {}
    local_resp, local_err = build_local_catalog_plan(
        context=context,
        allowed_place_ids=allowed_place_ids,
        expected_days=expected_days,
        required=required,
        excluded=excluded,
        windows=outcome.effective_windows,
        effective_no_activity_days=outcome.effective_no_activity_days,
        cutoff_empty_days=outcome.cutoff_empty_days,
        cutoff_mins=outcome.cutoff_mins,
        managed_accom_ids=outcome.managed_accom_ids,
        activity_budget_cap=outcome.activity_budget_cap,
        meals_reserve_cap=outcome.meals_reserve_cap,
        meals_inc_itinerary_food=outcome.meals_inc_itinerary_food,
        route_lookup=route_lookup,
        failure_meta_sink=local_failure_meta,
    )
    if local_resp is not None:
        valid_local, _ = await _validate_or_reconcile_candidate(local_resp)
        if valid_local is None and route_lookup:
            # Re-run Stage C once directly with exact learned route_lookup
            local_resp_2, local_err_2 = build_local_catalog_plan(
                context=context,
                allowed_place_ids=allowed_place_ids,
                expected_days=expected_days,
                required=required,
                excluded=excluded,
                windows=outcome.effective_windows,
                effective_no_activity_days=outcome.effective_no_activity_days,
                cutoff_empty_days=outcome.cutoff_empty_days,
                cutoff_mins=outcome.cutoff_mins,
                managed_accom_ids=outcome.managed_accom_ids,
                activity_budget_cap=outcome.activity_budget_cap,
                meals_reserve_cap=outcome.meals_reserve_cap,
                meals_inc_itinerary_food=outcome.meals_inc_itinerary_food,
                route_lookup=route_lookup,
                failure_meta_sink=local_failure_meta,
            )
            if local_resp_2 is not None:
                valid_local, _ = await _validate_or_reconcile_candidate(local_resp_2)
            elif local_err_2:
                local_err = local_err_2
        if valid_local is not None:
            logger.info(
                "Hybrid planning recovered via Stage C (LOCAL_PLANNER, reason=%s)",
                fallback_reason,
            )
            return ReliablePlanResult(
                response=valid_local,
                generation_source="LOCAL_PLANNER",
                diagnostics=_make_diag(
                    "LOCAL_PLANNER",
                    fallback_reason=fallback_reason,
                    repair_attempts=repair_attempts,
                    validation_outcome="VALID",
                ),
            )

    # Stage D: Curated destination skeleton template fallback (0 extra Gemini calls)
    tmpl_failure_meta: dict[str, Any] = {}
    tmpl_resp, tmpl_id, tmpl_err = build_curated_template_plan(
        context=context,
        allowed_place_ids=allowed_place_ids,
        expected_days=expected_days,
        required=required,
        excluded=excluded,
        windows=outcome.effective_windows,
        effective_no_activity_days=outcome.effective_no_activity_days,
        cutoff_empty_days=outcome.cutoff_empty_days,
        cutoff_mins=outcome.cutoff_mins,
        managed_accom_ids=outcome.managed_accom_ids,
        activity_budget_cap=outcome.activity_budget_cap,
        meals_reserve_cap=outcome.meals_reserve_cap,
        meals_inc_itinerary_food=outcome.meals_inc_itinerary_food,
        route_lookup=route_lookup,
        failure_meta_sink=tmpl_failure_meta,
    )
    if tmpl_resp is not None:
        valid_tmpl, _ = await _validate_or_reconcile_candidate(tmpl_resp)
        if valid_tmpl is not None:
            logger.info(
                "Hybrid planning recovered via Stage D (CURATED_TEMPLATE=%s, reason=%s)",
                tmpl_id,
                fallback_reason,
            )
            return ReliablePlanResult(
                response=valid_tmpl,
                generation_source="CURATED_TEMPLATE",
                diagnostics=_make_diag(
                    "CURATED_TEMPLATE",
                    fallback_reason=fallback_reason,
                    repair_attempts=repair_attempts,
                    validation_outcome="VALID",
                    template_id=tmpl_id,
                ),
            )

    # All 4 stages exhausted -> preserve exact concrete failure reason & structured reason_code!
    ab_ctx = context.get("activity_budget_vnd")
    post_code = str((post_rejection_sink or {}).get("reason_code") or "").strip() or None
    post_msg = str((post_rejection_sink or {}).get("message") or "").strip() or None
    post_issues = list((post_rejection_sink or {}).get("issues") or ())

    logistics_budget_msg = (
        str(ab_ctx.get("budget_status_message") or "").strip()
        if isinstance(ab_ctx, Mapping) and ab_ctx.get("logistics_exceeds_budget") and not post_code
        else ""
    )

    structured_stage_code: str | None = None
    if post_code:
        structured_stage_code = post_code
    elif logistics_budget_msg:
        structured_stage_code = "BUDGET_EXCEEDED_LOGISTICS"
    else:
        c_code = local_failure_meta.get("reason_code")
        d_code = tmpl_failure_meta.get("reason_code")
        if c_code and d_code and c_code != d_code:
            structured_stage_code = "INFEASIBLE_MULTI_CONSTRAINT"
        else:
            structured_stage_code = c_code or d_code

    reason_vi = (
        post_msg
        or logistics_budget_msg
        or local_err
        or tmpl_err
        or "Chưa tìm được lịch trình hợp lệ phù hợp đồng thời với các ràng buộc hiện tại của chuyến đi."
    )
    inf_code = _infer_infeasible_reason_code(reason_vi, structured_code=structured_stage_code)
    final_diag = _make_diag(
        "NONE",
        fallback_reason=fallback_reason,
        repair_attempts=repair_attempts,
        validation_outcome="INFEASIBLE",
        infeasible_reason_code=inf_code,
    )
    if post_issues:
        final_diag["infeasible_issues"] = post_issues
    return ReliablePlanResult(
        response=PlanningResponse.model_validate({
            "status": "no_plan",
            "plan": None,
            "failure": {"reason": reason_vi[:500]},
        }),
        generation_source="NONE",
        diagnostics=final_diag,
    )
