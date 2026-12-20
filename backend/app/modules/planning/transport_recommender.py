"""Deterministic intercity transport recommendation from catalog reference files (BE05.3).

Sources:
- Primary: ``backend/app/database/raw_data/transport_reference.json``
- Secondary (intercity_bus ONLY): ``backend/app/database/raw_data/dalat_bus_routes.json``

Rules:
- Never hardcodes routes, times, operators, or ticket prices in production logic.
- Never fabricates flights, trains, schedules, or availability when reference data is missing.
- Never uses local buses, airport shuttles, or local taxis as intercity transport.
- Never overwrites user-selected or CONFIRMED transportation legs.
- Computes return dates dynamically from ``end_date`` (never fixed ``departure_day_offset = 2``).
- Handles overnight rollovers across days, months, and years in ``Asia/Ho_Chi_Minh``.
"""
from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from .logistics_service import is_auto_suggested_unbooked

LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
RAW_DATA_DIR = Path(__file__).resolve().parents[2] / "database" / "raw_data"
TRANSPORT_REF_PATH = RAW_DATA_DIR / "transport_reference.json"
BUS_ROUTES_PATH = RAW_DATA_DIR / "dalat_bus_routes.json"

DEFAULT_MEETING_LEAD_MINS = 30
DEFAULT_ARRIVAL_BUFFER_MINS = 30
DEFAULT_DEPARTURE_BUFFER_MINS = 30

TransportRecommendStatus = Literal[
    "RECOMMENDED",
    "USER_PROVIDED_KEPT",
    "PRIVATE_VEHICLE",
    "MISSING_ORIGIN",
    "SAME_CITY",
    "MODE_UNAVAILABLE",
    "ROUTE_UNAVAILABLE",
    "SCHEDULE_UNAVAILABLE",
    "TRIP_TOO_SHORT",
]

_CITY_ALIASES: dict[str, str] = {
    "tp hcm": "tphcm",
    "tphcm": "tphcm",
    "tp ho chi minh": "tphcm",
    "thanh pho ho chi minh": "tphcm",
    "ho chi minh": "tphcm",
    "ho chi minh city": "tphcm",
    "hcm": "tphcm",
    "hcmc": "tphcm",
    "sai gon": "tphcm",
    "saigon": "tphcm",
    "da lat": "dalat",
    "dalat": "dalat",
    "tp da lat": "dalat",
    "thanh pho da lat": "dalat",
    "da lat lam dong": "dalat",
    "nha trang": "nhatrang",
    "tp nha trang": "nhatrang",
    "nha trang khanh hoa": "nhatrang",
    "ha noi": "hanoi",
    "hanoi": "hanoi",
    "tp ha noi": "hanoi",
    "da nang": "danang",
    "danang": "danang",
    "can tho": "cantho",
}


def normalize_city_name(city: str | None) -> str:
    """Normalize Vietnamese city names and common aliases into canonical tokens."""
    if not isinstance(city, str):
        return ""
    text = city.strip()
    if not text:
        return ""
    ascii_text = "".join(
        ch
        for ch in unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
        if unicodedata.category(ch) != "Mn"
    )
    cleaned_full = re.sub(r"[^a-z0-9]+", " ", ascii_text).strip()
    if cleaned_full in _CITY_ALIASES:
        return _CITY_ALIASES[cleaned_full]

    # Try before first comma or parenthesis (e.g. "Đà Lạt, Lâm Đồng" or "Đà Lạt (Lâm Đồng)" -> "da lat")
    head = re.split(r"[,(]", ascii_text, maxsplit=1)[0]
    head_clean = re.sub(r"[^a-z0-9]+", " ", head).strip()
    if head_clean in _CITY_ALIASES:
        return _CITY_ALIASES[head_clean]

    # Strip leading "tp" / "thanh pho"
    stripped = re.sub(r"^(?:tp|thanh pho)\s+", "", head_clean).strip()
    if stripped in _CITY_ALIASES:
        return _CITY_ALIASES[stripped]
    return stripped or head_clean


@lru_cache(maxsize=2)
def _load_json_cached(path_str: str) -> Any:
    path = Path(path_str)
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def load_transport_reference() -> dict[str, Any]:
    data = _load_json_cached(str(TRANSPORT_REF_PATH))
    return data if isinstance(data, dict) else {"routes": []}


def load_bus_routes_catalog() -> list[dict[str, Any]]:
    data = _load_json_cached(str(BUS_ROUTES_PATH))
    return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []


def _parse_hhmm(value: Any) -> time | None:
    if not isinstance(value, str):
        return None
    m = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", value.strip())
    if not m:
        return None
    return time(int(m.group(1)), int(m.group(2)))


def _parse_discrete_schedule_times(schedule_text: Any) -> list[time]:
    """Parse explicit discrete departure times ONLY (e.g. '07:00, 09:00, 11:00, 13:30, 16:00').

    Never fabricates discrete departure times from frequency windows like '05:00 – 23:30 (30–60 phút/chuyến)'
    or 'Chạy liên tục 24/24'.
    """
    if not isinstance(schedule_text, str):
        return []
    text = schedule_text.strip()
    if not text:
        return []
    low = text.lower()
    if any(tok in low for tok in ("–", "—", "tần suất", "24/24", "liên tục", "chuyến/", "mỗi ", "theo giờ")):
        return []
    if re.search(r"\d{1,2}:\d{2}\s*-\s*\d{1,2}:\d{2}", text):
        return []
    parts = [p.strip() for p in re.split(r"[,;/]+", text) if p.strip()]
    if not parts:
        return []
    times: list[time] = []
    for part in parts:
        parsed = _parse_hhmm(part)
        if parsed is None:
            return []
        if parsed not in times:
            times.append(parsed)
    return sorted(times)


