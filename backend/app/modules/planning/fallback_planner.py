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
    _coordinates,
    _minutes,
    _price,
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
) -> int:
    if a is None or b is None:
        return 20
    if a == b:
        return 5
    route = estimate_route(a, b)
    dur = math.ceil(float(route.get("duration_mins") or 15))
    # Add 10m conservative buffer and round up to 5-minute grid (bounded [15, 65])
    buffered = min(65, max(15, dur + 10))
    return ((buffered + 4) // 5) * 5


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
) -> tuple[int, int] | None:
    """Find a deterministic, conflict-free [start_m, end_m) fitting window, opening hours, and travel buffers."""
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

    sorted_existing = sorted(existing_stops, key=lambda s: (s.start_m, s.end_m))
    # Build free sub-intervals around existing stops with geographic travel buffers
    free_slots: list[tuple[int, int]] = []
    for sa, sb in candidate_spans:
        segs = [(sa, sb)]
        for ex in sorted_existing:
            buf_before = _estimate_travel_mins(place_coords, ex.coords)
            buf_after = _estimate_travel_mins(ex.coords, place_coords)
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

    fixed_by_day = _parse_fixed_event_boundaries_by_day(context.get("fixed_events"), start_date, expected_days)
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
        margin = _DEFAULT_OFFSITE_BUFFER_MINS if attempt_idx == 1 else 0
        placed_by_day: dict[int, list[_PlacedStop]] = {d: [] for d in range(1, expected_days + 1)}
        all_placed: list[_PlacedStop] = []
        used_global: set[str] = set()
        needs_replacement: list[tuple[int, int | None, int, bool, bool]] = []

        # Pass 1: Keep all strictly valid stops from the Gemini draft; record slots needing repair.
        for d in active_days:
            vd = trip_day_date(start_date, d)
            raw_win = list(windows.get(d, ())) if windows is not None else [(0, cutoff_mins)]
            day_win = _apply_fixed_event_margins(raw_win, fixed_by_day.get(d, ()), margin_mins=margin)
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
                # Check if original slot is already valid & within budget + travel buffers
                slot_ok = False
                if s_m >= 0 and e_m > s_m and e_m <= cutoff_mins and any(a <= s_m < e_m <= b for a, b in day_win):
                    if opening_hours_fit(place, s_m, e_m, visit_date=vd) is not False:
                        coords = _coordinates(place)
                        conflicts_existing = any(
                            not (e_m + _estimate_travel_mins(coords, ex.coords) <= ex.start_m
                                 or ex.end_m + _estimate_travel_mins(ex.coords, coords) <= s_m)
                            for ex in placed_by_day[d]
                        )
                        if not conflicts_existing:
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
                raw_win = list(windows.get(d, ())) if windows is not None else [(0, cutoff_mins)]
                day_win = _apply_fixed_event_margins(raw_win, fixed_by_day.get(d, ()), margin_mins=margin)
                slot = _find_slot_in_day(
                    rplace,
                    day_windows=day_win,
                    existing_stops=placed_by_day[d],
                    visit_date=vd,
                    desired_start=None,
                    duration_mins=_place_duration_mins(rplace),
                    min_start=0,
                    max_end=cutoff_mins,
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
            raw_win = list(windows.get(d, ())) if windows is not None else [(0, cutoff_mins)]
            day_win = _apply_fixed_event_margins(raw_win, fixed_by_day.get(d, ()), margin_mins=margin)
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
            raw_win = list(windows.get(d, ())) if windows is not None else [(0, cutoff_mins)]
            day_win = _apply_fixed_event_margins(raw_win, fixed_by_day.get(d, ()), margin_mins=margin)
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
) -> tuple[PlanningResponse | None, str | None]:
    """Independent deterministic catalog-based planner (also powers Stage D template realization).

    Returns (validated PlanningResponse, None) on success, or (None, specific_vietnamese_reason).
    """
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
        return None, f"Không còn khung giờ tham quan hợp lệ trước giờ kết thúc ngày ({format_end_clock(cutoff_mins)})."
    if not candidates:
        return None, "Chưa đủ địa điểm đã xác minh trong danh mục phù hợp với ngày và khung giờ của chuyến đi."
    missing_required_catalog = required - raw_by_id.keys()
    if missing_required_catalog:
        return None, "Một hoặc nhiều địa điểm bắt buộc không có sẵn hoặc bị loại trừ trong danh mục xác minh."

    fixed_by_day = _parse_fixed_event_boundaries_by_day(context.get("fixed_events"), start_date, expected_days)
    morning_floor, wants_sunrise = parse_morning_preferences(context.get("user_notes"))
    anchor_default = _coordinates(context.get("location_anchor"))

    # Two bounded attempts: attempt 1 with full off-site fixed-event margins; attempt 2 with relaxed 0m margins for tight windows.
    last_failure_reason = "Không thể xếp lịch trình hợp lệ thỏa mãn đồng thời khung giờ, giờ mở cửa và ngân sách."
    for margin_mins in (_DEFAULT_OFFSITE_BUFFER_MINS, 0):
        placed_by_day: dict[int, list[_PlacedStop]] = {d: [] for d in range(1, expected_days + 1)}
        all_placed: list[_PlacedStop] = []
        used_global: set[str] = set()

        # Step 1: Place all mandatory required stops first (most constrained days first)
        req_failed = False
        for rpid in sorted(required):
            rplace = raw_by_id[rpid]
            c_min, is_slb, is_food_flag = _place_cost_tuple(rplace, party_size=party_size, managed_accom_ids=managed_accom_ids)
            placed_req = False
            for d in active_days:
                vd = trip_day_date(start_date, d)
                raw_win = list(windows.get(d, ())) if windows is not None else [(0, cutoff_mins)]
                day_win = _apply_fixed_event_margins(raw_win, fixed_by_day.get(d, ()), margin_mins=margin_mins)
                slot = _find_slot_in_day(
                    rplace,
                    day_windows=day_win,
                    existing_stops=placed_by_day[d],
                    visit_date=vd,
                    desired_start=None,
                    duration_mins=_place_duration_mins(rplace),
                    min_start=0,
                    max_end=cutoff_mins,
                )
                if slot is None:
                    continue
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
                last_failure_reason = (
                    "Không thể xếp địa điểm bắt buộc vào khung giờ mở cửa, lịch di chuyển và ngân sách hiện tại. "
                    "Hãy kiểm tra lại giờ mở cửa, ngày đi hoặc ngân sách."
                )
                break
        if req_failed:
            continue

        # Step 2: Fill each active day's morning / lunch / afternoon (post-check-in) / evening sessions
        for active_idx, d in enumerate(active_days):
            vd = trip_day_date(start_date, d)
            raw_win = list(windows.get(d, ())) if windows is not None else [(0, cutoff_mins)]
            day_win = _apply_fixed_event_margins(raw_win, fixed_by_day.get(d, ()), margin_mins=margin_mins)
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
                    allow_lodging=(margin_mins == 0),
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
        if any(not placed_by_day[d] for d in active_days):
            last_failure_reason = (
                "Không đủ địa điểm mở cửa phù hợp với khung giờ và ngân sách cho tất cả các ngày tham quan. "
                "Hãy điều chỉnh giờ di chuyển, tăng ngân sách hoặc nới rộng sở thích."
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
        except (_PlanValidationError, KeyError, IndexError, AttributeError, TypeError, ValueError) as exc:
            last_failure_reason = (
                "Không thể xếp lịch trình hợp lệ thỏa mãn đồng thời khung giờ, giờ mở cửa và ngân sách còn lại."
            )
            logger.debug("Local catalog planner attempt (margin=%d) rejected by validator: %s", margin_mins, type(exc).__name__)
            continue

    return None, last_failure_reason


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
    )
    return resp, str(tmpl.get("template_id") or ""), err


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

    def _infer_infeasible_reason_code(reason_text: str | None) -> str:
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
        if "ngân sách" in low or "chi phí" in low:
            return "BUDGET_INSUFFICIENT"
        return "INFEASIBLE_MULTI_CONSTRAINT"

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
        raise HTTPException(outcome.http_status or 502, detail=outcome.http_detail) from None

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
        raise HTTPException(outcome.http_status or 502, detail=outcome.http_detail) from None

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
        )
        if repaired is not None:
            post_err = await post_validator(repaired) if post_validator is not None else None
            if post_err is None:
                logger.info(
                    "Hybrid planning recovered via Stage B (GEMINI_REPAIRED, reason=%s, repair_attempts=%d)",
                    fallback_reason,
                    repair_attempts,
                )
                return ReliablePlanResult(
                    response=repaired,
                    generation_source="GEMINI_REPAIRED",
                    diagnostics=_make_diag(
                        "GEMINI_REPAIRED",
                        fallback_reason=fallback_reason,
                        repair_attempts=repair_attempts,
                        validation_outcome="VALID",
                    ),
                )

    # Stage C: Independent deterministic catalog-based local planner (0 extra Gemini calls)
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
    )
    if local_resp is not None:
        post_err = await post_validator(local_resp) if post_validator is not None else None
        if post_err is None:
            logger.info(
                "Hybrid planning recovered via Stage C (LOCAL_PLANNER, reason=%s)",
                fallback_reason,
            )
            return ReliablePlanResult(
                response=local_resp,
                generation_source="LOCAL_PLANNER",
                diagnostics=_make_diag(
                    "LOCAL_PLANNER",
                    fallback_reason=fallback_reason,
                    repair_attempts=repair_attempts,
                    validation_outcome="VALID",
                ),
            )

    # Stage D: Curated destination skeleton template fallback (0 extra Gemini calls)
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
    )
    if tmpl_resp is not None:
        post_err = await post_validator(tmpl_resp) if post_validator is not None else None
        if post_err is None:
            logger.info(
                "Hybrid planning recovered via Stage D (CURATED_TEMPLATE=%s, reason=%s)",
                tmpl_id,
                fallback_reason,
            )
            return ReliablePlanResult(
                response=tmpl_resp,
                generation_source="CURATED_TEMPLATE",
                diagnostics=_make_diag(
                    "CURATED_TEMPLATE",
                    fallback_reason=fallback_reason,
                    repair_attempts=repair_attempts,
                    validation_outcome="VALID",
                    template_id=tmpl_id,
                ),
            )

    # All 4 stages exhausted -> genuine infeasibility (never claim success!)
    ab_ctx = context.get("activity_budget_vnd")
    logistics_budget_msg = (
        str(ab_ctx.get("budget_status_message") or "").strip()
        if isinstance(ab_ctx, Mapping) and ab_ctx.get("logistics_exceeds_budget")
        else ""
    )
    reason_vi = (
        logistics_budget_msg
        or local_err
        or tmpl_err
        or "Không thể tạo lịch trình hợp lệ phù hợp đồng thời với ngày đi, khung giờ di chuyển, giờ mở cửa và ngân sách hiện tại. Vui lòng điều chỉnh ngân sách hoặc thời gian chuyến đi."
    )
    inf_code = _infer_infeasible_reason_code(reason_vi)
    return ReliablePlanResult(
        response=PlanningResponse.model_validate({
            "status": "no_plan",
            "plan": None,
            "failure": {"reason": reason_vi[:500]},
        }),
        generation_source="NONE",
        diagnostics=_make_diag(
            "NONE",
            fallback_reason=fallback_reason,
            repair_attempts=repair_attempts,
            validation_outcome="INFEASIBLE",
            infeasible_reason_code=inf_code,
        ),
    )
