"""Deterministic accommodation recommendation grounded in DB Places + reference metadata (BE05.3).

Sources:
- Live verified ``Place`` records from DB (single source of truth; never duplicates Place rows).
- ``backend/app/database/raw_data/accommodation_reference.json`` joined strictly by ``place_id``
  for reference guest capacity, check-in/out times, and source URLs.

Rules:
- Reuses ``place_cost_service.estimate_place_cost`` and BE05.2 pricing semantics.
- Computes actual lodging nights from real check-in/check-out calendar dates (never counts
  overnight bus travel as a hotel night!).
- Never overwrites user-selected or CONFIRMED accommodations.
- Never fabricates luggage drop, early check-in, late check-out, room availability, or verified prices.
- Skips reference entries whose ``place_id`` does not exist (or is not verified) in DB.
"""
from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from app.modules.planning.feasibility_checker import _coordinates
from app.modules.planning.logistics_service import is_auto_suggested_unbooked
from app.modules.planning.place_cost_service import (
    compute_nights,
    estimate_place_cost,
    is_lodging_price_metadata,
    to_decimal_money,
)
from app.modules.tool_usage.maps_service import haversine_km

LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
RAW_DATA_DIR = Path(__file__).resolve().parents[2] / "database" / "raw_data"
ACCOMMODATION_REF_PATH = RAW_DATA_DIR / "accommodation_reference.json"

AccommodationRecommendStatus = Literal[
    "RECOMMENDED",
    "USER_PROVIDED_KEPT",
    "NOT_REQUIRED",
    "NO_NIGHTS_NEEDED",
    "NO_CANDIDATE",
    "INSUFFICIENT_CAPACITY",
    "SCHEDULE_CONFLICT",
]

DEFAULT_ARRIVAL_TRANSFER_MINS = 30
DEFAULT_RETURN_TRANSFER_MINS = 30
DEFAULT_CHECKIN_DURATION_MINS = 45
DEFAULT_CHECKOUT_DURATION_MINS = 45
LATEST_STANDARD_CHECKIN_TIME = time(22, 0)
EARLIEST_STANDARD_CHECKOUT_TIME = time(6, 0)

_CHECKIN_RE = re.compile(r"(?:check-?in|nhận\s*phòng)\s*[:\-]?\s*([01]\d|2[0-3]):([0-5]\d)", re.IGNORECASE)
_CHECKOUT_RE = re.compile(r"(?:check-?out|trả\s*phòng)\s*[:\-]?\s*([01]\d|2[0-3]):([0-5]\d)", re.IGNORECASE)


@lru_cache(maxsize=2)
def _load_accommodation_ref_cached(path_str: str) -> list[dict[str, Any]]:
    path = Path(path_str)
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []


def load_accommodation_reference() -> list[dict[str, Any]]:
    return _load_accommodation_ref_cached(str(ACCOMMODATION_REF_PATH))


def _infer_accommodation_type(category: str | None) -> str:
    text = (category or "").casefold()
    for token, acc_type in (
        ("homestay", "HOMESTAY"),
        ("resort", "RESORT"),
        ("villa", "VILLA"),
        ("bungalow", "BUNGALOW"),
        ("hostel", "HOSTEL"),
        ("hotel", "HOTEL"),
        ("khách sạn", "HOTEL"),
    ):
        if token in text:
            return acc_type
    return "HOMESTAY" if ("stay" in text or "cabin" in text) else "OTHER"


def _parse_checkin_checkout_times(note: Any) -> tuple[time, time]:
    default_ci, default_co = time(14, 0), time(12, 0)
    if not isinstance(note, str) or not note.strip():
        return default_ci, default_co
    ci_m = _CHECKIN_RE.search(note)
    co_m = _CHECKOUT_RE.search(note)
    ci = time(int(ci_m.group(1)), int(ci_m.group(2))) if ci_m else default_ci
    co = time(int(co_m.group(1)), int(co_m.group(2))) if co_m else default_co
    return ci, co


@dataclass(frozen=True)
class StayWindowEvaluation:
    """Feasibility evaluation of accommodation check-in/check-out against transport boundaries."""

    checkin_at: datetime | None
    checkout_at: datetime | None
    nights: int
    warnings: list[str] = field(default_factory=list)
    conflict_reason: str | None = None