def _route_supports_return(route: Mapping[str, Any]) -> bool:
    """Return True only when catalog route explicitly declares bidirectional/return service."""
    if route.get("bidirectional") is True:
        return True
    direction = str(route.get("direction") or "").strip().lower()
    if direction in ("both", "roundtrip", "bidirectional", "return"):
        return True
    route_name = str(route.get("route_name") or "")
    return "↔" in route_name or "<->" in route_name


@dataclass(frozen=True)
class TransportRecommendationResult:
    """Result of automatic roundtrip transport recommendation."""

    status: TransportRecommendStatus
    transportation: list[dict[str, Any]] = field(default_factory=list)
    alternatives: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    needs_user_confirmation: bool = False
    outbound_arrival_at: datetime | None = None
    return_departure_at: datetime | None = None
    return_meeting_at: datetime | None = None
    outbound_buffer_after_mins: int = DEFAULT_ARRIVAL_BUFFER_MINS

    def as_summary_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "needs_user_confirmation": self.needs_user_confirmation,
            "warnings": list(self.warnings),
            "alternatives": list(self.alternatives),
        }


def _match_all_primary_routes(
    routes: Sequence[Mapping[str, Any]],
    origin_key: str,
    dest_key: str,
) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]:
    outbound: list[Mapping[str, Any]] = []
    ret: list[Mapping[str, Any]] = []
    for r in routes:
        direction = str(r.get("direction") or "").strip().lower()
        r_orig = normalize_city_name(r.get("origin_city"))
        r_dest = normalize_city_name(r.get("destination_city"))
        if direction == "outbound" and r_orig == origin_key and r_dest == dest_key:
            outbound.append(r)
        elif direction == "return" and r_orig == dest_key and r_dest == origin_key:
            ret.append(r)
    return outbound, ret


def _match_intercity_bus_alternatives(
    bus_routes: Sequence[Mapping[str, Any]],
    origin_key: str,
    dest_key: str,
    *,
    exclude_operator: str | None = None,
    limit: int = 2,
) -> list[dict[str, Any]]:
    """Return intercity_bus alternatives ONLY (never local_bus, airport_shuttle, or taxi/motorbike)."""
    matched: list[dict[str, Any]] = []
    excl = (exclude_operator or "").strip().casefold()
    for r in bus_routes:
        # Strict filter: NEVER use local_bus, airport_shuttle, or local_taxi_motorbike for intercity travel!
        if str(r.get("route_type") or "").strip().lower() != "intercity_bus":
            continue
        r_orig = normalize_city_name(r.get("origin"))
        r_dest = normalize_city_name(r.get("destination"))
        route_parts = {
            normalize_city_name(seg)
            for seg in re.split(r"[-–—↔→]+|<->", str(r.get("route_name") or ""))
            if seg.strip()
        }
        dest_matches = r_dest == dest_key or dest_key in route_parts
        orig_matches = r_orig == origin_key or origin_key in route_parts
        if not (orig_matches and dest_matches):
            continue
        op = str(r.get("operator_name") or "").strip()
        if excl and op.casefold() == excl:
            continue
        matched.append({
            "route_id": r.get("route_id"),
            "route_name": r.get("route_name"),
            "bidirectional": _route_supports_return(r),
            "transport_mode": "BUS",
            "operator_name": op,
            "vehicle_type": r.get("vehicle_type"),
            "departure_schedule": r.get("departure_schedule"),
            "duration_mins": r.get("duration_mins"),
            "price_min_per_person": r.get("price_vnd_min"),
            "price_max_per_person": r.get("price_vnd_max"),
            "pickup_dropoff": r.get("pickup_dropoff"),
            "data_source": "CATALOG",
            "selection_state": "SUGGESTED",
            "verification_status": "UNVERIFIED",
            "booking_status": "NOT_BOOKED",
        })
    matched.sort(key=lambda item: (item.get("price_min_per_person") or 10**9, str(item.get("route_id") or "")))
    return matched[:limit]


