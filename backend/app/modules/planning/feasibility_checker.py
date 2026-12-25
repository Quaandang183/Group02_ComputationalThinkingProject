"""Validate schedules and propose safe check-in delay adjustments."""
from __future__ import annotations

import math
import re
from collections.abc import Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException
from app.modules.planning.budget_planner import CENT
from app.modules.planning.opening_hours_service import (
    evaluate_opening_hours,
    find_open_slot_for_day,
    format_hhmm,
    trip_day_date,
)
from app.modules.planning.place_cost_service import (
    build_budget_status_message,
    estimate_place_cost,
    format_vnd,
    to_decimal_money,
)
from app.modules.recommendation.reranker import can_repeat_across_days
from app.modules.tool_usage.maps_service import estimate_route, get_route, haversine_km

_LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
_SAME_LOCATION_KM = 0.1


_REPLACEMENT_SCOPE: ContextVar[tuple[int, int] | None] = ContextVar("tripwise_replacement_scope", default=None)


@contextmanager
def replacement_scope(day_number: int, stop_index: int):
    """Scope provider checks without changing the existing Backend callback signature."""
    token = _REPLACEMENT_SCOPE.set((day_number, stop_index))
    try:
        yield
    finally:
        _REPLACEMENT_SCOPE.reset(token)


@dataclass
class FeasibilityReport:
    feasible: bool
    verified: bool
    issues: list[str]
    warnings: list[str]
    estimated_cost: float
    route_distance_km: float
    route_duration_mins: int

    _stop_verified: dict[tuple[int, int], bool] = field(default_factory=dict)
    _route_verified: dict[tuple[int, int], bool] = field(default_factory=dict)
    _traffic_status: dict[tuple[int, int], str | None] = field(default_factory=dict)
    _scoped_issues: dict[str, set[tuple[int, int]]] = field(default_factory=dict)
    _stop_prices: dict[tuple[int, int], float] = field(default_factory=dict)
    _cost_complete: bool = False
    _activities_confirmed_free: bool = False

    def as_dict(self) -> dict[str, Any]:
        """Preserve the original public report shape."""
        return {
            "feasible": self.feasible, "verified": self.verified, "issues": self.issues,
            "warnings": self.warnings, "estimated_cost": self.estimated_cost,
            "route_distance_km": self.route_distance_km, "route_duration_mins": self.route_duration_mins,
        }

    def replacement_is_verified(self, day: int, index: int, old_ticket_price: Any, *, traffic: bool = False,
                                allow_unknown_old_price: bool = False) -> bool:
        """Require verified evidence for the changed stop, adjacent legs and budget impact.

        ``allow_unknown_old_price`` is for edits the user reviews before saving: when the old stop has no
        confirmed price there is nothing to compare, so a clearly priced new stop is enough. Known costs
        above the trip budget are already reported as issues and still reject the replacement.
        """
        target = (day, index)
        if not self._stop_verified.get(target):
            return False
        if not self.feasible and not self.issues:
            return False
        for issue in self.issues:
            slots = self._scoped_issues.get(issue)
            if not slots or target in slots:
                return False
        if any(not self._route_verified.get(key, True) for key in ((day, index), (day, index + 1))):
            return False
        if traffic and self._traffic_status.get(target) != "NORMAL":
            return False
        if self._cost_complete:
            return True
        old = _price(old_ticket_price)
        new_price = self._stop_prices.get(target)
        if new_price is None:
            return False
        return allow_unknown_old_price if old is None else new_price <= old