def evaluate_stay_window(
    *,
    start_date: date,
    end_date: date,
    outbound_arrival_at: datetime | None = None,
    return_departure_at: datetime | None = None,
    return_meeting_at: datetime | None = None,
    outbound_buffer_after_mins: int = DEFAULT_ARRIVAL_TRANSFER_MINS,
    return_transfer_mins: int = DEFAULT_RETURN_TRANSFER_MINS,
    checkin_time: time = time(14, 0),
    checkout_time: time = time(12, 0),
    checkin_duration_mins: int = DEFAULT_CHECKIN_DURATION_MINS,
    checkout_duration_mins: int = DEFAULT_CHECKOUT_DURATION_MINS,
) -> StayWindowEvaluation:
    """Compute realistic (checkin_at, checkout_at, nights) strictly respecting transport arrival/departure & durations.

    Rules (BE05.3 & BE05.3-R R03):
    - Never counts overnight bus travel as a hotel night.
    - Check-in NEVER occurs before outbound_arrival_at + arrival transfer buffer.
    - Check-out (including checkout_duration_mins) NEVER overlaps return meeting/departure or transfer to station.
    - Never silently assumes late-night check-in (> 22:00) or early-morning check-out (< 06:00).
    """
    warnings: list[str] = []
    arr_local = outbound_arrival_at.astimezone(LOCAL_TZ) if outbound_arrival_at is not None else None
    ret_dep_local = return_departure_at.astimezone(LOCAL_TZ) if return_departure_at is not None else None
    ret_meet_local = return_meeting_at.astimezone(LOCAL_TZ) if return_meeting_at is not None else None

    checkin_date = arr_local.date() if arr_local is not None else start_date
    checkout_date = ret_dep_local.date() if ret_dep_local is not None else end_date

    if checkout_date <= checkin_date:
        return StayWindowEvaluation(None, None, 0, warnings=warnings)

    checkin_dt = datetime.combine(checkin_date, checkin_time, tzinfo=LOCAL_TZ)
    if arr_local is not None:
        transfer_in = max(DEFAULT_ARRIVAL_TRANSFER_MINS, int(outbound_buffer_after_mins or 0))
        earliest_ci = arr_local + timedelta(minutes=transfer_in)
        latest_std_ci = datetime.combine(checkin_date, LATEST_STANDARD_CHECKIN_TIME, tzinfo=LOCAL_TZ)

        if arr_local.time() < time(6, 0):
            warnings.append(
                f"Bạn đến nơi lúc {arr_local.strftime('%H:%M')} ngày {arr_local.strftime('%d/%m')}; "
                f"hệ thống không mặc định nhận phòng sớm trước {checkin_time.strftime('%H:%M')}."
            )

        if earliest_ci > checkin_dt:
            if earliest_ci.date() == checkin_date and earliest_ci <= latest_std_ci:
                # Normal afternoon/evening arrival (e.g. 15:00..21:30): check-in right after transfer.
                checkin_dt = earliest_ci
            else:
                # Late-night arrival (e.g. 23:30 -> earliest_ci 00:00 next day): NEVER clamp backward to 23:00
                # and NEVER assume homestay supports late-night check-in!
                next_day = checkin_date + timedelta(days=1)
                if next_day < checkout_date:
                    checkin_date = next_day
                    checkin_dt = datetime.combine(checkin_date, checkin_time, tzinfo=LOCAL_TZ)
                    warnings.append(
                        f"Bạn đến nơi muộn lúc {arr_local.strftime('%H:%M')} ngày {arr_local.strftime('%d/%m')}; "
                        "hệ thống không tự mặc định nơi lưu trú hỗ trợ nhận phòng khuya sau 22:00. "
                        f"Lịch đề xuất nhận phòng từ {checkin_time.strftime('%H:%M')} ngày {checkin_date.strftime('%d/%m')} — "
                        "nếu cần nhận phòng ngay trong đêm, vui lòng liên hệ xác nhận trước với nơi lưu trú."
                    )
                else:
                    return StayWindowEvaluation(
                        None,
                        None,
                        0,
                        warnings=warnings,
                        conflict_reason=(
                            f"Giờ đến nơi lúc {arr_local.strftime('%H:%M')} ngày {arr_local.strftime('%d/%m')} quá muộn "
                            "để nhận phòng trong khung giờ thông thường (trước 22:00) cho chuyến đi này; "
                            "hệ thống không tự mặc định hỗ trợ nhận phòng khuya. "
                            "Vui lòng điều chỉnh giờ đến hoặc liên hệ xác nhận nhận phòng muộn trực tiếp với nơi lưu trú."
                        ),
                    )

    checkout_dt = datetime.combine(checkout_date, checkout_time, tzinfo=LOCAL_TZ)
    return_anchor: datetime | None = None
    if ret_dep_local is not None and ret_meet_local is not None:
        return_anchor = min(ret_dep_local, ret_meet_local)
    elif ret_dep_local is not None:
        return_anchor = ret_dep_local
    elif ret_meet_local is not None:
        return_anchor = ret_meet_local

    if return_anchor is not None:
        transfer_out = max(DEFAULT_RETURN_TRANSFER_MINS, int(return_transfer_mins or 0))
        latest_co_end = return_anchor - timedelta(minutes=transfer_out)
        if checkout_dt > latest_co_end:
            # Need earlier check-out to finish procedure + reach station before return meeting/departure.
            earliest_std_co_start = datetime.combine(checkout_date, EARLIEST_STANDARD_CHECKOUT_TIME, tzinfo=LOCAL_TZ)
            required_co_start = latest_co_end - timedelta(minutes=checkout_duration_mins)
            ci_end = checkin_dt + timedelta(minutes=checkin_duration_mins)
            if (
                latest_co_end.date() < checkout_date
                or required_co_start < earliest_std_co_start
                or required_co_start < ci_end
            ):
                ret_label = (ret_dep_local or return_anchor).strftime("%H:%M")
                return StayWindowEvaluation(
                    None,
                    None,
                    0,
                    warnings=warnings,
                    conflict_reason=(
                        f"Giờ khởi hành chiều về ({ret_label}) không đủ thời gian để làm thủ tục trả phòng "
                        f"({checkout_duration_mins} phút) và di chuyển ra điểm đón ({transfer_out} phút) "
                        "trong khung giờ hỗ trợ thông thường (từ 06:00); hệ thống không tự mặc định nơi lưu trú "
                        "cho phép trả phòng sớm. Vui lòng chọn chuyến về muộn hơn hoặc xác nhận trực tiếp giờ trả phòng sớm với nơi lưu trú."
                    ),
                )
            checkout_dt = latest_co_end
            warnings.append(
                f"Giờ trả phòng được điều chỉnh sang {checkout_dt.strftime('%H:%M')} để kịp di chuyển ra điểm đón chiều về; "
                "vui lòng xác nhận trước với nơi lưu trú."
            )

    ci_end = checkin_dt + timedelta(minutes=checkin_duration_mins)
    co_start = checkout_dt - timedelta(minutes=checkout_duration_mins)
    if co_start < ci_end:
        return StayWindowEvaluation(
            None,
            None,
            0,
            warnings=warnings,
            conflict_reason=(
                "Khoảng thời gian giữa nhận phòng và trả phòng quá ngắn so với lịch trình di chuyển hiện tại; "
                "vui lòng điều chỉnh giờ xe hoặc liên hệ xác nhận với nơi lưu trú."
            ),
        )

    nights = compute_nights(checkin_dt, checkout_dt) or 0
    if nights < 1 or checkout_dt <= checkin_dt:
        return StayWindowEvaluation(None, None, 0, warnings=warnings)
    return StayWindowEvaluation(checkin_dt, checkout_dt, nights, warnings=warnings)