def _parse_iso_local(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.astimezone(LOCAL_TZ) if value.tzinfo is not None else value.replace(tzinfo=LOCAL_TZ)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
            return dt.astimezone(LOCAL_TZ) if dt.tzinfo is not None else dt.replace(tzinfo=LOCAL_TZ)
        except ValueError:
            return None
    return None


def _trusted_coord_pair(lat_val: Any, lng_val: Any) -> tuple[float | None, float | None]:
    if lat_val is None or lng_val is None or isinstance(lat_val, bool) or isinstance(lng_val, bool):
        return None, None
    try:
        la, lo = float(lat_val), float(lng_val)
    except (TypeError, ValueError):
        return None, None
    if not (-90.0 <= la <= 90.0 and -180.0 <= lo <= 180.0) or (la == 0.0 and lo == 0.0):
        return None, None
    return la, lo


def _build_leg_from_primary(
    route: Mapping[str, Any],
    *,
    direction: Literal["OUTBOUND", "RETURN"],
    dep_dt: datetime,
    arr_dt: datetime,
    trip_start: datetime,
    party_size: int,
    departure_point: str | None = None,
    requested_time: time | None = None,
) -> dict[str, Any]:
    meet_dt = max(trip_start, dep_dt - timedelta(minutes=DEFAULT_MEETING_LEAD_MINS))
    if meet_dt >= dep_dt:
        meet_dt = None
    pickup = str(route.get("pickup_point") or "").strip() or None
    if direction == "OUTBOUND" and departure_point:
        meeting_loc = f"{departure_point} → {pickup}" if pickup else departure_point
    else:
        meeting_loc = pickup

    dep_lat, dep_lng = _trusted_coord_pair(route.get("pickup_latitude"), route.get("pickup_longitude"))
    arr_lat, arr_lng = _trusted_coord_pair(route.get("dropoff_latitude"), route.get("dropoff_longitude"))
    catalog_dep_hhmm = dep_dt.strftime("%H:%M")
    req_hhmm = requested_time.strftime("%H:%M") if requested_time is not None else None
    time_mismatch = bool(req_hhmm is not None and req_hhmm != catalog_dep_hhmm)

    p_min = route.get("price_min")
    p_max = route.get("price_max")
    leg: dict[str, Any] = {
        "transport_id": f"auto-{direction.lower()}-{route.get('route_id', 'bus')}",
        "direction": direction,
        "transport_mode": "BUS",
        "provider_name": route.get("operator_name"),
        "service_name": route.get("vehicle_type"),
        "departure_location": pickup,
        "arrival_location": route.get("dropoff_point"),
        "departure_latitude": dep_lat,
        "departure_longitude": dep_lng,
        "arrival_latitude": arr_lat,
        "arrival_longitude": arr_lng,
        "departure_at": dep_dt.isoformat(),
        "arrival_at": arr_dt.isoformat(),
        "requested_departure_time": req_hhmm,
        "catalog_departure_time": catalog_dep_hhmm,
        "schedule_time_mismatch": time_mismatch,
        "meeting_location": meeting_loc,
        "meeting_at": meet_dt.isoformat() if meet_dt else None,
        "meeting_duration_mins": DEFAULT_MEETING_LEAD_MINS,
        "meeting_time_source": "SYSTEM_SUGGESTED",
        "buffer_before_mins": 0,
        "buffer_after_mins": DEFAULT_ARRIVAL_BUFFER_MINS if direction == "OUTBOUND" else 0,
        "passenger_count": max(1, int(party_size)),
        "currency": str(route.get("currency") or "VND"),
        "booking_status": "NOT_BOOKED",
        "selection_state": "SUGGESTED",
        "data_source": "CATALOG",
        "verification_status": "UNVERIFIED",
        "lookup_url": route.get("lookup_url"),
        "checked_at": route.get("checked_at"),
        "source_name": route.get("source_name"),
        "notes": "",
    }
    if p_min is not None and p_max is not None:
        if p_min == p_max:
            leg["price_per_person"] = p_min
        else:
            leg["price_min_per_person"] = p_min
            leg["price_max_per_person"] = p_max
    elif p_min is not None:
        leg["price_per_person"] = p_min
    return leg


def _build_leg_from_secondary_intercity(
    alt: Mapping[str, Any],
    *,
    direction: Literal["OUTBOUND", "RETURN"],
    origin_label: str,
    dest_label: str,
    dep_dt: datetime,
    arr_dt: datetime,
    trip_start: datetime,
    party_size: int,
    departure_point: str | None = None,
    requested_time: time | None = None,
) -> dict[str, Any]:
    meet_dt = max(trip_start, dep_dt - timedelta(minutes=DEFAULT_MEETING_LEAD_MINS))
    if meet_dt >= dep_dt:
        meet_dt = None
    dep_loc = departure_point if (direction == "OUTBOUND" and departure_point) else origin_label
    catalog_dep_hhmm = dep_dt.strftime("%H:%M")
    req_hhmm = requested_time.strftime("%H:%M") if requested_time is not None else None
    time_mismatch = bool(req_hhmm is not None and req_hhmm != catalog_dep_hhmm)
    p_min = alt.get("price_min_per_person")
    p_max = alt.get("price_max_per_person")
    leg: dict[str, Any] = {
        "transport_id": f"auto-{direction.lower()}-{alt.get('route_id', 'bus')}",
        "direction": direction,
        "transport_mode": "BUS",
        "provider_name": alt.get("operator_name"),
        "service_name": alt.get("vehicle_type"),
        "departure_location": dep_loc,
        "arrival_location": dest_label,
        "departure_at": dep_dt.isoformat(),
        "arrival_at": arr_dt.isoformat(),
        "requested_departure_time": req_hhmm,
        "catalog_departure_time": catalog_dep_hhmm,
        "schedule_time_mismatch": time_mismatch,
        "meeting_location": dep_loc,
        "meeting_at": meet_dt.isoformat() if meet_dt else None,
        "meeting_duration_mins": DEFAULT_MEETING_LEAD_MINS,
        "meeting_time_source": "SYSTEM_SUGGESTED",
        "buffer_before_mins": 0,
        "buffer_after_mins": DEFAULT_ARRIVAL_BUFFER_MINS if direction == "OUTBOUND" else 0,
        "passenger_count": max(1, int(party_size)),
        "currency": "VND",
        "booking_status": "NOT_BOOKED",
        "selection_state": "SUGGESTED",
        "data_source": "CATALOG",
        "verification_status": "UNVERIFIED",
        "lookup_url": None,
        "checked_at": None,
        "source_name": "dalat_bus_routes (tham khảo)",
        "notes": "",
    }
    if p_min is not None and p_max is not None:
        if p_min == p_max:
            leg["price_per_person"] = p_min
        else:
            leg["price_min_per_person"] = p_min
            leg["price_max_per_person"] = p_max
    return leg


def recommend_roundtrip_transport(
    *,
    origin_city: str | None,
    destination_city: str | None,
    start_date: date,
    end_date: date,
    party_size: int,
    existing_transportation: Sequence[Mapping[str, Any]] = (),
    existing_fixed_events: Sequence[Mapping[str, Any]] = (),
    preferences: Mapping[str, Any] | None = None,
    budget_vnd: float | None = None,
    reference_data: Mapping[str, Any] | None = None,
    bus_routes_data: Sequence[Mapping[str, Any]] | None = None,
) -> TransportRecommendationResult:
    """Recommend missing outbound/return intercity transport without overriding user choices."""
    prefs = dict(preferences or {})
    party = max(1, int(party_size))
    existing: list[dict[str, Any]] = []
    coverage_warnings: list[str] = []

    # R01: Recalculate ONLY auto-suggested unbooked catalog legs when party_size changes;
    # strictly preserve user-selected / CONFIRMED / PENDING legs and warn if under-covered.
    for raw_leg in existing_transportation:
        leg = dict(raw_leg)
        if leg.get("booking_status") != "CANCELLED":
            if is_auto_suggested_unbooked(leg):
                old_pax = leg.get("passenger_count")
                if old_pax != party:
                    leg["passenger_count"] = party
                    has_unit_price = (
                        leg.get("price_per_person") is not None
                        or (leg.get("price_min_per_person") is not None and leg.get("price_max_per_person") is not None)
                    )
                    if has_unit_price:
                        leg["total_cost"] = None
                        leg["total_cost_min"] = None
                        leg["total_cost_max"] = None
                        leg.pop("cost_status", None)
            elif leg.get("transport_mode") not in ("PRIVATE_CAR", "MOTORBIKE"):
                pax = leg.get("passenger_count")
                if isinstance(pax, int) and not isinstance(pax, bool) and pax < party:
                    missing = party - pax
                    dir_vi = "chiều đi" if leg.get("direction") == "OUTBOUND" else "chiều về"
                    status_vi = "đã xác nhận" if leg.get("booking_status") == "CONFIRMED" else "hiện có"
                    coverage_warnings.append(
                        f"Vé {dir_vi} ({status_vi}) chỉ áp dụng cho {pax}/{party} khách "
                        f"(còn thiếu {missing} vé chưa có chi phí bổ sung)."
                    )
        existing.append(leg)

    active_existing = [leg for leg in existing if leg.get("booking_status") != "CANCELLED"]
    has_existing_out = any(leg.get("direction") == "OUTBOUND" for leg in active_existing) or any(
        ev.get("event_type") == "OUTBOUND_TRANSPORT" for ev in existing_fixed_events
    )
    has_existing_ret = any(leg.get("direction") == "RETURN" for leg in active_existing) or any(
        ev.get("event_type") == "RETURN_TRANSPORT" for ev in existing_fixed_events
    )

    existing_out_leg = next((leg for leg in active_existing if leg.get("direction") == "OUTBOUND"), None)
    existing_ret_leg = next((leg for leg in active_existing if leg.get("direction") == "RETURN"), None)
    existing_out_arr = _parse_iso_local(existing_out_leg.get("arrival_at")) if existing_out_leg else None
    existing_ret_dep = _parse_iso_local(existing_ret_leg.get("departure_at")) if existing_ret_leg else None
    existing_ret_meet = _parse_iso_local(existing_ret_leg.get("meeting_at")) if existing_ret_leg else None
    existing_out_buf = (
        int(existing_out_leg.get("buffer_after_mins") or 0)
        if existing_out_leg is not None
        else DEFAULT_ARRIVAL_BUFFER_MINS
    )
    if existing_out_arr is None:
        existing_out_arr = next(
            (_parse_iso_local(ev.get("end_at")) for ev in existing_fixed_events if ev.get("event_type") == "OUTBOUND_TRANSPORT"),
            None,
        )
    if existing_ret_dep is None:
        existing_ret_dep = next(
            (_parse_iso_local(ev.get("start_at")) for ev in existing_fixed_events if ev.get("event_type") == "RETURN_TRANSPORT"),
            None,
        )

    # Both directions already provided by user, or explicit manual BE-02 transport schedule -> preserve untouched!
    has_manual_be02_transport = (
        not existing
        and any(
            ev.get("event_type") in ("OUTBOUND_TRANSPORT", "RETURN_TRANSPORT", "TRANSFER", "MEETING")
            and not str(ev.get("event_id") or "").startswith("logi:")
            for ev in existing_fixed_events
        )
        and prefs.get("auto_recommend_transport") is not True
    )
    if (has_existing_out and has_existing_ret) or has_manual_be02_transport:
        return TransportRecommendationResult(
            status="USER_PROVIDED_KEPT",
            transportation=existing,
            warnings=coverage_warnings,
            outbound_arrival_at=existing_out_arr,
            return_departure_at=existing_ret_dep,
            return_meeting_at=existing_ret_meet,
            outbound_buffer_after_mins=existing_out_buf,
        )

    if prefs.get("auto_recommend_transport") is False:
        return TransportRecommendationResult(
            status="USER_PROVIDED_KEPT",
            transportation=existing,
            warnings=coverage_warnings,
            outbound_arrival_at=existing_out_arr,
            return_departure_at=existing_ret_dep,
            return_meeting_at=existing_ret_meet,
            outbound_buffer_after_mins=existing_out_buf,
        )

    origin_key = normalize_city_name(origin_city)
    dest_key = normalize_city_name(destination_city)

    # T05: Missing origin_city -> NEVER default to TP.HCM or fabricate an intercity bus!
    if not origin_key:
        return TransportRecommendationResult(
            status="MISSING_ORIGIN",
            transportation=existing,
            warnings=[
                *coverage_warnings,
                "Chưa có thông tin thành phố xuất phát (origin_city); chưa thể tự động đề xuất phương tiện liên tỉnh.",
            ],
            needs_user_confirmation=True,
            outbound_arrival_at=existing_out_arr,
            return_departure_at=existing_ret_dep,
            return_meeting_at=existing_ret_meet,
            outbound_buffer_after_mins=existing_out_buf,
        )

    if origin_key == dest_key:
        return TransportRecommendationResult(
            status="SAME_CITY",
            transportation=existing,
            warnings=coverage_warnings,
            outbound_arrival_at=existing_out_arr,
            return_departure_at=existing_ret_dep,
            return_meeting_at=existing_ret_meet,
            outbound_buffer_after_mins=existing_out_buf,
        )

    pref_mode = str(prefs.get("preferred_transport_mode") or "").strip().upper() or None
    departure_point = str(prefs.get("departure_point") or "").strip() or None
    pref_dep_time = _parse_hhmm(prefs.get("preferred_departure_time"))
    pref_ret_time = _parse_hhmm(prefs.get("preferred_return_time"))

    # T07: Private vehicle -> do NOT require ticket booking or fabricate bus legs.
    if pref_mode in ("PRIVATE_CAR", "MOTORBIKE"):
        mode_label = "ô tô cá nhân" if pref_mode == "PRIVATE_CAR" else "xe máy"
        legs = list(existing)
        if not has_existing_out:
            legs.append({
                "transport_id": f"auto-outbound-{pref_mode.lower()}",
                "direction": "OUTBOUND",
                "transport_mode": pref_mode,
                "departure_location": departure_point or origin_city,
                "arrival_location": destination_city,
                "passenger_count": party,
                "booking_status": "NOT_REQUIRED",
                "selection_state": "USER_SELECTED",
                "data_source": "USER_PROVIDED",
                "verification_status": "USER_CONFIRMED",
                "notes": "",
            })
        if not has_existing_ret:
            legs.append({
                "transport_id": f"auto-return-{pref_mode.lower()}",
                "direction": "RETURN",
                "transport_mode": pref_mode,
                "departure_location": destination_city,
                "arrival_location": departure_point or origin_city,
                "passenger_count": party,
                "booking_status": "NOT_REQUIRED",
                "selection_state": "USER_SELECTED",
                "data_source": "USER_PROVIDED",
                "verification_status": "USER_CONFIRMED",
                "notes": "",
            })
        return TransportRecommendationResult(
            status="PRIVATE_VEHICLE",
            transportation=legs,
            warnings=[
                *coverage_warnings,
                f"Di chuyển bằng {mode_label}; bạn có thể tự bổ sung giờ xuất phát/đến và chi phí nhiên liệu dự kiến.",
            ],
            outbound_arrival_at=existing_out_arr,
            return_departure_at=existing_ret_dep,
            return_meeting_at=existing_ret_meet,
            outbound_buffer_after_mins=existing_out_buf,
        )

    ref_data = reference_data if reference_data is not None else load_transport_reference()
    bus_routes = bus_routes_data if bus_routes_data is not None else load_bus_routes_catalog()
    primary_out_list, primary_ret_list = _match_all_primary_routes(ref_data.get("routes", ()), origin_key, dest_key)
    first_primary_op = (
        str(primary_out_list[0].get("operator_name"))
        if primary_out_list
        else (str(primary_ret_list[0].get("operator_name")) if primary_ret_list else None)
    )
    bus_alternatives = _match_intercity_bus_alternatives(
        bus_routes,
        origin_key,
        dest_key,
        exclude_operator=first_primary_op,
        limit=2,
    )

    # T06: Flight / Train / Other requested but no reference data -> NEVER fabricate or silently switch to bus!
    if pref_mode in ("FLIGHT", "TRAIN", "OTHER"):
        mode_vi = {"FLIGHT": "máy bay", "TRAIN": "tàu hỏa", "OTHER": "phương tiện khác"}[pref_mode]
        alt_list: list[dict[str, Any]] = []
        if primary_out_list:
            p0 = primary_out_list[0]
            alt_list.append({
                "route_id": p0.get("route_id"),
                "transport_mode": "BUS",
                "operator_name": p0.get("operator_name"),
                "vehicle_type": p0.get("vehicle_type"),
                "departure_time": p0.get("departure_time"),
                "arrival_time": p0.get("arrival_time"),
                "duration_mins": p0.get("duration_mins"),
                "price_min_per_person": p0.get("price_min"),
                "price_max_per_person": p0.get("price_max"),
                "lookup_url": p0.get("lookup_url"),
                "checked_at": p0.get("checked_at"),
                "data_source": "CATALOG",
                "selection_state": "SUGGESTED",
                "verification_status": "UNVERIFIED",
                "booking_status": "NOT_BOOKED",
            })
        alt_list.extend(bus_alternatives[: max(0, 2 - len(alt_list))])
        warn = (
            f"Chưa có dữ liệu lịch trình và giá vé {mode_vi} cho tuyến {origin_city} → {destination_city}. "
            "Hệ thống không tự bịa chuyến hoặc tự đổi sang xe khách; vui lòng tự nhập thông tin vé hoặc xác nhận phương án thay thế."
        )
        return TransportRecommendationResult(
            status="MODE_UNAVAILABLE",
            transportation=existing,
            alternatives=alt_list,
            warnings=[*coverage_warnings, warn],
            needs_user_confirmation=True,
            outbound_arrival_at=existing_out_arr,
            return_departure_at=existing_ret_dep,
            return_meeting_at=existing_ret_meet,
            outbound_buffer_after_mins=existing_out_buf,
        )

    # Bus / Undecided: strictly use real catalog timetables (R02: NEVER fabricate times or shift return backward!).
    trip_start = datetime.combine(start_date, time.min, tzinfo=LOCAL_TZ)
    trip_end = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=LOCAL_TZ)
    recommended_legs: list[dict[str, Any]] = list(existing)
    warnings: list[str] = list(coverage_warnings)

    out_arr = existing_out_arr
    ret_dep = existing_ret_dep
    ret_meet = existing_ret_meet
    out_buf = existing_out_buf

    if primary_out_list or primary_ret_list:
        valid_out_routes = [
            (r, t, int(r["duration_mins"]))
            for r in primary_out_list
            if (t := _parse_hhmm(r.get("departure_time"))) is not None
            and isinstance(r.get("duration_mins"), (int, float))
            and int(r["duration_mins"]) > 0
        ]
        valid_ret_routes = [
            (r, t, int(r["duration_mins"]))
            for r in primary_ret_list
            if (t := _parse_hhmm(r.get("departure_time"))) is not None
            and isinstance(r.get("duration_mins"), (int, float))
            and int(r["duration_mins"]) > 0
        ]

        # R02-04: Primary catalog matched route but lacks valid departure_time -> NEVER invent hardcoded 23:00/14:00!
        if (not has_existing_out and primary_out_list and not valid_out_routes) or (
            not has_existing_ret and primary_ret_list and not valid_ret_routes and not valid_out_routes
        ):
            return TransportRecommendationResult(
                status="SCHEDULE_UNAVAILABLE",
                transportation=existing,
                alternatives=bus_alternatives,
                warnings=[
                    *warnings,
                    f"Dữ liệu danh mục tuyến {origin_city} ↔ {destination_city} chưa có giờ khởi hành cụ thể; "
                    "hệ thống không tự tạo giờ chạy giả. Vui lòng kiểm tra trực tiếp nhà xe hoặc tự nhập giờ vé.",
                ],
                needs_user_confirmation=True,
                outbound_arrival_at=existing_out_arr,
                return_departure_at=existing_ret_dep,
                return_meeting_at=existing_ret_meet,
                outbound_buffer_after_mins=existing_out_buf,
            )

        # Select outbound strictly from catalog entries (never overwrite catalog time with pref_dep_time!).
        chosen_out: tuple[Mapping[str, Any], time, int] | None = None
        if not has_existing_out and valid_out_routes:
            if pref_dep_time is not None:
                exact_out = next((item for item in valid_out_routes if item[1] == pref_dep_time), None)
                if exact_out is not None:
                    chosen_out = exact_out
                else:
                    chosen_out = valid_out_routes[0]
                    warnings.append(
                        f"Danh mục hiện chưa có chuyến chiều đi lúc {pref_dep_time.strftime('%H:%M')}; "
                        f"hệ thống giữ khung giờ tham khảo gốc ({chosen_out[1].strftime('%H:%M')}) từ danh mục. "
                        "Vui lòng kiểm tra trực tiếp nhà xe hoặc tự nhập giờ vé mong muốn."
                    )
            else:
                chosen_out = valid_out_routes[0]

        # Select return strictly from catalog entries that genuinely fit within end_date (NEVER shift backward!).
        chosen_ret: tuple[Mapping[str, Any], time, int] | None = None
        if not has_existing_ret and valid_ret_routes:
            fitting_ret = [
                item for item in valid_ret_routes
                if datetime.combine(end_date, item[1], tzinfo=LOCAL_TZ) + timedelta(minutes=item[2]) <= trip_end
            ]
            if not fitting_ret:
                return TransportRecommendationResult(
                    status="TRIP_TOO_SHORT",
                    transportation=existing,
                    alternatives=bus_alternatives,
                    warnings=[
                        *warnings,
                        f"Các chuyến chiều về trong danh mục tuyến {destination_city} → {origin_city} "
                        f"không thể hoàn tất trong ngày kết thúc {end_date.isoformat()}; "
                        "hệ thống không tự dịch giờ xe hoặc tự kéo dài ngày chuyến đi. Vui lòng điều chỉnh ngày hoặc tự nhập vé.",
                    ],
                    needs_user_confirmation=True,
                    outbound_arrival_at=existing_out_arr,
                    return_departure_at=existing_ret_dep,
                    return_meeting_at=existing_ret_meet,
                    outbound_buffer_after_mins=existing_out_buf,
                )
            if pref_ret_time is not None:
                exact_ret = next((item for item in fitting_ret if item[1] == pref_ret_time), None)
                if exact_ret is not None:
                    chosen_ret = exact_ret
                else:
                    chosen_ret = fitting_ret[0]
                    warnings.append(
                        f"Danh mục hiện chưa có chuyến chiều về phù hợp lúc {pref_ret_time.strftime('%H:%M')} "
                        f"trong ngày {end_date.isoformat()}; hệ thống giữ khung giờ tham khảo gốc "
                        f"({chosen_ret[1].strftime('%H:%M')}) từ danh mục và không tự dịch giờ xe. "
                        "Vui lòng kiểm tra trực tiếp nhà xe hoặc tự nhập giờ vé."
                    )
            else:
                chosen_ret = fitting_ret[0]
        elif not has_existing_ret and not valid_ret_routes:
            warnings.append(
                f"Danh mục hiện chưa có lịch trình chiều về {destination_city} → {origin_city}; "
                "hệ thống không tự tạo chuyến chiều về giả. Vui lòng tự bổ sung vé chiều về."
            )

        out_dep_dt = datetime.combine(start_date, chosen_out[1], tzinfo=LOCAL_TZ) if chosen_out else None
        out_arr_dt = (out_dep_dt + timedelta(minutes=chosen_out[2])) if (chosen_out and out_dep_dt) else None
        ret_dep_dt = datetime.combine(end_date, chosen_ret[1], tzinfo=LOCAL_TZ) if chosen_ret else None
        ret_arr_dt = (ret_dep_dt + timedelta(minutes=chosen_ret[2])) if (chosen_ret and ret_dep_dt) else None

        # Check trip duration feasibility (never auto-extend trip dates!).
        if out_arr_dt is not None and out_arr_dt > trip_end:
            return TransportRecommendationResult(
                status="TRIP_TOO_SHORT",
                transportation=existing,
                warnings=[
                    *warnings,
                    f"Chuyến đi quá ngắn cho tuyến xe {origin_city} → {destination_city} "
                    f"(thời gian chạy khoảng {chosen_out[2]} phút, không thể hoàn tất trong phạm vi ngày đã chọn).",
                ],
                needs_user_confirmation=True,
                outbound_arrival_at=existing_out_arr,
                return_departure_at=existing_ret_dep,
                return_meeting_at=existing_ret_meet,
                outbound_buffer_after_mins=existing_out_buf,
            )

        effective_out_arr = existing_out_arr if has_existing_out else out_arr_dt
        effective_ret_dep = existing_ret_dep if has_existing_ret else ret_dep_dt
        if (
            effective_out_arr is not None
            and effective_ret_dep is not None
            and effective_out_arr + timedelta(minutes=DEFAULT_ARRIVAL_BUFFER_MINS) >= effective_ret_dep
        ):
            return TransportRecommendationResult(
                status="TRIP_TOO_SHORT",
                transportation=existing,
                warnings=[
                    *warnings,
                    f"Chuyến đi từ {start_date.isoformat()} đến {end_date.isoformat()} quá ngắn để thực hiện khứ hồi "
                    f"{origin_city} ↔ {destination_city} mà vẫn có thời gian tham quan.",
                ],
                needs_user_confirmation=True,
                outbound_arrival_at=existing_out_arr,
                return_departure_at=existing_ret_dep,
                return_meeting_at=existing_ret_meet,
                outbound_buffer_after_mins=existing_out_buf,
            )

        if chosen_out is not None and out_dep_dt is not None and out_arr_dt is not None:
            built_out = _build_leg_from_primary(
                chosen_out[0],
                direction="OUTBOUND",
                dep_dt=out_dep_dt,
                arr_dt=out_arr_dt,
                trip_start=trip_start,
                party_size=party,
                departure_point=departure_point,
                requested_time=pref_dep_time,
            )
            recommended_legs.append(built_out)
            out_arr = out_arr_dt
            out_buf = int(built_out.get("buffer_after_mins") or DEFAULT_ARRIVAL_BUFFER_MINS)

        if chosen_ret is not None and ret_dep_dt is not None and ret_arr_dt is not None:
            built_ret = _build_leg_from_primary(
                chosen_ret[0],
                direction="RETURN",
                dep_dt=ret_dep_dt,
                arr_dt=ret_arr_dt,
                trip_start=trip_start,
                party_size=party,
                requested_time=pref_ret_time,
            )
            recommended_legs.append(built_ret)
            ret_dep = ret_dep_dt
            ret_meet = _parse_iso_local(built_ret.get("meeting_at"))

        warnings.append(
            "Lịch xe và khoảng giá vé chỉ mang tính tham khảo từ danh mục (chưa đặt vé, chưa xác nhận ghế trống); "
            "giờ tập trung do hệ thống đề xuất trước giờ khởi hành."
        )
        return TransportRecommendationResult(
            status="RECOMMENDED",
            transportation=recommended_legs,
            alternatives=bus_alternatives,
            warnings=warnings,
            needs_user_confirmation=True,
            outbound_arrival_at=out_arr,
            return_departure_at=ret_dep,
            return_meeting_at=ret_meet,
            outbound_buffer_after_mins=out_buf,
        )

    # Secondary fallback: strictly intercity_bus entries from dalat_bus_routes.json (e.g. Nha Trang ↔ Đà Lạt).
    if bus_alternatives:
        discrete_candidates = [
            (alt, times)
            for alt in bus_alternatives
            if (times := _parse_discrete_schedule_times(alt.get("departure_schedule")))
            and isinstance(alt.get("duration_mins"), (int, float))
            and int(alt["duration_mins"]) > 0
        ]
        # R02-04/05: Frequency-only schedule ("05:00 – 23:30", "24/24") -> NEVER fabricate fixed departure times!
        if not discrete_candidates:
            return TransportRecommendationResult(
                status="SCHEDULE_UNAVAILABLE",
                transportation=existing,
                alternatives=bus_alternatives,
                warnings=[
                    *warnings,
                    f"Danh mục tuyến {origin_city} ↔ {destination_city} chỉ có thông tin tần suất/khung giờ tham khảo, "
                    "chưa có giờ xuất bến cố định; hệ thống không tự tạo giờ chạy giả. Vui lòng kiểm tra trực tiếp nhà xe hoặc tự nhập giờ vé.",
                ],
                needs_user_confirmation=True,
                outbound_arrival_at=existing_out_arr,
                return_departure_at=existing_ret_dep,
                return_meeting_at=existing_ret_meet,
                outbound_buffer_after_mins=existing_out_buf,
            )

        chosen, discrete_times = discrete_candidates[0]
        duration = int(chosen["duration_mins"])

        # Pick outbound time strictly from discrete catalog times (never use unverified pref_dep_time!).
        out_time: time | None = None
        if not has_existing_out:
            if pref_dep_time is not None:
                if pref_dep_time in discrete_times:
                    out_time = pref_dep_time
                else:
                    out_time = discrete_times[0]
                    warnings.append(
                        f"Danh mục tuyến {origin_city} → {destination_city} chưa có chuyến lúc {pref_dep_time.strftime('%H:%M')}; "
                        f"hệ thống giữ khung giờ tham khảo ({out_time.strftime('%H:%M')}) từ danh mục. Vui lòng kiểm tra trực tiếp nhà xe."
                    )
            else:
                out_time = discrete_times[0]

        # R02-06: Only build return leg if catalog explicitly supports return/bidirectional service!
        supports_return = bool(chosen.get("bidirectional"))
        ret_time: time | None = None
        if not has_existing_ret:
            if not supports_return:
                warnings.append(
                    f"Dữ liệu danh mục cho tuyến {origin_city} → {destination_city} không xác nhận chiều ngược lại; "
                    "hệ thống không tự tạo chuyến chiều về giả. Vui lòng tự bổ sung thông tin chiều về."
                )
            else:
                fitting_ret_times = [
                    t for t in discrete_times
                    if datetime.combine(end_date, t, tzinfo=LOCAL_TZ) + timedelta(minutes=duration) <= trip_end
                ]
                if not fitting_ret_times:
                    return TransportRecommendationResult(
                        status="TRIP_TOO_SHORT",
                        transportation=existing,
                        alternatives=bus_alternatives,
                        warnings=[
                            *warnings,
                            f"Không có chuyến chiều về trong danh mục hoàn tất kịp trong ngày {end_date.isoformat()}.",
                        ],
                        needs_user_confirmation=True,
                        outbound_arrival_at=existing_out_arr,
                        return_departure_at=existing_ret_dep,
                        return_meeting_at=existing_ret_meet,
                        outbound_buffer_after_mins=existing_out_buf,
                    )
                if pref_ret_time is not None:
                    if pref_ret_time in fitting_ret_times:
                        ret_time = pref_ret_time
                    else:
                        ret_time = fitting_ret_times[-1]
                        warnings.append(
                            f"Danh mục chiều về chưa có chuyến phù hợp lúc {pref_ret_time.strftime('%H:%M')}; "
                            f"hệ thống giữ khung giờ tham khảo ({ret_time.strftime('%H:%M')}) từ danh mục và không tự dịch giờ xe."
                        )
                else:
                    # Prefer afternoon catalog slot when available, else latest fitting catalog slot.
                    afternoon = [t for t in fitting_ret_times if t.hour >= 12]
                    ret_time = afternoon[0] if afternoon else fitting_ret_times[-1]

        out_dep_dt = datetime.combine(start_date, out_time, tzinfo=LOCAL_TZ) if out_time is not None else None
        out_arr_dt = (out_dep_dt + timedelta(minutes=duration)) if out_dep_dt is not None else None
        ret_dep_dt = datetime.combine(end_date, ret_time, tzinfo=LOCAL_TZ) if ret_time is not None else None
        ret_arr_dt = (ret_dep_dt + timedelta(minutes=duration)) if ret_dep_dt is not None else None

        effective_out_arr = existing_out_arr if has_existing_out else out_arr_dt
        effective_ret_dep = existing_ret_dep if has_existing_ret else ret_dep_dt
        if (
            (out_arr_dt is not None and out_arr_dt > trip_end)
            or (
                effective_out_arr is not None
                and effective_ret_dep is not None
                and effective_out_arr + timedelta(minutes=DEFAULT_ARRIVAL_BUFFER_MINS) >= effective_ret_dep
            )
        ):
            return TransportRecommendationResult(
                status="TRIP_TOO_SHORT",
                transportation=existing,
                warnings=[*warnings, f"Chuyến đi quá ngắn cho tuyến xe liên tỉnh {origin_city} ↔ {destination_city}."],
                needs_user_confirmation=True,
                outbound_arrival_at=existing_out_arr,
                return_departure_at=existing_ret_dep,
                return_meeting_at=existing_ret_meet,
                outbound_buffer_after_mins=existing_out_buf,
            )

        if not has_existing_out and out_dep_dt is not None and out_arr_dt is not None:
            built_out = _build_leg_from_secondary_intercity(
                chosen,
                direction="OUTBOUND",
                origin_label=origin_city or "",
                dest_label=destination_city or "",
                dep_dt=out_dep_dt,
                arr_dt=out_arr_dt,
                trip_start=trip_start,
                party_size=party,
                departure_point=departure_point,
                requested_time=pref_dep_time,
            )
            recommended_legs.append(built_out)
            out_arr = out_arr_dt
            out_buf = int(built_out.get("buffer_after_mins") or DEFAULT_ARRIVAL_BUFFER_MINS)
        if not has_existing_ret and ret_dep_dt is not None and ret_arr_dt is not None:
            built_ret = _build_leg_from_secondary_intercity(
                chosen,
                direction="RETURN",
                origin_label=destination_city or "",
                dest_label=origin_city or "",
                dep_dt=ret_dep_dt,
                arr_dt=ret_arr_dt,
                trip_start=trip_start,
                party_size=party,
                requested_time=pref_ret_time,
            )
            recommended_legs.append(built_ret)
            ret_dep = ret_dep_dt
            ret_meet = _parse_iso_local(built_ret.get("meeting_at"))

        warnings.append("Đã đề xuất tuyến xe khách liên tỉnh tham khảo từ danh mục; chưa xác nhận vé hoặc ghế trống.")
        return TransportRecommendationResult(
            status="RECOMMENDED",
            transportation=recommended_legs,
            alternatives=[a for a in bus_alternatives if a.get("route_id") != chosen.get("route_id")],
            warnings=warnings,
            needs_user_confirmation=True,
            outbound_arrival_at=out_arr,
            return_departure_at=ret_dep,
            return_meeting_at=ret_meet,
            outbound_buffer_after_mins=out_buf,
        )

    # No intercity route available in catalog (e.g. Hanoi -> Dalat without flight/bus catalog data).
    return TransportRecommendationResult(
        status="ROUTE_UNAVAILABLE",
        transportation=existing,
        warnings=[
            *warnings,
            f"Chưa có dữ liệu tuyến phương tiện liên tỉnh từ {origin_city} đến {destination_city} trong danh mục tham khảo. "
            "Vui lòng tự nhập thông tin phương tiện.",
        ],
        needs_user_confirmation=True,
        outbound_arrival_at=existing_out_arr,
        return_departure_at=existing_ret_dep,
        return_meeting_at=existing_ret_meet,
        outbound_buffer_after_mins=existing_out_buf,
    )