def _minutes(value: str) -> int:
    """Convert a local HH:MM clock to integer minutes."""
    if not isinstance(value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        raise ValueError("Time must use HH:MM")
    h, m = map(int,value.split(":")); return h*60+m


def _boundary(value: str) -> int:
    return 1440 if value == "24:00" else _minutes(value)


def activity_windows(raw: Any, expected_days: int) -> dict[int, list[tuple[int, int]]] | None:
    """Read local daytime windows computed after Backend travel and lodging blocks."""
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise ValueError("activity_windows must be a list")
    windows: dict[int, list[tuple[int, int]]] = {}
    for record in raw:
        if not isinstance(record, dict):
            raise ValueError("Invalid activity window")
        day = record.get("day_number")
        if type(day) is not int or not 1 <= day <= expected_days:
            raise ValueError("Invalid activity window day")
        start, end = _minutes(record.get("start_time")), _boundary(record.get("end_time"))
        if start >= end:
            raise ValueError("Activity windows cannot cross midnight")
        windows.setdefault(day, []).append((start, end))
    for ranges in windows.values():
        ranges.sort()
        if any(first[1] > second[0] for first, second in zip(ranges, ranges[1:])):
            raise ValueError("Activity windows cannot overlap")
    return windows


def window_contains(windows: Sequence[tuple[int, int]], start: str, end: str) -> bool:
    """Check that a daytime activity fits inside one free window."""
    a, b = _minutes(start), _minutes(end)
    return any(low <= a < b <= high for low, high in windows)


def _price(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) and result >= 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def _clock(minutes: int) -> str:
    if not 0 <= minutes < 1440: raise ValueError("Time exceeds local day")
    return f"{minutes//60:02d}:{minutes%60:02d}"


def _read(item: Any, key: str, default: Any = None) -> Any:
    return item.get(key,default) if isinstance(item,dict) else getattr(item,key,default)


def _coordinates(place: Any) -> tuple[float, float] | None:
    raw_lat = _read(place, "latitude")
    raw_lng = _read(place, "longitude")
    if raw_lat is None or raw_lng is None or isinstance(raw_lat, bool) or isinstance(raw_lng, bool):
        return None
    try:
        lat, lng = float(raw_lat), float(raw_lng)
        if not (math.isfinite(lat) and math.isfinite(lng) and -90 <= lat <= 90 and -180 <= lng <= 180):
            return None
        # Never treat Null Island (0, 0) as valid real-world trip coordinates.
        if lat == 0.0 and lng == 0.0:
            return None
        return lat, lng
    except (ValueError, TypeError):
        return None


def opening_hours_fit(place: Any, start: int, end: int, visit_date: date | None = None) -> bool | None:
    """Return True if open for full [start, end], False if closed/out-of-hours, None if unknown."""
    return evaluate_opening_hours(place, start, end, visit_date=visit_date).fits


def _parse_iso_local_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.astimezone(_LOCAL_TZ) if value.tzinfo is not None else value.replace(tzinfo=_LOCAL_TZ)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
            return dt.astimezone(_LOCAL_TZ) if dt.tzinfo is not None else dt.replace(tzinfo=_LOCAL_TZ)
        except ValueError:
            return None
    return None


def _norm_loc(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.strip().casefold().split())


def _fixed_event_endpoints(
    event: dict[str, Any],
    logistics: dict[str, Any] | None,
) -> tuple[tuple[float, float] | None, tuple[float, float] | None]:
    """Return (start_coords, end_coords) for a fixed event.

    Moving transport events use distinct departure (start) and arrival (end) coordinates.
    Meeting events NEVER assume departure coordinates unless explicitly supplied or
    meeting_location matches departure_location.
    """
    explicit_start = _coordinates({"latitude": event.get("start_latitude"), "longitude": event.get("start_longitude")})
    explicit_end = _coordinates({"latitude": event.get("end_latitude"), "longitude": event.get("end_longitude")})
    direct = _coordinates(event)
    if explicit_start is not None or explicit_end is not None:
        return explicit_start or direct, explicit_end or direct
    if direct is not None:
        return direct, direct
    if not isinstance(logistics, dict):
        return None, None

    ev_id = str(event.get("event_id") or "")
    if ev_id.startswith("logi:transport:"):
        tid = ev_id.split("logi:transport:", 1)[1]
        for leg in logistics.get("transportation") or ():
            if isinstance(leg, dict) and leg.get("transport_id") == tid:
                dep = _coordinates({"latitude": leg.get("departure_latitude"), "longitude": leg.get("departure_longitude")})
                arr = _coordinates({"latitude": leg.get("arrival_latitude"), "longitude": leg.get("arrival_longitude")})
                return dep, arr
    elif ev_id.startswith("logi:meeting:"):
        tid = ev_id.split("logi:meeting:", 1)[1]
        for leg in logistics.get("transportation") or ():
            if isinstance(leg, dict) and leg.get("transport_id") == tid:
                m_loc = _norm_loc(leg.get("meeting_location") or event.get("location_name"))
                d_loc = _norm_loc(leg.get("departure_location"))
                # Only inherit departure coords when meeting is confirmed at departure location.
                if not m_loc or (d_loc and m_loc == d_loc):
                    dep = _coordinates({"latitude": leg.get("departure_latitude"), "longitude": leg.get("departure_longitude")})
                    return dep, dep
                return None, None
    elif ev_id.startswith(("logi:checkin:", "logi:checkout:", "logi:luggage:")):
        aid = ev_id.split(":", 2)[2]
        for stay in logistics.get("accommodations") or ():
            if isinstance(stay, dict) and stay.get("accommodation_id") == aid:
                c = _coordinates(stay)
                return c, c
    return None, None


def _trip_fixed_event_nodes(
    raw_fixed_events: Any,
    logistics: Any,
    *,
    trip_start_date: date,
    days_count: int,
) -> list[dict[str, Any]]:
    """Build full-trip aware-datetime fixed-event nodes clipped to the trip range."""
    if not isinstance(raw_fixed_events, (list, tuple)) or not raw_fixed_events:
        return []
    trip_start = datetime.combine(trip_start_date, time.min, tzinfo=_LOCAL_TZ)
    trip_end = datetime.combine(trip_start_date + timedelta(days=days_count), time.min, tzinfo=_LOCAL_TZ)
    logi_dict = logistics if isinstance(logistics, dict) else None
    nodes: list[dict[str, Any]] = []
    for raw in raw_fixed_events:
        if not isinstance(raw, dict):
            continue
        s_dt = _parse_iso_local_dt(raw.get("start_at"))
        e_dt = _parse_iso_local_dt(raw.get("end_at"))
        if s_dt is None or e_dt is None or s_dt >= e_dt:
            continue
        if e_dt <= trip_start or s_dt >= trip_end:
            continue
        start_c, end_c = _fixed_event_endpoints(raw, logi_dict)
        buf_before = raw.get("buffer_before_mins", 0)
        buf_after = raw.get("buffer_after_mins", 0)
        nodes.append({
            "kind": "FIXED",
            "event_id": str(raw.get("event_id") or ""),
            "event_type": str(raw.get("event_type") or ""),
            "title": str(raw.get("title") or raw.get("event_type") or "Lịch cố định"),
            "location_name": raw.get("location_name"),
            "start_at": s_dt,
            "end_at": e_dt,
            "start_coords": start_c,
            "end_coords": end_c,
            "buffer_before_mins": int(buf_before) if isinstance(buf_before, int) and not isinstance(buf_before, bool) and buf_before > 0 else 0,
            "buffer_after_mins": int(buf_after) if isinstance(buf_after, int) and not isinstance(buf_after, bool) and buf_after > 0 else 0,
            "slot": None,
        })
    nodes.sort(key=lambda item: (item["start_at"], item["end_at"], item["event_id"]))
    return nodes


def _required_transition_gap(
    prev_node: dict[str, Any],
    next_node: dict[str, Any],
    req_travel: int,
) -> int:
    """Compute required transition minutes without double-counting inclusive buffers.

    Synchronized with the independent evaluator's buffer rules:
    - MEETING -> OUTBOUND_TRANSPORT / RETURN_TRANSPORT: MEETING itself is the pre-departure
      preparation/boarding window; required gap is solely the travel time between locations
      (0m if same hub, >0m if meeting point differs from departure hub).
    - OUTBOUND_TRANSPORT -> next event: outbound buffer_after_mins is the arrival deboarding &
      local transfer clearance; require max(req_travel, prev.buffer_after_mins) + next.buffer_before_mins.
    - All other transitions (including non-MEETING -> RETURN_TRANSPORT):
      require req_travel + prev.buffer_after_mins + next.buffer_before_mins.
    """
    p_type = prev_node.get("event_type") or ""
    n_type = next_node.get("event_type") or ""
    post_buf = max(0, int(prev_node.get("buffer_after_mins") or 0))
    pre_buf = max(0, int(next_node.get("buffer_before_mins") or 0))
    if p_type == "MEETING" and n_type in ("OUTBOUND_TRANSPORT", "RETURN_TRANSPORT"):
        return req_travel
    if p_type == "OUTBOUND_TRANSPORT":
        return max(req_travel, post_buf) + pre_buf
    return req_travel + post_buf + pre_buf


def _stay_night_dates(stay: dict[str, Any]) -> list[date] | None:
    """Return calendar night dates covered by a stay, or None when timestamps are absent."""
    ci_dt = _parse_iso_local_dt(stay.get("checkin_at"))
    co_dt = _parse_iso_local_dt(stay.get("checkout_at"))
    if ci_dt is None or co_dt is None or co_dt <= ci_dt:
        return None
    ci_date = ci_dt.date()
    co_date = co_dt.date()
    span = (co_date - ci_date).days
    if span <= 0:
        return [ci_date]
    return [ci_date + timedelta(days=i) for i in range(span)]


def _stay_known_capacity(stay: dict[str, Any]) -> tuple[int | None, int | None, int | None]:
    """Return (units, room_capacity, total_capacity) with None for unknown capacity data."""
    cap = stay.get("room_capacity")
    units = (
        stay.get("unit_count")
        if stay.get("pricing_mode") == "PER_WHOLE_UNIT_PER_NIGHT"
        else stay.get("room_count")
    )
    valid_cap = int(cap) if isinstance(cap, int) and not isinstance(cap, bool) and cap >= 1 else None
    valid_units = int(units) if isinstance(units, int) and not isinstance(units, bool) and units >= 1 else None
    if valid_cap is not None and valid_units is not None:
        return valid_units, valid_cap, valid_units * valid_cap
    return valid_units, valid_cap, None


def _applicable_trip_nights(
    logistics: dict[str, Any],
    *,
    start_date: date | None,
    days_count: int | None,
) -> list[date]:
    """Derive destination stay nights from trip dates and intercity transport boundaries."""
    if start_date is None or days_count is None or days_count < 2:
        return []
    if logistics.get("accommodation_required") is False:
        return []
    all_nights = [start_date + timedelta(days=i) for i in range(days_count - 1)]
    outbound_arr_dates: list[date] = []
    return_dep_dates: list[date] = []
    for leg in logistics.get("transportation") or ():
        if not isinstance(leg, dict) or leg.get("booking_status") == "CANCELLED":
            continue
        direction = str(leg.get("direction") or "").upper()
        if direction == "OUTBOUND":
            arr_dt = _parse_iso_local_dt(leg.get("arrival_at"))
            if arr_dt is not None:
                outbound_arr_dates.append(arr_dt.date())
        elif direction == "RETURN":
            dep_dt = _parse_iso_local_dt(leg.get("departure_at"))
            if dep_dt is not None:
                return_dep_dates.append(dep_dt.date())
    earliest_dest = max(outbound_arr_dates) if outbound_arr_dates else None
    latest_return = min(return_dep_dates) if return_dep_dates else None
    applicable: list[date] = []
    for night in all_nights:
        if earliest_dest is not None and night < earliest_dest:
            continue
        if latest_return is not None and night >= latest_return:
            continue
        applicable.append(night)
    return applicable


def evaluate_accommodation_nightly_capacity(
    logistics: Any,
    *,
    party_size: int,
    start_date: date | None = None,
    days_count: int | None = None,
) -> dict[str, Any]:
    """Validate accommodation guest capacity per applicable night without summing unrelated stays.

    Returns a structured dict with explicit status:
    - "NOT_APPLICABLE": no active accommodations.
    - "INSUFFICIENT": explicit per-stay over-occupancy or at least one applicable night (or single
      undated stay) is definitively below party_size.
    - "UNKNOWN": no definitively insufficient night, but missing capacity data or stay dates prevent
      verifying nightly coverage.
    - "SUFFICIENT": every applicable stay night has known combined capacity >= party_size.
    """
    result: dict[str, Any] = {
        "status": "NOT_APPLICABLE",
        "over_occupancy_issues": [],
        "coverage_warnings": [],
        "insufficient_nights": [],
        "unknown_nights": [],
        "has_insufficient_coverage": False,
        "has_unknown_capacity": False,
    }
    if not isinstance(logistics, dict):
        return result

    active_stays = [
        stay
        for stay in (logistics.get("accommodations") or ())
        if isinstance(stay, dict) and stay.get("booking_status") not in ("CANCELLED", "NOT_REQUIRED")
    ]
    if not active_stays:
        return result

    dated_by_night: dict[date, list[tuple[dict[str, Any], int | None]]] = {}
    undated_stays: list[tuple[dict[str, Any], int | None]] = []

    for stay in active_stays:
        units, cap, stay_cap = _stay_known_capacity(stay)
        raw_guests = stay.get("guest_count")
        stay_guests = (
            int(raw_guests)
            if isinstance(raw_guests, int) and not isinstance(raw_guests, bool) and raw_guests >= 1
            else party_size
        )
        stay_name = str(stay.get("name") or stay.get("accommodation_id") or "lưu trú")
        if stay_cap is not None and stay_cap < stay_guests:
            result["over_occupancy_issues"].append(
                f"Lưu trú '{stay_name}' ({units} phòng/căn × {cap} khách = tối đa {stay_cap} khách) "
                f"không đủ sức chứa cho {stay_guests} khách."
            )
        nights = _stay_night_dates(stay)
        if nights is None:
            undated_stays.append((stay, stay_cap))
        else:
            for night in nights:
                dated_by_night.setdefault(night, []).append((stay, stay_cap))

    undated_has_unknown = any(cap is None for _, cap in undated_stays)
    undated_known_sum = sum(cap for _, cap in undated_stays if cap is not None)

    if dated_by_night:
        nights_to_check = set(dated_by_night.keys())
        if not undated_stays:
            for trip_night in _applicable_trip_nights(logistics, start_date=start_date, days_count=days_count):
                nights_to_check.add(trip_night)
        for night in sorted(nights_to_check):
            entries = dated_by_night.get(night, [])
            known_cap = sum(cap for _, cap in entries if cap is not None)
            has_unk = any(cap is None for _, cap in entries)
            stay_names = [str(s.get("name") or s.get("accommodation_id") or "lưu trú") for s, _ in entries]
            if known_cap >= party_size:
                continue
            if has_unk:
                result["unknown_nights"].append({
                    "night": night.isoformat(),
                    "known_capacity": known_cap,
                    "required_guests": party_size,
                    "stays": stay_names,
                    "reason": "MISSING_CAPACITY_DATA",
                })
                result["has_unknown_capacity"] = True
                result["coverage_warnings"].append(
                    f"Đêm {night:%d/%m/%Y}: chưa rõ sức chứa lưu trú (UNKNOWN) cho {party_size} khách."
                )
            elif undated_stays:
                if not undated_has_unknown and (known_cap + undated_known_sum) < party_size:
                    result["insufficient_nights"].append({
                        "night": night.isoformat(),
                        "known_capacity": known_cap + undated_known_sum,
                        "required_guests": party_size,
                        "stays": stay_names,
                    })
                    result["has_insufficient_coverage"] = True
                    result["coverage_warnings"].append(
                        f"Đêm {night:%d/%m/%Y}: sức chứa lưu trú tối đa ({known_cap + undated_known_sum} khách) "
                        f"chưa đủ cho {party_size} khách; cần bổ sung phòng trước khi áp dụng chuyến đi."
                    )
                else:
                    result["unknown_nights"].append({
                        "night": night.isoformat(),
                        "known_capacity": known_cap,
                        "required_guests": party_size,
                        "stays": stay_names,
                        "reason": "UNDATED_STAY_ALIGNMENT_UNKNOWN",
                    })
                    result["has_unknown_capacity"] = True
                    result["coverage_warnings"].append(
                        f"Đêm {night:%d/%m/%Y}: chưa thể xác minh đủ sức chứa cho {party_size} khách "
                        "do có nơi lưu trú chưa có ngày nhận/trả phòng (UNKNOWN)."
                    )
            else:
                result["insufficient_nights"].append({
                    "night": night.isoformat(),
                    "known_capacity": known_cap,
                    "required_guests": party_size,
                    "stays": stay_names,
                })
                result["has_insufficient_coverage"] = True
                if entries:
                    result["coverage_warnings"].append(
                        f"Đêm {night:%d/%m/%Y}: sức chứa lưu trú hiện tại ({known_cap} khách) "
                        f"chưa đủ cho {party_size} khách; cần bổ sung phòng trước khi áp dụng chuyến đi."
                    )
                else:
                    result["coverage_warnings"].append(
                        f"Đêm {night:%d/%m/%Y}: chưa có lưu trú (0/{party_size} khách); "
                        "cần bổ sung phòng trước khi áp dụng chuyến đi."
                    )
    else:
        # Only undated stays exist: never sum capacity across unrelated undated stays.
        if len(undated_stays) == 1:
            stay, stay_cap = undated_stays[0]
            stay_name = str(stay.get("name") or stay.get("accommodation_id") or "lưu trú")
            if stay_cap is None:
                result["unknown_nights"].append({
                    "night": None,
                    "known_capacity": 0,
                    "required_guests": party_size,
                    "stays": [stay_name],
                    "reason": "MISSING_CAPACITY_DATA",
                })
                result["has_unknown_capacity"] = True
                result["coverage_warnings"].append(
                    f"Lưu trú '{stay_name}': chưa rõ sức chứa phòng/căn (UNKNOWN) cho {party_size} khách."
                )
            elif stay_cap < party_size:
                result["insufficient_nights"].append({
                    "night": None,
                    "known_capacity": stay_cap,
                    "required_guests": party_size,
                    "stays": [stay_name],
                })
                result["has_insufficient_coverage"] = True
                result["coverage_warnings"].append(
                    f"Sức chứa lưu trú hiện tại ({stay_cap} khách) chưa đủ cho {party_size} khách; "
                    "cần bổ sung phòng trước khi áp dụng chuyến đi."
                )
        else:
            stay_names = [str(s.get("name") or s.get("accommodation_id") or "lưu trú") for s, _ in undated_stays]
            if not undated_has_unknown and undated_known_sum < party_size:
                result["insufficient_nights"].append({
                    "night": None,
                    "known_capacity": undated_known_sum,
                    "required_guests": party_size,
                    "stays": stay_names,
                })
                result["has_insufficient_coverage"] = True
                result["coverage_warnings"].append(
                    f"Sức chứa lưu trú hiện tại ({undated_known_sum} khách) chưa đủ cho {party_size} khách; "
                    "cần bổ sung phòng trước khi áp dụng chuyến đi."
                )
            elif undated_has_unknown or any((cap is not None and cap < party_size) for _, cap in undated_stays):
                result["unknown_nights"].append({
                    "night": None,
                    "known_capacity": max((cap for _, cap in undated_stays if cap is not None), default=0),
                    "required_guests": party_size,
                    "stays": stay_names,
                    "reason": "MISSING_STAY_DATES_OR_CAPACITY",
                })
                result["has_unknown_capacity"] = True
                result["coverage_warnings"].append(
                    f"Chưa thể xác minh sức chứa lưu trú theo từng đêm cho {party_size} khách "
                    "vì thiếu ngày nhận/trả phòng hoặc thiếu dữ liệu sức chứa (UNKNOWN)."
                )

    if result["over_occupancy_issues"] or result["has_insufficient_coverage"]:
        result["status"] = "INSUFFICIENT"
    elif result["has_unknown_capacity"]:
        result["status"] = "UNKNOWN"
    else:
        result["status"] = "SUFFICIENT"
    return result


async def check_plan_feasibility(
    days: list[list[dict[str, Any]]], places_by_id: dict[str, Any], *,
    start_date: date, total_budget: float, party_size: int, forecasts: list[dict[str, Any]] | None = None,
    daily_start: str = "00:00", daily_end: str = "24:00",
    route_provider: Callable[..., Awaitable[dict[str, Any]]] = get_route,
    hard_constraints: dict[str, Any] | None = None,
) -> FeasibilityReport:
    """Check local activities; fixed overnight transport stays outside the activity list."""
    if isinstance(party_size, bool) or not isinstance(party_size, int) or party_size < 1:
        raise ValueError("party_size must be at least one")
    if not math.isfinite(total_budget) or total_budget < 0:
        raise ValueError("Invalid total budget")
    daily = (_minutes(daily_start), _boundary(daily_end))
    if daily[1] <= daily[0]:
        raise ValueError("daily_end must be later than daily_start")
    constraints = hard_constraints or {}
    windows = activity_windows(constraints.get("activity_windows"), len(days))
    if constraints.get("enforce_daily_cutoff"):
        from app.modules.planning.schedule_constraints import (
            DEFAULT_DAILY_ACTIVITY_END_MINS,
            apply_daily_scheduling_cutoff,
            resolve_daily_scheduling_cutoff,
        )

        explicit_client_win = bool(constraints.get("has_explicit_client_activity_windows"))
        cutoff_mins, _ = resolve_daily_scheduling_cutoff(
            constraints.get("user_notes"),
            default_end_mins=DEFAULT_DAILY_ACTIVITY_END_MINS,
        )
        if not explicit_client_win:
            if windows is not None:
                windows = apply_daily_scheduling_cutoff(
                    windows,
                    cutoff_mins=cutoff_mins,
                    preserve_explicit_client_windows=False,
                )
            elif daily[1] > cutoff_mins:
                if daily[0] < cutoff_mins:
                    daily = (daily[0], cutoff_mins)
                else:
                    # Cutoff eliminates the entire daily window — NEVER restore the old window.
                    windows = {day_idx: [] for day_idx in range(1, len(days) + 1)}
    forecast_map = {str(item.get("date")): item for item in forecasts or []}
    report = FeasibilityReport(True, True, [], [], 0, 0, 0, _cost_complete=True)
    route_cache = {}
    scope = _REPLACEMENT_SCOPE.get()
    skipped_routes = False

    def issue(message: str, *slots: tuple[int, int]) -> None:
        report.issues.append(message)
        if slots:
            report._scoped_issues.setdefault(message, set()).update(slots)

    first_visit: dict[Any, tuple[int, int]] = {}
    first_today: dict[tuple[int, Any], tuple[int, int]] = {}
    used = {stop.get("place_id") for day in days for stop in day}
    if set(constraints.get("required_place_ids", [])) - used:
        issue("Lịch trình thiếu địa điểm bắt buộc.")
    if used.intersection(constraints.get("excluded_place_ids", [])):
        issue("Lịch trình có địa điểm đã bị loại.")
    known_cost_dec = Decimal("0.00")
    uncertain_min_dec = Decimal("0.00")
    uncertain_max_dec = Decimal("0.00")
    food_known_dec = Decimal("0.00")
    food_uncertain_min_dec = Decimal("0.00")
    food_uncertain_max_dec = Decimal("0.00")
    food_has_strict_lb = False
    non_food_known_dec = Decimal("0.00")
    non_food_uncertain_min_dec = Decimal("0.00")
    non_food_uncertain_max_dec = Decimal("0.00")
    non_food_has_strict_lb = False
    has_lower_bound = False
    has_strict_lower_bound = False
    unknown_cost_count = 0
    seen_lodging_cost_ids: set[str] = set()
    managed_accom_ids = {str(x) for x in (constraints.get("managed_accommodation_place_ids") or ()) if x}
    raw_reserves = constraints.get("budget_reserves")
    if raw_reserves is not None:
        from app.modules.planning.logistics_service import is_food_place, normalize_budget_reserves
        norm_reserves = normalize_budget_reserves(raw_reserves)
    else:
        norm_reserves = None
        is_food_place = None
    logi_min_dec = to_decimal_money(constraints.get("logistics_min_cost")) or Decimal("0.00")
    logi_max_raw = constraints.get("logistics_max_cost")
    logi_max_dec = to_decimal_money(logi_max_raw) if logi_max_raw is not None else None
    logi_has_unknown = bool(constraints.get("logistics_has_unknown"))
    logi_has_lb = bool(constraints.get("logistics_has_lower_bound"))
    logi_has_strict_lb = bool(constraints.get("logistics_has_strict_lower_bound"))
    has_logistics_budget = bool(
        constraints.get("has_logistics_budget")
        or logi_min_dec > 0
        or logi_has_unknown
        or logi_has_lb
    )
    fixed_nodes_all = _trip_fixed_event_nodes(
        constraints.get("fixed_events"),
        constraints.get("logistics"),
        trip_start_date=start_date,
        days_count=len(days),
    )
    stop_nodes_all: list[dict[str, Any]] = []
    has_unverified_fixed_transition = False

    # R1.3 / R2: Nightly accommodation room capacity safety (never sum capacity across unrelated nights).
    # - Explicit over-occupancy on a stay (units * cap < stay.guest_count) is a hard feasibility issue.
    # - Incomplete DRAFT nightly coverage or UNKNOWN capacity emits warnings and keeps verified=False;
    #   apply_trip_plan rejects definitively insufficient nightly coverage before ACTIVE activation.
    raw_logistics = constraints.get("logistics")
    accom_capacity = evaluate_accommodation_nightly_capacity(
        raw_logistics,
        party_size=party_size,
        start_date=start_date,
        days_count=len(days),
    )
    for msg in accom_capacity["over_occupancy_issues"]:
        issue(msg)
    for warn_msg in accom_capacity["coverage_warnings"]:
        report.warnings.append(warn_msg)
    has_insufficient_accom_coverage = bool(
        accom_capacity["has_insufficient_coverage"] or accom_capacity["has_unknown_capacity"]
    )
    for n, stops in enumerate(days, 1):
        day = start_date + timedelta(days=n - 1)
        prefix = f"Ngày {day:%d/%m/%Y}"
        forecast = forecast_map.get(day.isoformat())
        probability = _price(forecast.get("rain_probability_percent")) if forecast and forecast.get("available") else None
        probability = probability if probability is not None and probability <= 100 else None
        for index, stop in enumerate(stops):
            slot = (n, index)
            report._stop_verified[slot] = False
            pid = stop.get("place_id")
            place = places_by_id.get(pid)
            name = _read(place, "name", pid)
            if place is not None:
                previous_visit = first_today.get((n, pid))
                if previous_visit is None and not can_repeat_across_days(place):
                    previous_visit = first_visit.get(pid)
                if previous_visit is not None:
                    first_day = start_date + timedelta(days=previous_visit[0] - 1)
                    issue(f"{name} bị xếp trùng vào ngày {first_day:%d/%m/%Y} và {day:%d/%m/%Y}.",
                          previous_visit, slot)
                first_today.setdefault((n, pid), slot)
                first_visit.setdefault(pid, slot)

            cost_est = estimate_place_cost(place, party_size=party_size) if place is not None else None
            stop_is_food = bool(is_food_place(place)) if is_food_place is not None else False
            cost_verified = False
            if place is not None and pid and str(pid) in managed_accom_ids:
                # Managed accommodation cost is already accounted for in logistics; never double-count.
                cost_verified = True
                report._stop_prices[slot] = 0.0
            elif place is None or cost_est is None:
                report._cost_complete = False
                unknown_cost_count += 1
                report.warnings.append(f"{prefix}: chưa xác minh giá vé tại {name}.")
            elif cost_est.is_lodging_rate:
                # Lodging room/unit rates belong to accommodation logistics; never multiply by party_size.
                report._cost_complete = False
                if not pid or pid not in seen_lodging_cost_ids:
                    if pid:
                        seen_lodging_cost_ids.add(str(pid))
                    unknown_cost_count += 1
                    report.warnings.append(
                        f"{prefix}: {name} tính giá theo phòng/nguyên căn mỗi đêm; cần cấu hình ở mục lưu trú để tránh tính sai theo đầu người."
                    )
            elif cost_est.is_unknown:
                report._cost_complete = False
                unknown_cost_count += 1
                if cost_est.pricing_model in ("per_glass", "per_item", "unknown_unit"):
                    report.warnings.append(f"{prefix}: {name} ({cost_est.summary_vi}).")
                else:
                    report.warnings.append(f"{prefix}: chưa xác minh giá tại {name}.")
            elif cost_est.is_lower_bound:
                report._cost_complete = False
                has_lower_bound = True
                if cost_est.operator == ">":
                    has_strict_lower_bound = True
                    if stop_is_food:
                        food_has_strict_lb = True
                    else:
                        non_food_has_strict_lb = True
                if cost_est.min_total is not None:
                    uncertain_min_dec += cost_est.min_total
                    if stop_is_food:
                        food_uncertain_min_dec += cost_est.min_total
                    else:
                        non_food_uncertain_min_dec += cost_est.min_total
                report.warnings.append(f"{prefix}: chi phí tại {name} là giá cận dưới ({cost_est.summary_vi}).")
            elif cost_est.is_range:
                report._cost_complete = False
                if cost_est.min_total is not None:
                    uncertain_min_dec += cost_est.min_total
                    if stop_is_food:
                        food_uncertain_min_dec += cost_est.min_total
                    else:
                        non_food_uncertain_min_dec += cost_est.min_total
                if cost_est.max_total is not None:
                    uncertain_max_dec += cost_est.max_total
                    if stop_is_food:
                        food_uncertain_max_dec += cost_est.max_total
                    else:
                        non_food_uncertain_max_dec += cost_est.max_total
                report.warnings.append(f"{prefix}: chi phí tại {name} ước tính theo khoảng ({cost_est.summary_vi}).")
            elif cost_est.known_exact is not None:
                cost_verified = True
                if cost_est.unit_price_min is not None:
                    report._stop_prices[slot] = float(cost_est.unit_price_min)
                known_cost_dec += cost_est.known_exact
                if stop_is_food:
                    food_known_dec += cost_est.known_exact
                else:
                    non_food_known_dec += cost_est.known_exact
                if cost_est.pricing_model == "estimated_per_person":
                    report.warnings.append(f"{prefix}: chi phí tại {name} là mức ước tính theo đầu người ({cost_est.summary_vi}).")

            if place is None:
                issue(f"{prefix}: không tìm thấy điểm {name} trong catalog.", slot)
            else:
                try:
                    start, end = _minutes(stop.get("start_time")), _minutes(stop.get("end_time"))
                except ValueError:
                    issue(f"{prefix}: giờ tham quan tại {name} không hợp lệ.", slot)
                else:
                    bounds = windows.get(n, ()) if windows is not None else (daily,)
                    if not any(a <= start < end <= b for a, b in bounds):
                        issue(f"{prefix}: {name} nằm ngoài khung giờ hoạt động.", slot)
                    avg_dur = _read(place, "avg_duration_mins")
                    if isinstance(avg_dur, int) and not isinstance(avg_dur, bool) and avg_dur >= 30:
                        min_reasonable = max(15, avg_dur // 3)
                        if 0 < (end - start) < min_reasonable:
                            report.warnings.append(
                                f"{prefix}: thời lượng tham quan tại {name} ({end - start} phút) ngắn hơn nhiều so với mức gợi ý ({avg_dur} phút)."
                            )
                    hours_eval = evaluate_opening_hours(place, start, end, visit_date=day)
                    hours = hours_eval.fits
                    if hours is False:
                        detail = f" ({hours_eval.reason})" if hours_eval.reason else ""
                        issue(f"{prefix}: {name} nằm ngoài giờ mở cửa{detail}", slot)
                        alt_slot = find_open_slot_for_day(place, end - start, bounds, visit_date=day)
                        if alt_slot is not None:
                            report.warnings.append(
                                f"{prefix}: gợi ý khung giờ khác cho {name}: {format_hhmm(alt_slot[0])}–{format_hhmm(alt_slot[1])}."
                            )
                    elif hours is None:
                        report.warnings.append(
                            f"{prefix}: chưa xác minh giờ mở cửa tại {name}"
                            + (f" ({hours_eval.reason})" if hours_eval.reason else ".")
                        )
                    status = _read(place, "verification_status")
                    if status is not None and status != "verified":
                        issue(f"{prefix}: địa điểm {name} chưa được xác minh.", slot)
                    raw_indoor = _read(place, "is_indoor")
                    indoor = raw_indoor is True
                    outdoor = raw_indoor is False
                    weather_unknown = raw_indoor is None
                    if constraints.get("must_be_indoor") and not indoor:
                        issue(f"{prefix}: {name} không đáp ứng yêu cầu trong nhà.", slot)
                    accessibility = bool(constraints.get("accessibility_notes"))
                    if accessibility:
                        report.warnings.append(f"{prefix}: cần kiểm tra khả năng tiếp cận tại {name}.")
                    # A new rain forecast for an untouched stop must not block editing a different day.
                    same_visit = (n, pid, stop.get("start_time"), stop.get("end_time")) in constraints.get("unchanged_visits", ())
                    if outdoor:
                        if probability is None:
                            report.warnings.append(f"{prefix}: chưa có dự báo mưa để kiểm tra hoạt động ngoài trời.")
                        elif probability >= 70:
                            msg = f"{prefix}: khả năng mưa cao tại điểm ngoài trời {name}."
                            if constraints.get("weather_conflicts_are_warnings") or same_visit:
                                report.warnings.append(msg)
                            else:
                                issue(msg, slot)
                    elif weather_unknown:
                        if probability is None:
                            report.warnings.append(
                                f"{prefix}: chưa rõ không gian trong nhà/ngoài trời và chưa có dự báo mưa tại {name}."
                            )
                        elif probability >= 70:
                            msg = f"{prefix}: khả năng mưa cao ({probability}%) và {name} chưa xác định không gian trong nhà hay ngoài trời."
                            if constraints.get("weather_conflicts_are_warnings") or same_visit:
                                report.warnings.append(msg)
                            else:
                                issue(msg, slot)
                    weather_verified = indoor or (outdoor and probability is not None and probability < 70)
                    report._stop_verified[slot] = (
                        hours is True and cost_verified and not accessibility
                        and status == "verified" and weather_verified
                    )

            if not index:
                continue
            previous = stops[index - 1]
            adjacent = ((n, index - 1), slot)
            try:
                prev_end_m = _minutes(previous.get("end_time"))
                curr_start_m = _minutes(stop.get("start_time"))
                gap = curr_start_m - prev_end_m
            except ValueError:
                continue
            # The pair index identifies the leg entering the current stop.
            if gap < 0:
                issue(f"{prefix}, chặng {index}: hai hoạt động trùng giờ.", *adjacent)
            # R1.1: Skip direct stop-to-stop travel when a fixed event intervenes between them
            # so travel is evaluated via prev_stop -> fixed_event -> curr_stop without double-counting.
            day_origin = datetime.combine(day, time.min, tzinfo=_LOCAL_TZ)
            prev_end_dt = day_origin + timedelta(minutes=prev_end_m)
            curr_start_dt = day_origin + timedelta(minutes=curr_start_m)
            has_intervening_fixed = any(
                prev_end_dt <= fn["start_at"] and fn["end_at"] <= curr_start_dt
                for fn in fixed_nodes_all
            )
            if has_intervening_fixed:
                continue
            report._route_verified[slot] = False
            if scope is not None and scope not in adjacent:
                skipped_routes = True
                continue
            a, b = _coordinates(places_by_id.get(previous.get("place_id"))), _coordinates(place)
            label = f"{prefix}, chặng {index}"
            if a is None or b is None:
                report.warnings.append(f"{label}: thiếu tọa độ để xác minh thời gian đi.")
                continue
            if (a, b) not in route_cache:
                try:
                    route = await route_provider(a, b, "driving")
                    if _price(route.get("distance_km")) is None or _price(route.get("duration_mins")) is None:
                        raise ValueError("Missing route measurements")
                except (HTTPException, httpx.RequestError, TimeoutError, ValueError, TypeError, AttributeError):
                    route = estimate_route(a, b)
                route_cache[a, b] = route
            route = route_cache[a, b]
            travel = math.ceil(float(route["duration_mins"]))
            report.route_duration_mins += travel
            report.route_distance_km += float(route["distance_km"])
            route_verified = route.get("verified") is True
            report._route_verified[slot] = route_verified
            report._traffic_status[slot] = route.get("traffic_status") if route_verified else None
            if not route_verified:
                report.warnings.append(f"{label}: thời gian đi chỉ là ước tính, chưa xác minh.")
            if 0 <= gap < travel:
                msg = f"{label}: không đủ thời gian di chuyển giữa hai điểm."
                if route_verified:
                    issue(msg, *adjacent)
                else:
                    report.warnings.append(msg)
            if route_verified and route.get("traffic_status") == "HEAVY":
                report.warnings.append(f"{label}: tuyến đường đang có độ trễ do ùn tắc.")

        # Collect aware stop nodes for full-trip fixed-event transition checks.
        day_origin = datetime.combine(day, time.min, tzinfo=_LOCAL_TZ)
        day_stop_nodes: list[dict[str, Any]] = []
        for idx, st in enumerate(stops):
            try:
                st_s, st_e = _minutes(st.get("start_time")), _minutes(st.get("end_time"))
            except ValueError:
                continue
            pl = places_by_id.get(st.get("place_id"))
            pl_coords = _coordinates(pl)
            node = {
                "kind": "STOP",
                "event_id": f"stop:{n}:{idx}",
                "event_type": "SIGHTSEEING_ACTIVITY",
                "title": str(_read(pl, "name", st.get("place_id"))),
                "location_name": str(_read(pl, "name", st.get("place_id"))),
                "start_at": day_origin + timedelta(minutes=st_s),
                "end_at": day_origin + timedelta(minutes=st_e),
                "start_coords": pl_coords,
                "end_coords": pl_coords,
                "buffer_before_mins": 0,
                "buffer_after_mins": 0,
                "slot": (n, idx),
            }
            stop_nodes_all.append(node)
            day_stop_nodes.append(node)

        # R1.3 / BUG-05 advisory: evaluate post-check-in coverage strictly against ACTUAL available
        # activity windows on day `n` (intersected with daily cutoff and minus fixed events/returns),
        # never an unconditional check-in-to-22:00 span.
        if day_stop_nodes and fixed_nodes_all:
            day_checkins = [
                fn for fn in fixed_nodes_all
                if fn["event_type"] == "HOTEL_CHECKIN" and fn["end_at"].date() == day
            ]
            if day_checkins:
                from app.modules.planning.schedule_constraints import (
                    DEFAULT_DAILY_ACTIVITY_END_MINS,
                    resolve_daily_scheduling_cutoff,
                )

                ci_end_dt = max(fn["end_at"] for fn in day_checkins)
                ci_end_mins = int((ci_end_dt - day_origin).total_seconds() // 60)
                explicit_client_win = bool(constraints.get("has_explicit_client_activity_windows"))
                cutoff_mins, _ = resolve_daily_scheduling_cutoff(
                    constraints.get("user_notes"),
                    default_end_mins=DEFAULT_DAILY_ACTIVITY_END_MINS,
                )
                effective_cap = daily[1] if explicit_client_win else min(daily[1], cutoff_mins)

                base_bounds = list(windows.get(n, ())) if windows is not None else [daily]
                post_ci_free: list[tuple[int, int]] = []
                for w_start, w_end in base_bounds:
                    seg_s = max(w_start, ci_end_mins)
                    seg_e = min(w_end, effective_cap)
                    if seg_s < seg_e:
                        post_ci_free.append((seg_s, seg_e))

                # Subtract any fixed event on day `n` after check-in (e.g., return transport,
                # meeting, transfer, personal block, checkout) from candidate free intervals.
                day_end_dt = day_origin + timedelta(days=1)
                post_blocks: list[tuple[int, int]] = []
                for fn in fixed_nodes_all:
                    blk_s = max(fn["start_at"] - timedelta(minutes=int(fn.get("buffer_before_mins") or 0)), day_origin)
                    blk_e = min(fn["end_at"] + timedelta(minutes=int(fn.get("buffer_after_mins") or 0)), day_end_dt)
                    if blk_s >= blk_e:
                        continue
                    b_s = int((blk_s - day_origin).total_seconds() // 60)
                    b_e = min(1440, math.ceil((blk_e - day_origin).total_seconds() / 60))
                    if b_e > ci_end_mins:
                        post_blocks.append((max(b_s, ci_end_mins), b_e))
                    if fn["event_type"] == "RETURN_TRANSPORT" and fn["start_at"].date() == day:
                        post_blocks.append((max(b_s, ci_end_mins), 1440))

                for b_s, b_e in sorted(post_blocks):
                    updated: list[tuple[int, int]] = []
                    for f_s, f_e in post_ci_free:
                        if b_e <= f_s or b_s >= f_e:
                            updated.append((f_s, f_e))
                        else:
                            if f_s < b_s:
                                updated.append((f_s, b_s))
                            if b_e < f_e:
                                updated.append((b_e, f_e))
                    post_ci_free = updated

                usable_post_ci = [(a, b) for a, b in post_ci_free if (b - a) >= 60]
                usable_free_mins = sum(b - a for a, b in usable_post_ci)
                has_post_ci_stop = any(sn["start_at"] >= ci_end_dt for sn in day_stop_nodes)
                if usable_free_mins >= 180 and not has_post_ci_stop:
                    win_label = ", ".join(f"{format_hhmm(a)}–{format_hhmm(b)}" for a, b in usable_post_ci)
                    report.warnings.append(
                        f"{prefix}: hiện chưa có hoạt động nào sau giờ nhận phòng (khung giờ rảnh khả dụng: {win_label}); "
                        "bạn có thể bổ sung điểm tham quan chiều, bữa tối hoặc hoạt động buổi tối."
                    )

    # R1.1: Full-trip chronological fixed-event transition validation
    # Covers FIXED->FIXED, FIXED->STOP, STOP->FIXED, fixed-event-only timelines, and overnight boundaries.
    if fixed_nodes_all:
        merged_nodes = sorted(
            [*fixed_nodes_all, *stop_nodes_all],
            key=lambda item: (item["start_at"], item["end_at"], 0 if item["kind"] == "FIXED" else 1),
        )
        for prev_node, next_node in zip(merged_nodes, merged_nodes[1:]):
            if prev_node["kind"] == "STOP" and next_node["kind"] == "STOP":
                continue
            stop_slot = next_node["slot"] if next_node["kind"] == "STOP" else prev_node["slot"]
            if scope is not None and stop_slot != scope:
                continue
            route_key: tuple[int, int] | None = None
            if prev_node["kind"] == "FIXED" and next_node["kind"] == "STOP" and next_node["slot"] is not None:
                route_key = next_node["slot"]
            elif prev_node["kind"] == "STOP" and next_node["kind"] == "FIXED" and prev_node["slot"] is not None:
                p_slot = prev_node["slot"]
                route_key = (p_slot[0], p_slot[1] + 1)

            gap = int(round((next_node["start_at"] - prev_node["end_at"]).total_seconds() / 60.0))
            if gap < 0:
                continue
            # Ignore long overnight sleep gaps across calendar days (>= 3 hours).
            if prev_node["end_at"].date() != next_node["start_at"].date() and gap >= 180:
                continue
            ev_prefix = f"Ngày {next_node['start_at']:%d/%m/%Y}"
            a_coords = prev_node["end_coords"]
            b_coords = next_node["start_coords"]

            if a_coords is None or b_coords is None:
                # Same-hub MEETING -> TRANSPORT is valid without coords ONLY when location names match explicitly.
                if (
                    prev_node["event_type"] == "MEETING"
                    and next_node["event_type"] in ("OUTBOUND_TRANSPORT", "RETURN_TRANSPORT")
                    and _norm_loc(prev_node.get("location_name"))
                    and _norm_loc(prev_node.get("location_name")) == _norm_loc(next_node.get("location_name"))
                ):
                    continue
                has_unverified_fixed_transition = True
                stop_coords_missing = (
                    (next_node["kind"] == "STOP" and b_coords is None)
                    or (prev_node["kind"] == "STOP" and a_coords is None)
                )
                # Always mark trip-level report.verified=False when fixed-transition coords are missing.
                # Also mark stop/route verification False whenever the stop itself lacks coordinates
                # or the transition gap is tight (<30m, e.g. 0m C05 Case 3), while preserving BE02/BE05.3/BE06.2
                # Smart Notice replacements when only optional fixed-event GPS is omitted with a >=30m gap.
                if stop_coords_missing or gap < 30:
                    if route_key is not None:
                        report._route_verified[route_key] = False
                    if stop_slot is not None:
                        report._stop_verified[stop_slot] = False
                if gap == 0:
                    report.warnings.append(
                        f"{ev_prefix}: chưa đủ tọa độ để xác minh thời gian di chuyển (khoảng cách 0 phút) "
                        f"giữa '{prev_node['title']}' và '{next_node['title']}'."
                    )
                else:
                    report.warnings.append(
                        f"{ev_prefix}: chưa đủ tọa độ để xác minh thời gian di chuyển (khoảng cách {gap} phút) "
                        f"giữa '{prev_node['title']}' và '{next_node['title']}'."
                    )
                continue

            dist_km = haversine_km(a_coords, b_coords)
            if dist_km <= _SAME_LOCATION_KM:
                req_travel = 0
                f_route_verified = True
                if route_key is not None:
                    report._route_verified[route_key] = report._route_verified.get(route_key, True)
            else:
                if (a_coords, b_coords) not in route_cache:
                    try:
                        f_route = await route_provider(a_coords, b_coords, "driving")
                        if _price(f_route.get("distance_km")) is None or _price(f_route.get("duration_mins")) is None:
                            raise ValueError("Missing route measurements")
                    except (HTTPException, httpx.RequestError, TimeoutError, ValueError, TypeError, AttributeError):
                        f_route = estimate_route(a_coords, b_coords)
                    route_cache[a_coords, b_coords] = f_route
                f_route = route_cache[a_coords, b_coords]
                req_travel = max(1, math.ceil(float(f_route["duration_mins"])))
                f_route_verified = f_route.get("verified") is True
                report.route_duration_mins += req_travel
                report.route_distance_km += float(f_route["distance_km"])
                if route_key is not None:
                    report._route_verified[route_key] = report._route_verified.get(route_key, True) and f_route_verified
                if not f_route_verified:
                    has_unverified_fixed_transition = True
                    if stop_slot is not None:
                        report._stop_verified[stop_slot] = False
                    report.warnings.append(
                        f"{ev_prefix}: thời gian di chuyển giữa '{prev_node['title']}' và '{next_node['title']}' "
                        "chỉ là ước tính, chưa xác minh."
                    )

            req_gap = _required_transition_gap(prev_node, next_node, req_travel)
            if gap < req_gap:
                slots_arg = (stop_slot,) if stop_slot is not None else ()
                issue(
                    f"{ev_prefix}: không đủ thời gian di chuyển ({gap} phút < {req_gap} phút) "
                    f"giữa '{prev_node['title']}' và '{next_node['title']}'.",
                    *slots_arg,
                )
    report.estimated_cost = float(known_cost_dec.quantize(CENT, rounding=ROUND_HALF_UP))
    # Capture activity certainty before folding in uncertain transport and room prices.
    if norm_reserves is not None:
        meals_res_dec = Decimal(norm_reserves["meals_vnd"])
        local_res_dec = Decimal(norm_reserves["local_transport_vnd"])
        cont_res_dec = Decimal(norm_reserves["contingency_vnd"])
        meals_inc_food = bool(norm_reserves["meals_includes_itinerary_food"])
        food_min_dec = food_known_dec + food_uncertain_min_dec
        report._activities_confirmed_free = (
            report._cost_complete
            and non_food_known_dec == 0
            and ((food_min_dec <= meals_res_dec) if meals_inc_food else food_min_dec == 0)
        )
    else:
        report._activities_confirmed_free = report._cost_complete and known_cost_dec == 0
    total_budget_dec = to_decimal_money(total_budget) or Decimal("0.00")
    logi_uncertain_min_dec = Decimal("0.00")
    logi_uncertain_max_dec = Decimal("0.00")
    if has_logistics_budget:
        if logi_has_unknown:
            unknown_cost_count += 1
            report._cost_complete = False
        if logi_has_lb:
            has_lower_bound = True
            report._cost_complete = False
        if logi_has_strict_lb:
            has_strict_lower_bound = True
        if logi_max_dec is not None and logi_max_dec > logi_min_dec:
            logi_uncertain_min_dec += logi_min_dec
            logi_uncertain_max_dec += logi_max_dec
        elif logi_min_dec > 0:
            logi_uncertain_min_dec += logi_min_dec
            if not logi_has_unknown and not logi_has_lb:
                logi_uncertain_max_dec += logi_min_dec

    if norm_reserves is not None:
        meals_res_dec = Decimal(norm_reserves["meals_vnd"])
        local_res_dec = Decimal(norm_reserves["local_transport_vnd"])
        cont_res_dec = Decimal(norm_reserves["contingency_vnd"])
        meals_inc_food = bool(norm_reserves["meals_includes_itinerary_food"])
        food_min_dec = food_known_dec + food_uncertain_min_dec
        food_max_dec = food_known_dec + food_uncertain_max_dec
        if meals_inc_food:
            eff_food_known_dec = max(meals_res_dec, food_known_dec)
            eff_food_min_dec = max(meals_res_dec, food_min_dec)
            eff_food_max_dec = max(meals_res_dec, food_max_dec)
            eff_strict_lb = non_food_has_strict_lb or logi_has_strict_lb or (food_has_strict_lb and food_min_dec >= meals_res_dec)
        else:
            eff_food_known_dec = meals_res_dec + food_known_dec
            eff_food_min_dec = meals_res_dec + food_min_dec
            eff_food_max_dec = meals_res_dec + food_max_dec
            eff_strict_lb = has_strict_lower_bound
        base_known_dec = (non_food_known_dec + eff_food_known_dec + local_res_dec + cont_res_dec).quantize(
            CENT, rounding=ROUND_HALF_UP
        )
        min_floor_dec = (
            non_food_known_dec + non_food_uncertain_min_dec + eff_food_min_dec + local_res_dec + cont_res_dec + logi_uncertain_min_dec
        ).quantize(CENT, rounding=ROUND_HALF_UP)
        max_ceiling_dec: Decimal | None = (
            None
            if (has_lower_bound or unknown_cost_count > 0)
            else (
                non_food_known_dec + non_food_uncertain_max_dec + eff_food_max_dec + local_res_dec + cont_res_dec + logi_uncertain_max_dec
            ).quantize(CENT, rounding=ROUND_HALF_UP)
        )
        msg_known_dec = base_known_dec
        msg_unc_min = max(Decimal("0.00"), (min_floor_dec - base_known_dec).quantize(CENT, rounding=ROUND_HALF_UP))
        msg_unc_max = (
            None
            if max_ceiling_dec is None
            else max(Decimal("0.00"), (max_ceiling_dec - base_known_dec).quantize(CENT, rounding=ROUND_HALF_UP))
        )
        strict_lb_for_check = eff_strict_lb
    else:
        uncertain_min_dec += logi_uncertain_min_dec
        uncertain_max_dec += logi_uncertain_max_dec
        min_floor_dec = (known_cost_dec + uncertain_min_dec).quantize(CENT, rounding=ROUND_HALF_UP)
        max_ceiling_dec = (
            None
            if (has_lower_bound or unknown_cost_count > 0)
            else (known_cost_dec + uncertain_max_dec).quantize(CENT, rounding=ROUND_HALF_UP)
        )
        msg_known_dec = known_cost_dec
        msg_unc_min = uncertain_min_dec
        msg_unc_max = None if (has_lower_bound or unknown_cost_count > 0) else uncertain_max_dec
        strict_lb_for_check = has_strict_lower_bound

    if max_ceiling_dec is not None and total_budget_dec > 0 and max_ceiling_dec > total_budget_dec:
        report._cost_complete = False
    strict_over = total_budget_dec > 0 and (
        min_floor_dec > total_budget_dec or (strict_lb_for_check and min_floor_dec >= total_budget_dec)
    )
    if strict_over or (total_budget_dec == 0 and min_floor_dec > 0):
        status_msg, _ = build_budget_status_message(
            total_budget=total_budget_dec,
            known_total=msg_known_dec,
            unknown_count=unknown_cost_count,
            uncertain_min_extra=msg_unc_min,
            uncertain_max_extra=msg_unc_max,
            has_lower_bound=has_lower_bound,
            has_strict_lower_bound=strict_lb_for_check,
        )
        issue(status_msg if total_budget_dec > 0 else f"Tổng chi phí dự kiến tối thiểu ({format_vnd(min_floor_dec)}) vượt ngân sách chuyến đi (0đ).")
    elif unknown_cost_count > 0 or has_lower_bound or (max_ceiling_dec is not None and max_ceiling_dec > min_floor_dec):
        status_msg, _ = build_budget_status_message(
            total_budget=total_budget_dec,
            known_total=msg_known_dec,
            unknown_count=unknown_cost_count,
            uncertain_min_extra=msg_unc_min,
            uncertain_max_extra=msg_unc_max,
            has_lower_bound=has_lower_bound,
            has_strict_lower_bound=strict_lb_for_check,
        )
        report.warnings.append(status_msg)
    if skipped_routes:
        report.warnings.append("Chỉ kiểm tra các chặng liền kề điểm thay thế; các chặng khác chưa xác minh lại.")
    if norm_reserves is not None:
        report.warnings.append("Ước tính đã tính kèm phương tiện/lưu trú, khoản dự trù ngân sách (ăn uống, di chuyển nội thành, dự phòng) và các điểm tham quan đã xác định.")
    elif has_logistics_budget:
        report.warnings.append("Ước tính đã tính kèm phương tiện/lưu trú và các điểm tham quan có giá xác định; chi phí ăn uống và khoản chưa rõ giá có thể phát sinh thêm.")
    else:
        report.warnings.append("Ước tính chỉ gồm chi phí điểm tham quan đã biết, chưa gồm phương tiện và lưu trú.")
    report.feasible = not report.issues
    report.verified = (
        bool(report._stop_verified) and all(report._stop_verified.values())
        and all(report._route_verified.values())
        and not has_unverified_fixed_transition
        and not has_insufficient_accom_coverage
    )
    report.issues = list(dict.fromkeys(report.issues))
    report.warnings = list(dict.fromkeys(report.warnings))
    report.route_distance_km = round(report.route_distance_km, 2)
    return report


def propose_delayed_schedule(rows: list[Any], item_id: str, actual_minutes: int,
        places_by_id: dict[str,Any], protected_ids: set[str] | None=None,
        daily_end: str="24:00", *, daily_start: str = "00:00",
        windows_by_day: dict[int, list[tuple[int, int]]] | None = None,
        start_date: date | None = None) -> tuple[list[dict[str,Any]], list[str]]:
    """Shift only the current and following pending stops on the same day.

    The proposal preserves visit duration and existing travel gaps. Return no updates
    if a stop was already visited, if the day overflows, or known hours conflict.
    """
    protected=protected_ids or set()
    ordered=sorted(rows,key=lambda x:(_read(x,"day_number"),_read(x,"order_index")))
    target=next((x for x in ordered if _read(x,"id")==item_id),None)
    if target is None: raise ValueError("Unknown itinerary item")
    delta=max(0,actual_minutes-_minutes(_read(target,"start_time")))
    if not delta: return [],[]
    day=_read(target,"day_number"); order=_read(target,"order_index")
    visit_day = trip_day_date(start_date, day)
    daily_bounds = (_minutes(daily_start), _boundary(daily_end))
    if daily_bounds[0] >= daily_bounds[1]:
        raise ValueError("Invalid daily activity bounds")
    bounds = windows_by_day.get(day, ()) if windows_by_day is not None else (daily_bounds,)
    updates=[]; warnings=[]
    for row in ordered:
        if _read(row,"day_number")!=day or _read(row,"order_index")<order: continue
        row_id=_read(row,"id")
        if row_id in protected or _read(row,"status","PENDING") not in {"PENDING",None}:
            return [],["Không dời lịch vì điểm hiện tại hoặc điểm phía sau đã được check-in/xử lý."]
        old_start, old_end = _minutes(_read(row, "start_time")), _minutes(_read(row, "end_time"))
        start, end = old_start + delta, old_end + delta
        if end >= 1440 or not any(low <= old_start < old_end <= high and low <= start < end <= high
                                  for low, high in bounds):
            return [], ["Không thể dời lịch: hoạt động vượt khung rảnh hoặc giờ kết thúc của ngày."]
        fit=opening_hours_fit(places_by_id.get(_read(row,"place_id")),start,end,visit_date=visit_day)
        if fit is False: return [],["Không dời lịch vì vượt giờ mở cửa của một điểm đến."]
        if fit is None: warnings.append("Một điểm đến chưa có giờ mở cửa xác minh.")
        updates.append({"item_id":row_id,"start_time":_clock(start),"end_time":_clock(end)})
    return updates,list(dict.fromkeys(warnings))