def compute_stay_window(
    *,
    start_date: date,
    end_date: date,
    outbound_arrival_at: datetime | None = None,
    return_departure_at: datetime | None = None,
    return_meeting_at: datetime | None = None,
    outbound_buffer_after_mins: int = DEFAULT_ARRIVAL_TRANSFER_MINS,
    return_transfer_mins: int = DEFAULT_RETURN_TRANSFER_MINS,
    checkin_time: time = time(14, 0),
    checkout_time: time = time(12, 0),
) -> tuple[datetime | None, datetime | None, int]:
    """Backward-compatible wrapper returning (checkin_at, checkout_at, nights)."""
    ev = evaluate_stay_window(
        start_date=start_date,
        end_date=end_date,
        outbound_arrival_at=outbound_arrival_at,
        return_departure_at=return_departure_at,
        return_meeting_at=return_meeting_at,
        outbound_buffer_after_mins=outbound_buffer_after_mins,
        return_transfer_mins=return_transfer_mins,
        checkin_time=checkin_time,
        checkout_time=checkout_time,
    )
    return ev.checkin_at, ev.checkout_at, ev.nights


@dataclass(frozen=True)
class AccommodationRecommendationResult:
    """Result of automatic accommodation recommendation."""

    status: AccommodationRecommendStatus
    accommodations: list[dict[str, Any]] = field(default_factory=list)
    alternatives: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    nights: int = 0
    reason_code: str | None = None
    recommended_rooms: int | None = None

    def as_summary_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "status": self.status,
            "nights": self.nights,
            "warnings": list(self.warnings),
            "alternatives": list(self.alternatives),
        }
        if self.reason_code is not None:
            out["reason_code"] = self.reason_code
        if self.recommended_rooms is not None:
            out["recommended_rooms"] = self.recommended_rooms
        return out


def recommend_trip_accommodation(
    *,
    db_places_by_id: Mapping[str, Any],
    destination_city: str,
    start_date: date,
    end_date: date,
    party_size: int,
    outbound_arrival_at: datetime | None = None,
    return_departure_at: datetime | None = None,
    return_meeting_at: datetime | None = None,
    outbound_buffer_after_mins: int = DEFAULT_ARRIVAL_TRANSFER_MINS,
    existing_accommodations: Sequence[Mapping[str, Any]] = (),
    existing_fixed_events: Sequence[Mapping[str, Any]] = (),
    accommodation_required: bool | None = None,
    preferences: Mapping[str, Any] | None = None,
    remaining_budget_vnd: Decimal | float | None = None,
    sightseeing_places: Sequence[Any] = (),
    reference_entries: Sequence[Mapping[str, Any]] | None = None,
) -> AccommodationRecommendationResult:
    """Select 1 primary + up to 2 alternative accommodations grounded in DB Places.

    Never overwrites user-selected or CONFIRMED accommodations, never duplicates Place records,
    and never counts overnight bus sleep as a hotel night.
    Recalculates ONLY auto-suggested unbooked catalog stays when party_size changes (BE05.3-R R01).
    """
    prefs = dict(preferences or {})
    party = max(1, int(party_size))
    pref_rooms = prefs.get("preferred_room_count")
    if isinstance(pref_rooms, bool) or not isinstance(pref_rooms, int) or pref_rooms < 1:
        pref_rooms = None

    existing: list[dict[str, Any]] = []
    coverage_warnings: list[str] = []
    for raw_stay in existing_accommodations:
        stay = dict(raw_stay)
        if stay.get("booking_status") != "CANCELLED":
            if is_auto_suggested_unbooked(stay):
                # R01: Auto-suggested unbooked catalog stay -> always keep capacity-derived room/unit count
                # in sync with party_size (never let repeated regenerations turn a derived count into USER_PROVIDED!).
                old_guests = stay.get("guest_count")
                cap = stay.get("room_capacity")
                if stay.get("pricing_mode") == "PER_WHOLE_UNIT_PER_NIGHT":
                    if pref_rooms is not None:
                        stay["unit_count"] = pref_rooms
                    elif isinstance(cap, int) and not isinstance(cap, bool) and cap >= 1:
                        stay["unit_count"] = math.ceil(party / cap)
                else:
                    if stay.get("room_count_source") != "USER_PROVIDED":
                        stay["room_count"] = pref_rooms
                if old_guests != party or stay.get("room_count_source") != "USER_PROVIDED":
                    stay["guest_count"] = party
                    stay["total_cost"] = None
                    stay["total_cost_min"] = None
                    stay["total_cost_max"] = None
                    stay.pop("cost_status", None)
                    stay.pop("cost_warnings", None)
            else:
                # User-selected / CONFIRMED / PENDING stay -> preserve untouched and warn on shortfall!
                cap = stay.get("room_capacity")
                units = (
                    stay.get("unit_count")
                    if stay.get("pricing_mode") == "PER_WHOLE_UNIT_PER_NIGHT"
                    else stay.get("room_count")
                )
                cap_limit = (
                    int(units) * int(cap)
                    if (
                        isinstance(units, int)
                        and not isinstance(units, bool)
                        and units >= 1
                        and isinstance(cap, int)
                        and not isinstance(cap, bool)
                        and cap >= 1
                    )
                    else None
                )
                booked_g = stay.get("guest_count")
                booked_limit = (
                    int(booked_g)
                    if (isinstance(booked_g, int) and not isinstance(booked_g, bool) and booked_g >= 1)
                    else None
                )
                covered = (
                    min(cap_limit, booked_limit)
                    if (cap_limit is not None and booked_limit is not None)
                    else (cap_limit if cap_limit is not None else booked_limit)
                )
                if covered is not None and covered < party:
                    missing = party - covered
                    status_vi = "đã xác nhận" if stay.get("booking_status") == "CONFIRMED" else "hiện có"
                    coverage_warnings.append(
                        f"Lưu trú '{stay.get('name', 'lưu trú')}' ({status_vi}) chỉ đáp ứng {covered}/{party} khách "
                        f"(còn thiếu chỗ cho {missing} khách chưa có chi phí bổ sung)."
                    )
        existing.append(stay)

    active_existing = [s for s in existing if s.get("booking_status") != "CANCELLED"]
    has_manual_hotel_events = any(
        ev.get("event_type") in ("HOTEL_CHECKIN", "HOTEL_CHECKOUT") for ev in existing_fixed_events
    )
    has_manual_be02_schedule = (
        not existing
        and bool(existing_fixed_events)
        and not any(str(ev.get("event_id") or "").startswith("logi:") for ev in existing_fixed_events)
        and accommodation_required is None
        and prefs.get("auto_recommend_accommodation") is not True
    )

    # A06: Explicitly no accommodation needed.
    if accommodation_required is False:
        return AccommodationRecommendationResult(status="NOT_REQUIRED", accommodations=[], nights=0)

    # A08 & A09: User already provided accommodation (selected, CONFIRMED, or previously suggested) or manual BE-02 events.
    if existing or has_manual_hotel_events or has_manual_be02_schedule:
        return AccommodationRecommendationResult(
            status="USER_PROVIDED_KEPT",
            accommodations=existing,
            warnings=coverage_warnings,
            nights=int(active_existing[0].get("nights") or 0) if active_existing else 0,
        )

    if prefs.get("auto_recommend_accommodation") is False:
        return AccommodationRecommendationResult(status="USER_PROVIDED_KEPT", accommodations=existing, warnings=coverage_warnings, nights=0)

    # Compute actual lodging nights & validate check-in/check-out against transport boundaries (A07 & R03).
    base_eval = evaluate_stay_window(
        start_date=start_date,
        end_date=end_date,
        outbound_arrival_at=outbound_arrival_at,
        return_departure_at=return_departure_at,
        return_meeting_at=return_meeting_at,
        outbound_buffer_after_mins=outbound_buffer_after_mins,
    )
    if base_eval.conflict_reason:
        return AccommodationRecommendationResult(
            status="SCHEDULE_CONFLICT",
            accommodations=existing,
            warnings=[*coverage_warnings, base_eval.conflict_reason],
            nights=0,
        )
    ci_dt, co_dt, nights = base_eval.checkin_at, base_eval.checkout_at, base_eval.nights
    if nights < 1 or ci_dt is None or co_dt is None:
        return AccommodationRecommendationResult(status="NO_NIGHTS_NEEDED", accommodations=existing, warnings=coverage_warnings, nights=0)

    # Build sightseeing centroid for distance ranking (optional).
    anchors = [coords for p in sightseeing_places if (coords := _coordinates(p)) is not None]
    centroid = (
        (sum(a[0] for a in anchors) / len(anchors), sum(a[1] for a in anchors) / len(anchors))
        if anchors
        else None
    )

    ref_list = reference_entries if reference_entries is not None else load_accommodation_reference()
    ref_by_id = {str(r.get("place_id")): r for r in ref_list if r.get("place_id")}
    dest_token = (destination_city or "").split(",", 1)[0].strip().casefold()
    pref_type = str(prefs.get("preferred_accommodation_type") or "").strip().upper() or None
    pref_rooms = prefs.get("preferred_room_count")
    if isinstance(pref_rooms, bool) or not isinstance(pref_rooms, int) or pref_rooms < 1:
        pref_rooms = None
    pref_cap = prefs.get("preferred_room_capacity")
    if isinstance(pref_cap, bool) or not isinstance(pref_cap, int) or pref_cap < 1:
        pref_cap = None
    rem_budget = to_decimal_money(remaining_budget_vnd)

    # Candidate pool: strictly live verified DB Places matching destination & lodging metadata/reference (A10!).
    candidate_ids: list[str] = []
    seen: set[str] = set()
    # First inspect reference entries that ACTUALLY exist and are verified in DB.
    for pid in ref_by_id:
        place = db_places_by_id.get(pid)
        if place is not None and getattr(place, "verification_status", None) == "verified":
            p_city = str(getattr(place, "city", None) or "").strip().casefold()
            if not dest_token or not p_city or dest_token in p_city or p_city in dest_token:
                candidate_ids.append(pid)
                seen.add(pid)
    # Also consider any other verified DB lodging Place not listed in accommodation_reference.json.
    for pid, place in db_places_by_id.items():
        if pid in seen or getattr(place, "verification_status", None) != "verified":
            continue
        p_city = str(getattr(place, "city", None) or "").strip().casefold()
        if dest_token and p_city and dest_token not in p_city and p_city not in dest_token:
            continue
        if is_lodging_price_metadata(place):
            candidate_ids.append(pid)
            seen.add(pid)

    if not candidate_ids:
        return AccommodationRecommendationResult(
            status="NO_CANDIDATE",
            accommodations=existing,
            warnings=["Chưa có dữ liệu nơi lưu trú đã xác minh trong cơ sở dữ liệu cho điểm đến này; bạn có thể tự nhập nơi lưu trú."],
            nights=nights,
        )

    scored: list[tuple[tuple[Any, ...], dict[str, Any], dict[str, Any]]] = []
    capacity_rejected_count = 0
    capacity_rejected_max_per_unit = 0
    unknown_capacity_skipped_count = 0

    for pid in candidate_ids:
        place = db_places_by_id[pid]
        ref = ref_by_id.get(pid) or {}
        raw_cap = ref.get("capacity_guests")
        cap = raw_cap if (isinstance(raw_cap, int) and not isinstance(raw_cap, bool) and raw_cap >= 1) else pref_cap
        ci_t, co_t = _parse_checkin_checkout_times(ref.get("checkin_checkout_note"))
        stay_eval = evaluate_stay_window(
            start_date=start_date,
            end_date=end_date,
            outbound_arrival_at=outbound_arrival_at,
            return_departure_at=return_departure_at,
            return_meeting_at=return_meeting_at,
            outbound_buffer_after_mins=outbound_buffer_after_mins,
            checkin_time=ci_t,
            checkout_time=co_t,
        )
        if stay_eval.conflict_reason or stay_eval.nights < 1 or stay_eval.checkin_at is None or stay_eval.checkout_at is None:
            continue
        stay_ci, stay_co, stay_nights = stay_eval.checkin_at, stay_eval.checkout_at, stay_eval.nights

        pm = getattr(place, "price_metadata", None)
        is_whole = isinstance(pm, Mapping) and (
            pm.get("price_type") == "whole_unit_rate"
            or pm.get("unit") in ("per_whole_unit_per_night", "per_unit_night")
        )

        if is_whole:
            pricing_mode = "PER_WHOLE_UNIT_PER_NIGHT"
            if pref_rooms is not None:
                units_needed = pref_rooms
            elif cap is not None:
                # A03/A04: e.g. homestay_dalat_006 has capacity 4 -> 6 guests needs ceil(6/4) = 2 units!
                units_needed = math.ceil(party / cap)
            else:
                units_needed = 1
            known_total_capacity = (units_needed * cap) if cap is not None else None
            if known_total_capacity is not None and known_total_capacity < party:
                capacity_rejected_count += 1
                if cap is not None:
                    capacity_rejected_max_per_unit = max(capacity_rejected_max_per_unit, cap)
                continue
            if known_total_capacity is None and pref_rooms is not None and party > pref_rooms:
                # Never assume unknown whole-unit capacity is sufficient when user requested a fixed unit count for multiple guests.
                unknown_capacity_skipped_count += 1
                continue
            cost_est = estimate_place_cost(
                place,
                party_size=party,
                nights=stay_nights,
                unit_count=units_needed,
                unit_capacity=cap,
            )
            rooms_for_payload = None
            units_for_payload = units_needed
        else:
            pricing_mode = "PER_ROOM_PER_NIGHT"
            rooms_needed = pref_rooms if pref_rooms is not None else (math.ceil(party / cap) if cap is not None else None)
            known_total_capacity = (rooms_needed * cap) if (rooms_needed is not None and cap is not None) else None
            if known_total_capacity is not None and known_total_capacity < party:
                capacity_rejected_count += 1
                if cap is not None:
                    capacity_rejected_max_per_unit = max(capacity_rejected_max_per_unit, cap)
                continue
            if known_total_capacity is None and pref_rooms is not None and party > pref_rooms:
                # Never assume unknown room capacity is sufficient when user requested a fixed room count for multiple guests.
                unknown_capacity_skipped_count += 1
                continue
            cost_est = estimate_place_cost(
                place,
                party_size=party,
                nights=stay_nights,
                room_count=rooms_needed,
                room_capacity=cap,
            )
            rooms_for_payload = rooms_needed
            units_for_payload = None

        coords = _coordinates(place)
        has_gps = coords is not None
        dist_km = round(haversine_km(centroid, coords), 2) if (centroid is not None and coords is not None) else None
        acc_type = _infer_accommodation_type(getattr(place, "category", None) or ref.get("source_category"))
        type_mismatch = 1 if (pref_type and acc_type != pref_type) else 0
        unknown_cap_penalty = 1 if (known_total_capacity is None and party > 1) else 0

        # Prioritize candidates with clear bounded/exact pricing & valid GPS over incomplete/lower-bound ones.
        price_rank = (
            0
            if (cost_est.known_exact is not None or (cost_est.is_range and cost_est.min_total is not None and cost_est.max_total is not None))
            else (1 if cost_est.is_lower_bound and cost_est.min_total is not None else 2)
        )
        # Budget fit check against remaining budget (after transport).
        if rem_budget is not None and cost_est.min_total is not None:
            over_min = 1 if cost_est.min_total > rem_budget else 0
            over_max = 1 if (cost_est.max_total is not None and cost_est.max_total > rem_budget) else 0
        else:
            over_min = 0
            over_max = 1

        # Prefer known-sufficient options without capacity warnings; never let unknown capacity outrank known sufficient.
        cap_warning_penalty = (
            1
            if (
                unknown_cap_penalty
                or any(("sức chứa" in w.lower() or "không đủ cho" in w.lower()) for w in cost_est.warnings)
            )
            else 0
        )
        min_cost_val = float(cost_est.min_total) if cost_est.min_total is not None else float("inf")
        rating = float(getattr(place, "rating_score", 0) or 0)

        sort_key = (
            unknown_cap_penalty,
            price_rank,
            0 if has_gps else 1,
            cap_warning_penalty,
            type_mismatch,
            over_min,
            over_max,
            min_cost_val,
            dist_km if dist_km is not None else float("inf"),
            -rating,
            str(pid),
        )

        # Accommodation payload ready for normalize_accommodations()!
        stay_payload: dict[str, Any] = {
            "accommodation_id": f"auto-stay-{pid}",
            "place_id": pid,
            "accommodation_type": acc_type,
            "name": getattr(place, "name", None) or ref.get("name") or pid,
            "address": getattr(place, "address", None) or ref.get("address"),
            "latitude": coords[0] if coords else None,
            "longitude": coords[1] if coords else None,
            "checkin_at": stay_ci.isoformat(),
            "checkout_at": stay_co.isoformat(),
            "room_count": pref_rooms if not is_whole else None,
            "room_capacity": cap,
            "unit_count": units_for_payload,
            "pricing_mode": pricing_mode,
            "guest_count": party_size,
            "nights": stay_nights,
            "booking_status": "NOT_BOOKED",
            "selection_state": "SUGGESTED",
            "data_source": "CATALOG",
            "verification_status": "UNVERIFIED",
            "source_url": ref.get("source_url"),
            "notes": "",
        }
        alt_summary: dict[str, Any] = {
            "place_id": pid,
            "name": stay_payload["name"],
            "accommodation_type": acc_type,
            "address": stay_payload["address"],
            "has_gps": has_gps,
            "distance_to_activities_km": dist_km,
            "pricing_mode": pricing_mode,
            "room_count": rooms_for_payload,
            "unit_count": units_for_payload,
            "room_capacity": cap,
            "nights": stay_nights,
            "cost_estimate": cost_est.as_public_dict(),
            "source_url": ref.get("source_url"),
            "booking_status": "NOT_BOOKED",
            "selection_state": "SUGGESTED",
            "verification_status": "UNVERIFIED",
            "availability_verified": False,
            "price_verified": False,
        }
        scored.append((sort_key, stay_payload, alt_summary))

    if not scored:
        if capacity_rejected_count > 0 or unknown_capacity_skipped_count > 0:
            req_rooms_label = pref_rooms if pref_rooms is not None else 1
            suggested_rooms = (
                math.ceil(party / capacity_rejected_max_per_unit)
                if capacity_rejected_max_per_unit >= 1
                else max(2, req_rooms_label + 1)
            )
            if capacity_rejected_max_per_unit >= 1:
                cap_msg = (
                    f"Các nơi lưu trú phù hợp hiện có sức chứa tối đa {capacity_rejected_max_per_unit} khách mỗi phòng/căn "
                    f"nên {req_rooms_label} phòng chưa đủ chỗ cho {party} khách. "
                    f"Bạn vui lòng chọn {suggested_rooms} phòng hoặc đổi nơi lưu trú khác."
                )
            else:
                cap_msg = (
                    f"Chưa tìm thấy nơi lưu trú có sức chứa xác minh đủ cho {party} khách với {req_rooms_label} phòng đã chọn. "
                    f"Bạn vui lòng chọn {suggested_rooms} phòng hoặc đổi nơi lưu trú khác."
                )
            return AccommodationRecommendationResult(
                status="INSUFFICIENT_CAPACITY",
                accommodations=[],
                warnings=[*coverage_warnings, cap_msg],
                nights=nights,
                reason_code="ACCOMMODATION_CAPACITY_INSUFFICIENT",
                recommended_rooms=suggested_rooms,
            )
        return AccommodationRecommendationResult(
            status="NO_CANDIDATE",
            accommodations=[],
            warnings=["Chưa tìm thấy cơ sở lưu trú phù hợp cho khoảng thời gian của chuyến đi."],
            nights=nights,
        )

    scored.sort(key=lambda entry: entry[0])
    _, primary_payload, primary_alt = scored[0]
    alternatives = [entry[2] for entry in scored[1:3]]

    warnings = [
        *base_eval.warnings,
        "Đề xuất nơi lưu trú chỉ mang tính tham khảo từ danh mục đã xác minh; chưa xác minh tình trạng phòng trống và giá thực tế. "
        "Không mặc định dịch vụ gửi hành lý, nhận phòng sớm hoặc trả phòng muộn.",
    ]
    if rem_budget is not None:
        min_tot = primary_alt["cost_estimate"].get("min_total")
        if min_tot is not None and Decimal(str(min_tot)) > rem_budget:
            warnings.append(
                "Chi phí lưu trú tối thiểu vượt phần ngân sách còn lại sau di chuyển; cân nhắc tăng ngân sách hoặc chọn phương án tiết kiệm hơn."
            )

    return AccommodationRecommendationResult(
        status="RECOMMENDED",
        accommodations=[primary_payload],
        alternatives=alternatives,
        warnings=warnings,
        nights=nights,
    )
