"""BE-03 Transportation, Accommodation, Booking, Budget & Checklist management.

Provides:
- Independent outbound/return transport normalization & validation (Asia/Ho_Chi_Minh).
- Accommodation normalization & validation (catalog or USER_PROVIDED, no fake Place rows).
- Stable deterministic synchronization with BE-02 fixed_events (no duplicates).
- Grounded accommodation recommendations from verified catalog places (max 3, never fabricated).
- Single-source-of-truth booking status & chatbot-safe snapshot (compatible with assistant_service.py).
- Exact Decimal trip budget summary separating tickets, transport, accommodation & actual expenses.
- Non-destructive checklist merging preserving user items and checked states.
- Transfer route checks between arrival hub, accommodation and sightseeing stops.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Literal

from app.modules.planning.budget_planner import CENT, allocate_budget, money
from app.modules.planning.place_cost_service import (
    build_budget_status_message,
    estimate_itinerary_stop_cost,
    estimate_place_cost,
    to_decimal_money,
)
from app.modules.planning.schedule_constraints import LOCAL_TZ, ResolvedSchedule
from app.modules.recommendation.reranker import can_repeat_across_days
from app.modules.tool_usage.maps_service import estimate_route, haversine_km

LOGISTICS_META_KEY = "_logistics"
LOGISTICS_META_VERSION = 1
LOGISTICS_EVENT_PREFIX = "logi:"
LOGISTICS_CHECKLIST_PREFIX = "logi_"
BUDGET_RESERVES_META_KEY = "_budget_reserves"
BUDGET_RESERVES_META_VERSION = 1
_MAX_RESERVE_VND = Decimal("9999999999.99")
_FOOD_CATEGORY_TOKENS = (
    "food",
    "ẩm thực",
    "nhà hàng",
    "restaurant",
    "eatery",
    "quán ăn",
    "quán nướng",
    "lẩu",
    "quán chay",
    "sushi",
    "pizza",
)
_CAFE_SHOPPING_TOKENS = ("cà phê", "cafe", "café", "coffee", "shopping", "mua sắm")

TRANSPORT_DIRECTIONS = ("OUTBOUND", "RETURN")
TRANSPORT_MODES = ("BUS", "FLIGHT", "TRAIN", "PRIVATE_CAR", "MOTORBIKE", "OTHER", "UNDECIDED")
ACCOMMODATION_TYPES = ("HOTEL", "HOMESTAY", "HOSTEL", "RESORT", "VILLA", "BUNGALOW", "OTHER")
BOOKING_STATUSES = ("UNKNOWN", "NOT_BOOKED", "PENDING", "CONFIRMED", "CANCELLED", "NOT_REQUIRED")
SELECTION_STATES = ("SUGGESTED", "USER_SELECTED", "USER_CONFIRMED")
DATA_SOURCES = ("CATALOG", "USER_PROVIDED", "USER_CONFIRMED", "AI_SUGGESTED", "ESTIMATED", "UNKNOWN")
VERIFICATION_STATUSES = ("VERIFIED", "UNVERIFIED", "USER_CONFIRMED", "ESTIMATED", "UNKNOWN")

TransportDirection = Literal["OUTBOUND", "RETURN"]
TransportMode = Literal["BUS", "FLIGHT", "TRAIN", "PRIVATE_CAR", "MOTORBIKE", "OTHER", "UNDECIDED"]
AccommodationType = Literal["HOTEL", "HOMESTAY", "HOSTEL", "RESORT", "VILLA", "BUNGALOW", "OTHER"]
BookingStatus = Literal["UNKNOWN", "NOT_BOOKED", "PENDING", "CONFIRMED", "CANCELLED", "NOT_REQUIRED"]
SelectionState = Literal["SUGGESTED", "USER_SELECTED", "USER_CONFIRMED"]
DataSource = Literal["CATALOG", "USER_PROVIDED", "USER_CONFIRMED", "AI_SUGGESTED", "ESTIMATED", "UNKNOWN"]
VerificationStatus = Literal["VERIFIED", "UNVERIFIED", "USER_CONFIRMED", "ESTIMATED", "UNKNOWN"]

_MODE_LABELS_VI = {
    "BUS": "xe khách",
    "FLIGHT": "máy bay",
    "TRAIN": "tàu hỏa",
    "PRIVATE_CAR": "ô tô cá nhân",
    "MOTORBIKE": "xe máy",
    "OTHER": "phương tiện khác",
    "UNDECIDED": "phương tiện chưa chốt",
}

_MODE_TO_ASSISTANT_KIND = {
    "BUS": "bus",
    "FLIGHT": "flight",
    "TRAIN": "train",
    "PRIVATE_CAR": "private_car",
    "MOTORBIKE": "motorbike",
    "OTHER": "other",
    "UNDECIDED": "undecided",
}


def _parse_optional_dt(value: Any, field_name: str) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"{field_name} không đúng định dạng ISO-8601.") from exc
    elif isinstance(value, datetime):
        dt = value
    else:
        raise ValueError(f"{field_name} phải là thời gian hợp lệ.")
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{field_name} phải có múi giờ rõ ràng (ví dụ +07:00).")
    return dt.astimezone(LOCAL_TZ)


def _optional_money(value: Any, field_name: str) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field_name} không hợp lệ.")
    try:
        return money(value)
    except ValueError as exc:
        raise ValueError(f"{field_name} phải là số tiền không âm hợp lệ.") from exc


def _optional_coord(lat: Any, lng: Any, label: str) -> tuple[float | None, float | None]:
    if lat is None and lng is None:
        return None, None
    if lat is None or lng is None:
        raise ValueError(f"{label} phải có đủ cả vĩ độ và kinh độ.")
    if isinstance(lat, bool) or isinstance(lng, bool):
        raise ValueError(f"Tọa độ {label} không hợp lệ.")
    try:
        la, lo = float(lat), float(lng)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Tọa độ {label} không hợp lệ.") from exc
    if not (math.isfinite(la) and math.isfinite(lo) and -90 <= la <= 90 and -180 <= lo <= 180):
        raise ValueError(f"Tọa độ {label} vượt phạm vi GPS hợp lệ.")
    return la, lo


def _clean_str(value: Any, max_len: int = 255) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text[:max_len]


def _money_str(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return str(value.quantize(CENT, rounding=ROUND_HALF_UP))


def _money_float(value: Decimal | None) -> float | None:
    if value is None:
        return None
    return float(value.quantize(CENT, rounding=ROUND_HALF_UP))


def _is_lodging_place(place: Any) -> bool:
    if can_repeat_across_days(place):
        return True
    category = str(getattr(place, "category", None) or (place.get("category") if isinstance(place, Mapping) else "") or "").lower()
    return any(tok in category for tok in ("stay", "hotel", "homestay", "hostel", "resort", "villa", "bungalow", "lưu trú", "khách sạn", "nhà nghỉ"))


def _infer_accommodation_type(category: str | None) -> AccommodationType:
    text = (category or "").lower()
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
            return acc_type  # type: ignore[return-value]
    return "HOMESTAY" if "stay" in text else "OTHER"


def normalize_transport_legs(
    raw_legs: Sequence[Any] | None,
    *,
    start_date: date,
    end_date: date,
    default_party_size: int,
) -> list[dict[str, Any]]:
    """Validate and normalize independent outbound/return transport legs."""
    if not raw_legs:
        return []
    if len(raw_legs) > 20:
        raise ValueError("Số lượng chặng phương tiện vượt quá giới hạn 20.")

    trip_start = datetime.combine(start_date, time.min, tzinfo=LOCAL_TZ)
    trip_end = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=LOCAL_TZ)
    seen_ids: set[str] = set()
    normalized: list[dict[str, Any]] = []

    for idx, raw in enumerate(raw_legs):
        item = raw.model_dump() if hasattr(raw, "model_dump") else dict(raw)
        direction = item.get("direction")
        if direction not in TRANSPORT_DIRECTIONS:
            raise ValueError(f"Chiều di chuyển không hợp lệ: {direction}.")
        transport_mode = item.get("transport_mode", "UNDECIDED")
        if transport_mode not in TRANSPORT_MODES:
            raise ValueError(f"Phương tiện không được hỗ trợ: {transport_mode}.")

        tid = _clean_str(item.get("transport_id"), 64) or f"{direction.lower()}-{idx + 1}"
        if tid in seen_ids:
            raise ValueError(f"Trùng transport_id '{tid}'.")
        seen_ids.add(tid)

        dep_at = _parse_optional_dt(item.get("departure_at"), f"departure_at ({tid})")
        arr_at = _parse_optional_dt(item.get("arrival_at"), f"arrival_at ({tid})")
        meet_at = _parse_optional_dt(item.get("meeting_at"), f"meeting_at ({tid})")

        if (dep_at is None) != (arr_at is None):
            raise ValueError(f"Chặng '{tid}': nếu đã nhập giờ khởi hành hoặc giờ đến thì cần đủ cả hai.")
        if dep_at is not None and arr_at is not None:
            if dep_at >= arr_at:
                raise ValueError(f"Chặng '{tid}': giờ khởi hành (departure_at) phải trước giờ đến (arrival_at).")
            if dep_at < trip_start or arr_at > trip_end:
                raise ValueError(f"Chặng '{tid}': thời gian di chuyển nằm ngoài phạm vi ngày của chuyến đi.")
        if meet_at is not None:
            if meet_at < trip_start or meet_at > trip_end:
                raise ValueError(f"Chặng '{tid}': giờ tập trung (meeting_at) nằm ngoài phạm vi chuyến đi.")
            if dep_at is not None and meet_at > dep_at:
                raise ValueError(f"Chặng '{tid}': giờ tập trung (meeting_at) không được muộn hơn giờ khởi hành (departure_at).")

        passenger_raw = item.get("passenger_count")
        if passenger_raw is None:
            passenger_count = max(1, int(default_party_size))
        else:
            if isinstance(passenger_raw, bool) or not isinstance(passenger_raw, int) or passenger_raw < 1 or passenger_raw > 100:
                raise ValueError(f"Chặng '{tid}': số hành khách (passenger_count) phải từ 1 đến 100.")
            passenger_count = passenger_raw

        price_per_person = _optional_money(item.get("price_per_person"), f"price_per_person ({tid})")
        price_min_person = _optional_money(item.get("price_min_per_person"), f"price_min_per_person ({tid})")
        price_max_person = _optional_money(item.get("price_max_per_person"), f"price_max_per_person ({tid})")
        if (price_min_person is None) != (price_max_person is None):
            raise ValueError(
                f"Chặng '{tid}': cần cung cấp đủ cả price_min_per_person và price_max_per_person khi nhập khoảng giá vé."
            )
        if price_min_person is not None and price_max_person is not None and price_max_person < price_min_person:
            raise ValueError(f"Chặng '{tid}': price_max_per_person không được nhỏ hơn price_min_per_person.")
        explicit_total = _optional_money(item.get("total_cost"), f"total_cost ({tid})")

        total_cost: Decimal | None = None
        total_cost_min: Decimal | None = None
        total_cost_max: Decimal | None = None
        cost_status = "UNKNOWN"
        if explicit_total is not None:
            total_cost = explicit_total
            total_cost_min = explicit_total
            total_cost_max = explicit_total
            cost_status = "CONFIRMED_MANUAL"
        elif price_per_person is not None:
            total_cost = (price_per_person * Decimal(passenger_count)).quantize(CENT, rounding=ROUND_HALF_UP)
            total_cost_min = total_cost
            total_cost_max = total_cost
            cost_status = "EXACT"
        elif price_min_person is not None and price_max_person is not None:
            total_cost_min = (price_min_person * Decimal(passenger_count)).quantize(CENT, rounding=ROUND_HALF_UP)
            total_cost_max = (price_max_person * Decimal(passenger_count)).quantize(CENT, rounding=ROUND_HALF_UP)
            if total_cost_min == total_cost_max:
                total_cost = total_cost_min
                cost_status = "EXACT"
            else:
                total_cost = None
                cost_status = "RANGE"

        booking_status = item.get("booking_status", "UNKNOWN")
        if booking_status not in BOOKING_STATUSES:
            raise ValueError(f"Trạng thái đặt chỗ không hợp lệ: {booking_status}.")
        selection_state = item.get("selection_state", "USER_SELECTED")
        if selection_state not in SELECTION_STATES:
            raise ValueError(f"Trạng thái lựa chọn không hợp lệ: {selection_state}.")
        data_source = item.get("data_source", "USER_PROVIDED")
        if data_source not in DATA_SOURCES:
            raise ValueError(f"Nguồn dữ liệu không hợp lệ: {data_source}.")
        verification_status = item.get("verification_status", "UNVERIFIED")
        if verification_status not in VERIFICATION_STATUSES:
            raise ValueError(f"Trạng thái xác minh không hợp lệ: {verification_status}.")

        # Safety rule L15/L40: AI suggestions NEVER auto-confirm a booking or verify prices.
        if selection_state == "SUGGESTED" or data_source == "AI_SUGGESTED":
            if booking_status == "CONFIRMED":
                raise ValueError(f"Chặng '{tid}': gợi ý từ hệ thống/AI không thể tự đặt trạng thái CONFIRMED.")
            if verification_status == "VERIFIED":
                verification_status = "UNVERIFIED"

        if booking_status == "CONFIRMED" and selection_state == "USER_SELECTED":
            selection_state = "USER_CONFIRMED"
        booking_status_source = "USER_CONFIRMED" if booking_status == "CONFIRMED" else ("USER_PROVIDED" if booking_status != "UNKNOWN" else "UNKNOWN")
        if booking_status == "CONFIRMED" and verification_status in ("UNVERIFIED", "UNKNOWN"):
            verification_status = "USER_CONFIRMED"

        dep_lat, dep_lng = _optional_coord(item.get("departure_latitude"), item.get("departure_longitude"), f"điểm đi {tid}")
        arr_lat, arr_lng = _optional_coord(item.get("arrival_latitude"), item.get("arrival_longitude"), f"điểm đến {tid}")

        meet_dur = item.get("meeting_duration_mins", 30)
        if isinstance(meet_dur, bool) or not isinstance(meet_dur, int) or not 5 <= meet_dur <= 180:
            raise ValueError(f"Chặng '{tid}': meeting_duration_mins phải từ 5 đến 180 phút.")
        buf_before = item.get("buffer_before_mins", 0)
        buf_after = item.get("buffer_after_mins", 0)
        for bf_name, bf_val in (("buffer_before_mins", buf_before), ("buffer_after_mins", buf_after)):
            if isinstance(bf_val, bool) or not isinstance(bf_val, int) or not 0 <= bf_val <= 240:
                raise ValueError(f"Chặng '{tid}': {bf_name} phải từ 0 đến 240 phút.")

        if dep_at is not None and arr_at is not None:
            schedule_status = (
                "ESTIMATED"
                if (data_source in ("ESTIMATED", "CATALOG") or selection_state == "SUGGESTED" or verification_status == "ESTIMATED")
                else "CONFIRMED_TIMES"
            )
        else:
            schedule_status = "NEEDS_SCHEDULE_INFO"

        meeting_time_source = _clean_str(item.get("meeting_time_source"), 32)
        if meeting_time_source is None and meet_at is not None:
            meeting_time_source = "SYSTEM_SUGGESTED" if selection_state == "SUGGESTED" else "USER_PROVIDED"

        req_dep_time = _clean_str(item.get("requested_departure_time"), 5)
        cat_dep_time = _clean_str(item.get("catalog_departure_time"), 5)
        if cat_dep_time is None and dep_at is not None and data_source == "CATALOG":
            cat_dep_time = dep_at.strftime("%H:%M")
        time_mismatch = bool(
            item.get("schedule_time_mismatch")
            or (req_dep_time is not None and cat_dep_time is not None and req_dep_time != cat_dep_time)
        )

        normalized.append({
            "transport_id": tid,
            "direction": direction,
            "transport_mode": transport_mode,
            "provider_name": _clean_str(item.get("provider_name"), 120),
            "service_name": _clean_str(item.get("service_name"), 120),
            "departure_location": _clean_str(item.get("departure_location"), 255),
            "arrival_location": _clean_str(item.get("arrival_location"), 255),
            "departure_latitude": dep_lat,
            "departure_longitude": dep_lng,
            "arrival_latitude": arr_lat,
            "arrival_longitude": arr_lng,
            "departure_at": dep_at.isoformat() if dep_at else None,
            "arrival_at": arr_at.isoformat() if arr_at else None,
            "requested_departure_time": req_dep_time,
            "catalog_departure_time": cat_dep_time,
            "schedule_time_mismatch": time_mismatch,
            "meeting_location": _clean_str(item.get("meeting_location"), 255),
            "meeting_at": meet_at.isoformat() if meet_at else None,
            "meeting_duration_mins": meet_dur,
            "meeting_time_source": meeting_time_source,
            "buffer_before_mins": buf_before,
            "buffer_after_mins": buf_after,
            "passenger_count": passenger_count,
            "price_per_person": _money_str(price_per_person),
            "price_min_per_person": _money_str(price_min_person),
            "price_max_per_person": _money_str(price_max_person),
            "total_cost": _money_str(total_cost),
            "total_cost_min": _money_str(total_cost_min),
            "total_cost_max": _money_str(total_cost_max),
            "cost_status": cost_status,
            "currency": _clean_str(item.get("currency"), 10) or "VND",
            "booking_status": booking_status,
            "booking_status_source": booking_status_source,
            "selection_state": selection_state,
            "data_source": data_source,
            "verification_status": verification_status,
            "schedule_status": schedule_status,
            "lookup_url": _clean_str(item.get("lookup_url"), 500),
            "checked_at": _clean_str(item.get("checked_at"), 64),
            "source_name": _clean_str(item.get("source_name"), 120),
            "notes": _clean_str(item.get("notes"), 1000) or "",
        })
    return normalized


def normalize_accommodations(
    raw_stays: Sequence[Any] | None,
    *,
    start_date: date,
    end_date: date,
    default_party_size: int,
    catalog_places: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Validate and normalize trip accommodations without creating fake Place records."""
    if not raw_stays:
        return []
    if len(raw_stays) > 20:
        raise ValueError("Số lượng nơi lưu trú vượt quá giới hạn 20.")

    trip_start = datetime.combine(start_date, time.min, tzinfo=LOCAL_TZ)
    trip_end = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=LOCAL_TZ)
    seen_ids: set[str] = set()
    catalog = catalog_places or {}
    normalized: list[dict[str, Any]] = []

    for idx, raw in enumerate(raw_stays):
        item = raw.model_dump() if hasattr(raw, "model_dump") else dict(raw)
        aid = _clean_str(item.get("accommodation_id"), 64) or f"stay-{idx + 1}"
        if aid in seen_ids:
            raise ValueError(f"Trùng accommodation_id '{aid}'.")
        seen_ids.add(aid)

        place_id = _clean_str(item.get("place_id"), 64)
        catalog_place = catalog.get(place_id) if place_id else None

        acc_type = item.get("accommodation_type")
        if acc_type is None:
            acc_type = _infer_accommodation_type(getattr(catalog_place, "category", None)) if catalog_place else "OTHER"
        if acc_type not in ACCOMMODATION_TYPES:
            raise ValueError(f"Loại lưu trú không được hỗ trợ: {acc_type}.")

        name = _clean_str(item.get("name"), 255) or (_clean_str(getattr(catalog_place, "name", None), 255) if catalog_place else None)
        if not name:
            raise ValueError(f"Nơi lưu trú '{aid}' cần có tên.")

        address = _clean_str(item.get("address"), 500) or (_clean_str(getattr(catalog_place, "address", None), 500) if catalog_place else None)
        raw_lat = item.get("latitude") if item.get("latitude") is not None else (getattr(catalog_place, "latitude", None) if catalog_place else None)
        raw_lng = item.get("longitude") if item.get("longitude") is not None else (getattr(catalog_place, "longitude", None) if catalog_place else None)
        lat, lng = _optional_coord(raw_lat, raw_lng, f"lưu trú {aid}")

        checkin_at = _parse_optional_dt(item.get("checkin_at"), f"checkin_at ({aid})")
        checkout_at = _parse_optional_dt(item.get("checkout_at"), f"checkout_at ({aid})")
        luggage_drop_at = _parse_optional_dt(item.get("luggage_drop_at"), f"luggage_drop_at ({aid})")

        if (checkin_at is None) != (checkout_at is None):
            raise ValueError(f"Lưu trú '{aid}': cần có đủ cả checkin_at và checkout_at.")
        if checkin_at is not None and checkout_at is not None:
            if checkout_at <= checkin_at:
                raise ValueError(f"Lưu trú '{aid}': giờ trả phòng (checkout_at) phải sau giờ nhận phòng (checkin_at).")
            if checkin_at < trip_start or checkout_at > trip_end:
                raise ValueError(f"Lưu trú '{aid}': thời gian nhận/trả phòng nằm ngoài phạm vi ngày của chuyến đi.")
        if luggage_drop_at is not None:
            if luggage_drop_at < trip_start or luggage_drop_at > trip_end:
                raise ValueError(f"Lưu trú '{aid}': thời gian gửi hành lý nằm ngoài phạm vi chuyến đi.")
            if checkin_at is not None and luggage_drop_at > checkin_at:
                raise ValueError(f"Lưu trú '{aid}': thời gian gửi hành lý không thể sau giờ nhận phòng.")

        raw_room_count = item.get("room_count")
        if raw_room_count is not None:
            if isinstance(raw_room_count, bool) or not isinstance(raw_room_count, int) or not 1 <= raw_room_count <= 50:
                raise ValueError(f"Lưu trú '{aid}': số phòng (room_count) phải từ 1 đến 50.")

        raw_room_capacity = item.get("room_capacity")
        if raw_room_capacity is not None:
            if isinstance(raw_room_capacity, bool) or not isinstance(raw_room_capacity, int) or not 1 <= raw_room_capacity <= 50:
                raise ValueError(f"Lưu trú '{aid}': sức chứa mỗi phòng/căn (room_capacity) phải từ 1 đến 50.")

        raw_unit_count = item.get("unit_count")
        if raw_unit_count is not None:
            if isinstance(raw_unit_count, bool) or not isinstance(raw_unit_count, int) or not 1 <= raw_unit_count <= 20:
                raise ValueError(f"Lưu trú '{aid}': số căn (unit_count) phải từ 1 đến 20.")

        guest_raw = item.get("guest_count")
        if guest_raw is None:
            guest_count = max(1, int(default_party_size))
        else:
            if isinstance(guest_raw, bool) or not isinstance(guest_raw, int) or not 1 <= guest_raw <= 100:
                raise ValueError(f"Lưu trú '{aid}': số khách (guest_count) phải từ 1 đến 100.")
            guest_count = guest_raw

        # Calculate nights strictly from local Vietnam calendar dates when checkin/checkout exist.
        raw_nights = item.get("nights")
        if checkin_at is not None and checkout_at is not None:
            cal_nights = (checkout_at.date() - checkin_at.date()).days
            nights: int | None = max(1, cal_nights) if cal_nights >= 1 else 1
        elif raw_nights is not None:
            if isinstance(raw_nights, bool) or not isinstance(raw_nights, int) or not 1 <= raw_nights <= 30:
                raise ValueError(f"Lưu trú '{aid}': số đêm (nights) phải từ 1 đến 30.")
            nights = raw_nights
        else:
            trip_nights = (end_date - start_date).days
            nights = trip_nights if trip_nights >= 1 else None

        price_per_room = _optional_money(item.get("price_per_room_per_night"), f"price_per_room_per_night ({aid})")
        price_per_unit = _optional_money(item.get("price_per_unit_per_night"), f"price_per_unit_per_night ({aid})")
        price_min_night = _optional_money(item.get("price_min_per_night"), f"price_min_per_night ({aid})")
        price_max_night = _optional_money(item.get("price_max_per_night"), f"price_max_per_night ({aid})")
        if (price_min_night is None) != (price_max_night is None):
            raise ValueError(
                f"Lưu trú '{aid}': cần cung cấp đủ cả price_min_per_night và price_max_per_night khi nhập khoảng giá."
            )
        if price_min_night is not None and price_max_night is not None and price_max_night < price_min_night:
            raise ValueError(f"Lưu trú '{aid}': price_max_per_night không được nhỏ hơn price_min_per_night.")
        explicit_total = _optional_money(item.get("total_cost"), f"total_cost ({aid})")

        raw_pricing_mode = item.get("pricing_mode")
        if raw_pricing_mode is not None and raw_pricing_mode not in ("PER_ROOM_PER_NIGHT", "PER_WHOLE_UNIT_PER_NIGHT"):
            raise ValueError(f"Lưu trú '{aid}': pricing_mode không hợp lệ: {raw_pricing_mode}.")
        catalog_pm = getattr(catalog_place, "price_metadata", None) if catalog_place is not None else None
        catalog_is_whole = isinstance(catalog_pm, Mapping) and (
            catalog_pm.get("price_type") == "whole_unit_rate"
            or catalog_pm.get("unit") in ("per_whole_unit_per_night", "per_unit_night")
        )
        catalog_is_room = isinstance(catalog_pm, Mapping) and (
            catalog_pm.get("price_type") == "room_rate"
            or catalog_pm.get("unit") in ("per_room_per_night", "per_room_night")
        )
        if raw_pricing_mode is not None:
            pricing_mode = raw_pricing_mode
        elif price_per_unit is not None or (catalog_is_whole and price_per_room is None):
            pricing_mode = "PER_WHOLE_UNIT_PER_NIGHT"
        else:
            pricing_mode = "PER_ROOM_PER_NIGHT"

        cost_warnings: list[str] = []
        total_cost: Decimal | None = None
        total_cost_min: Decimal | None = None
        total_cost_max: Decimal | None = None
        cost_status = "UNKNOWN"
        lower_bound_operator: str | None = None
        room_count: int | None = None
        unit_count: int | None = None
        room_count_source = "UNKNOWN"

        if pricing_mode == "PER_WHOLE_UNIT_PER_NIGHT":
            if raw_unit_count is not None:
                unit_count = raw_unit_count
                room_count_source = "USER_PROVIDED"
            elif raw_room_count is not None:
                unit_count = raw_room_count
                room_count_source = "USER_PROVIDED"
            else:
                unit_count = 1
                room_count_source = "DEFAULT_SINGLE_UNIT"
            room_count = unit_count
            if raw_room_capacity is not None and unit_count * raw_room_capacity < guest_count:
                cost_warnings.append(
                    f"Lưu trú '{name}': {unit_count} căn (sức chứa {raw_room_capacity} khách/căn = tối đa {unit_count * raw_room_capacity} khách) "
                    f"không đủ cho {guest_count} khách."
                )

            if explicit_total is not None:
                total_cost = explicit_total
                total_cost_min = explicit_total
                total_cost_max = explicit_total
                cost_status = "CONFIRMED_MANUAL"
            else:
                unit_rate_exact = price_per_unit if price_per_unit is not None else price_per_room
                if unit_rate_exact is not None and nights is not None:
                    total_cost = (unit_rate_exact * Decimal(unit_count) * Decimal(nights)).quantize(CENT, rounding=ROUND_HALF_UP)
                    total_cost_min = total_cost
                    total_cost_max = total_cost
                    cost_status = "EXACT"
                elif price_min_night is not None and price_max_night is not None and nights is not None:
                    factor = Decimal(unit_count) * Decimal(nights)
                    total_cost_min = (price_min_night * factor).quantize(CENT, rounding=ROUND_HALF_UP)
                    total_cost_max = (price_max_night * factor).quantize(CENT, rounding=ROUND_HALF_UP)
                    if total_cost_min == total_cost_max:
                        total_cost = total_cost_min
                        cost_status = "EXACT"
                    else:
                        total_cost = None
                        cost_status = "RANGE"
                elif catalog_place is not None and catalog_is_whole:
                    cat_est = estimate_place_cost(
                        catalog_place,
                        party_size=guest_count,
                        nights=nights,
                        unit_count=unit_count,
                        unit_capacity=raw_room_capacity,
                    )
                    for w in cat_est.warnings:
                        if w not in cost_warnings:
                            cost_warnings.append(w)
                    if cat_est.known_exact is not None:
                        total_cost = cat_est.known_exact
                        total_cost_min = cat_est.known_exact
                        total_cost_max = cat_est.known_exact
                        cost_status = "EXACT"
                    elif cat_est.is_range and cat_est.min_total is not None and cat_est.max_total is not None:
                        total_cost = None
                        total_cost_min = cat_est.min_total
                        total_cost_max = cat_est.max_total
                        cost_status = "RANGE"
                    elif cat_est.is_lower_bound and cat_est.min_total is not None:
                        total_cost = None
                        total_cost_min = cat_est.min_total
                        total_cost_max = None
                        cost_status = "LOWER_BOUND"
                        lower_bound_operator = cat_est.operator if cat_est.operator in (">", ">=") else None
                    elif cat_est.insufficient_data_reason:
                        cost_status = "INSUFFICIENT_DATA"
                elif (unit_rate_exact is not None or price_min_night is not None) and nights is None:
                    cost_status = "INSUFFICIENT_DATA"
                    cost_warnings.append(f"Lưu trú '{name}': thiếu số đêm lưu trú để tính tổng tiền thuê nguyên căn.")
        else:
            # PER_ROOM_PER_NIGHT (R01): distinguish user-provided room_count, capacity-derived room_count, and UNKNOWN!
            if raw_room_count is not None:
                room_count = raw_room_count
                room_count_source = "USER_PROVIDED"
                if raw_room_capacity is not None and room_count * raw_room_capacity < guest_count:
                    cost_warnings.append(
                        f"Lưu trú '{name}': {room_count} phòng (sức chứa {raw_room_capacity} khách/phòng = tối đa {room_count * raw_room_capacity} khách) "
                        f"không đủ cho {guest_count} khách."
                    )
            elif raw_room_capacity is not None:
                room_count = math.ceil(guest_count / raw_room_capacity)
                room_count_source = "DERIVED_FROM_CAPACITY"
            else:
                room_count = None
                room_count_source = "UNKNOWN"

            # NEVER multiply per-room nightly price by guest_count, and NEVER silently default room_count=1!
            if explicit_total is not None:
                total_cost = explicit_total
                total_cost_min = explicit_total
                total_cost_max = explicit_total
                cost_status = "CONFIRMED_MANUAL"
            elif price_per_room is not None:
                if room_count is not None and nights is not None:
                    total_cost = (price_per_room * Decimal(room_count) * Decimal(nights)).quantize(CENT, rounding=ROUND_HALF_UP)
                    total_cost_min = total_cost
                    total_cost_max = total_cost
                    cost_status = "EXACT"
                else:
                    cost_status = "INSUFFICIENT_DATA"
                    missing = []
                    if room_count is None:
                        missing.append("số phòng hoặc sức chứa mỗi phòng")
                    if nights is None:
                        missing.append("số đêm lưu trú")
                    cost_warnings.append(
                        f"Lưu trú '{name}': chưa đủ dữ liệu để tính tổng tiền phòng cho {guest_count} khách (thiếu {', '.join(missing)})."
                    )
            elif price_min_night is not None and price_max_night is not None:
                if room_count is not None and nights is not None:
                    factor = Decimal(room_count) * Decimal(nights)
                    total_cost_min = (price_min_night * factor).quantize(CENT, rounding=ROUND_HALF_UP)
                    total_cost_max = (price_max_night * factor).quantize(CENT, rounding=ROUND_HALF_UP)
                    if total_cost_min == total_cost_max:
                        total_cost = total_cost_min
                        cost_status = "EXACT"
                    else:
                        total_cost = None
                        cost_status = "RANGE"
                else:
                    cost_status = "INSUFFICIENT_DATA"
                    missing = []
                    if room_count is None:
                        missing.append("số phòng hoặc sức chứa mỗi phòng")
                    if nights is None:
                        missing.append("số đêm lưu trú")
                    cost_warnings.append(
                        f"Lưu trú '{name}': chưa đủ dữ liệu để tính khoảng tiền phòng cho {guest_count} khách (thiếu {', '.join(missing)})."
                    )
            elif catalog_place is not None and catalog_is_room:
                # R05: Fall back to catalog per_room_per_night price_metadata via estimate_place_cost()
                # without overriding user inputs, booking_status, price_verified, or availability_verified.
                cat_est = estimate_place_cost(
                    catalog_place,
                    party_size=guest_count,
                    nights=nights,
                    room_count=room_count,
                    room_capacity=raw_room_capacity,
                )
                for w in cat_est.warnings:
                    if w not in cost_warnings and not (
                        raw_room_count is not None
                        and raw_room_capacity is not None
                        and "sức chứa" in w.lower()
                        and any("không đủ" in existing.lower() for existing in cost_warnings)
                    ):
                        cost_warnings.append(w)
                if cat_est.known_exact is not None:
                    total_cost = cat_est.known_exact
                    total_cost_min = cat_est.known_exact
                    total_cost_max = cat_est.known_exact
                    cost_status = "EXACT"
                elif cat_est.is_range and cat_est.min_total is not None and cat_est.max_total is not None:
                    total_cost = None
                    total_cost_min = cat_est.min_total
                    total_cost_max = cat_est.max_total
                    cost_status = "RANGE"
                elif cat_est.is_lower_bound and cat_est.min_total is not None:
                    total_cost = None
                    total_cost_min = cat_est.min_total
                    total_cost_max = None
                    cost_status = "LOWER_BOUND"
                    lower_bound_operator = cat_est.operator if cat_est.operator in (">", ">=") else None
                elif cat_est.insufficient_data_reason:
                    cost_status = "INSUFFICIENT_DATA"

        booking_status = item.get("booking_status", "UNKNOWN")
        if booking_status not in BOOKING_STATUSES:
            raise ValueError(f"Trạng thái đặt phòng không hợp lệ: {booking_status}.")
        selection_state = item.get("selection_state", "USER_SELECTED")
        if selection_state not in SELECTION_STATES:
            raise ValueError(f"Trạng thái lựa chọn lưu trú không hợp lệ: {selection_state}.")
        default_source = "CATALOG" if catalog_place is not None else "USER_PROVIDED"
        data_source = item.get("data_source") or default_source
        if data_source not in DATA_SOURCES:
            raise ValueError(f"Nguồn dữ liệu lưu trú không hợp lệ: {data_source}.")
        if catalog_place is None and data_source == "CATALOG":
            data_source = "USER_PROVIDED"

        verification_status = item.get("verification_status", "UNVERIFIED")
        if verification_status not in VERIFICATION_STATUSES:
            raise ValueError(f"Trạng thái xác minh lưu trú không hợp lệ: {verification_status}.")

        # Safety rule L15/L40: suggestions NEVER auto-confirm booking or claim room availability/price verified.
        if selection_state == "SUGGESTED" or data_source == "AI_SUGGESTED":
            if booking_status == "CONFIRMED":
                raise ValueError(f"Lưu trú '{aid}': gợi ý chưa được người dùng xác nhận không thể ở trạng thái CONFIRMED.")
            if verification_status == "VERIFIED":
                verification_status = "UNVERIFIED"

        if booking_status == "CONFIRMED" and selection_state == "USER_SELECTED":
            selection_state = "USER_CONFIRMED"
        booking_status_source = "USER_CONFIRMED" if booking_status == "CONFIRMED" else ("USER_PROVIDED" if booking_status != "UNKNOWN" else "UNKNOWN")
        if booking_status == "CONFIRMED" and verification_status in ("UNVERIFIED", "UNKNOWN"):
            verification_status = "USER_CONFIRMED"

        ci_dur = item.get("checkin_duration_mins", 45)
        co_dur = item.get("checkout_duration_mins", 45)
        for dur_name, dur_val in (("checkin_duration_mins", ci_dur), ("checkout_duration_mins", co_dur)):
            if isinstance(dur_val, bool) or not isinstance(dur_val, int) or not 10 <= dur_val <= 180:
                raise ValueError(f"Lưu trú '{aid}': {dur_name} phải từ 10 đến 180 phút.")

        normalized.append({
            "accommodation_id": aid,
            "place_id": place_id if catalog_place is not None else None,
            "accommodation_type": acc_type,
            "name": name,
            "address": address,
            "latitude": lat,
            "longitude": lng,
            "checkin_at": checkin_at.isoformat() if checkin_at else None,
            "checkout_at": checkout_at.isoformat() if checkout_at else None,
            "luggage_drop_at": luggage_drop_at.isoformat() if luggage_drop_at else None,
            "checkin_duration_mins": ci_dur,
            "checkout_duration_mins": co_dur,
            "room_count": room_count,
            "room_capacity": raw_room_capacity,
            "unit_count": unit_count,
            "room_count_source": room_count_source,
            "pricing_mode": pricing_mode,
            "guest_count": guest_count,
            "price_per_room_per_night": _money_str(price_per_room),
            "price_per_unit_per_night": _money_str(price_per_unit),
            "price_min_per_night": _money_str(price_min_night),
            "price_max_per_night": _money_str(price_max_night),
            "nights": nights,
            "total_cost": _money_str(total_cost),
            "total_cost_min": _money_str(total_cost_min),
            "total_cost_max": _money_str(total_cost_max),
            "cost_status": cost_status,
            "lower_bound_operator": lower_bound_operator,
            "cost_warnings": cost_warnings,
            "currency": _clean_str(item.get("currency"), 10) or "VND",
            "booking_status": booking_status,
            "booking_status_source": booking_status_source,
            "selection_state": selection_state,
            "data_source": data_source,
            "verification_status": verification_status,
            "availability_verified": False,
            "price_verified": False,
            "source_url": _clean_str(item.get("source_url"), 500),
            "notes": _clean_str(item.get("notes"), 1000) or "",
        })
    return normalized


def build_logistics_fixed_events(
    transportation: Sequence[Mapping[str, Any]],
    accommodations: Sequence[Mapping[str, Any]],
    *,
    start_date: date,
    end_date: date,
) -> list[dict[str, Any]]:
    """Build deterministic BE-02 fixed_events from logistics using stable logi:* IDs.

    Never blocks the entire checkin_at..checkout_at interval as a single fixed event:
    only blocks the check-in procedure, check-out procedure, and optional luggage drop.
    """
    trip_start = datetime.combine(start_date, time.min, tzinfo=LOCAL_TZ)
    trip_end = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=LOCAL_TZ)
    events: list[dict[str, Any]] = []

    for leg in transportation:
        if leg.get("booking_status") == "CANCELLED":
            continue
        tid = leg["transport_id"]
        dep_at = _parse_optional_dt(leg.get("departure_at"), "departure_at")
        arr_at = _parse_optional_dt(leg.get("arrival_at"), "arrival_at")
        meet_at = _parse_optional_dt(leg.get("meeting_at"), "meeting_at")
        mode_label = _MODE_LABELS_VI.get(leg.get("transport_mode", "UNDECIDED"), "di chuyển")

        dep_lat = leg.get("departure_latitude")
        dep_lng = leg.get("departure_longitude")
        arr_lat = leg.get("arrival_latitude")
        arr_lng = leg.get("arrival_longitude")
        has_dep_coords = dep_lat is not None and dep_lng is not None
        has_arr_coords = arr_lat is not None and arr_lng is not None

        if meet_at is not None:
            meet_dur = int(leg.get("meeting_duration_mins", 30))
            meet_end = min(trip_end, meet_at + timedelta(minutes=meet_dur))
            if dep_at is not None:
                meet_end = min(meet_end, dep_at)
            if meet_end > meet_at:
                m_loc_norm = " ".join(str(leg.get("meeting_location") or "").strip().casefold().split())
                d_loc_norm = " ".join(str(leg.get("departure_location") or "").strip().casefold().split())
                meet_ev: dict[str, Any] = {
                    "event_id": f"{LOGISTICS_EVENT_PREFIX}meeting:{tid}",
                    "event_type": "MEETING",
                    "title": f"Tập trung khởi hành ({leg.get('meeting_location') or 'điểm đón'})",
                    "start_at": meet_at.isoformat(),
                    "end_at": meet_end.isoformat(),
                    "location_name": leg.get("meeting_location"),
                    "notes": "",
                    "buffer_before_mins": 0,
                    "buffer_after_mins": 0,
                }
                # Only propagate departure coordinates onto MEETING when confirmed at the same hub.
                if has_dep_coords and (not m_loc_norm or (d_loc_norm and m_loc_norm == d_loc_norm)):
                    meet_ev["latitude"] = dep_lat
                    meet_ev["longitude"] = dep_lng
                events.append(meet_ev)

        if dep_at is not None and arr_at is not None:
            ev_type = "OUTBOUND_TRANSPORT" if leg["direction"] == "OUTBOUND" else "RETURN_TRANSPORT"
            dir_label = "Chiều đi" if leg["direction"] == "OUTBOUND" else "Chiều về"
            provider = f" - {leg['provider_name']}" if leg.get("provider_name") else ""
            tr_ev: dict[str, Any] = {
                "event_id": f"{LOGISTICS_EVENT_PREFIX}transport:{tid}",
                "event_type": ev_type,
                "title": f"{dir_label} ({mode_label}{provider})",
                "start_at": dep_at.isoformat(),
                "end_at": arr_at.isoformat(),
                "location_name": leg.get("departure_location"),
                "notes": "",
                "buffer_before_mins": int(leg.get("buffer_before_mins", 0)),
                "buffer_after_mins": int(leg.get("buffer_after_mins", 0)),
            }
            if has_dep_coords:
                tr_ev["start_latitude"] = dep_lat
                tr_ev["start_longitude"] = dep_lng
            if has_arr_coords:
                tr_ev["end_latitude"] = arr_lat
                tr_ev["end_longitude"] = arr_lng
            events.append(tr_ev)

    for stay in accommodations:
        if stay.get("booking_status") == "CANCELLED":
            continue
        aid = stay["accommodation_id"]
        name = stay["name"]
        stay_lat = stay.get("latitude")
        stay_lng = stay.get("longitude")
        has_stay_coords = stay_lat is not None and stay_lng is not None
        checkin_at = _parse_optional_dt(stay.get("checkin_at"), "checkin_at")
        checkout_at = _parse_optional_dt(stay.get("checkout_at"), "checkout_at")
        luggage_at = _parse_optional_dt(stay.get("luggage_drop_at"), "luggage_drop_at")
        ci_dur = int(stay.get("checkin_duration_mins", 45))
        co_dur = int(stay.get("checkout_duration_mins", 45))

        if luggage_at is not None:
            lug_end = min(trip_end, luggage_at + timedelta(minutes=30))
            if checkin_at is not None:
                lug_end = min(lug_end, checkin_at)
            if lug_end > luggage_at:
                lug_ev: dict[str, Any] = {
                    "event_id": f"{LOGISTICS_EVENT_PREFIX}luggage:{aid}",
                    "event_type": "LUGGAGE_DROP",
                    "title": f"Gửi hành lý tại {name}",
                    "start_at": luggage_at.isoformat(),
                    "end_at": lug_end.isoformat(),
                    "location_name": stay.get("address") or name,
                    "notes": "",
                    "buffer_before_mins": 0,
                    "buffer_after_mins": 0,
                }
                if has_stay_coords:
                    lug_ev["latitude"] = stay_lat
                    lug_ev["longitude"] = stay_lng
                events.append(lug_ev)

        ci_end: datetime | None = None
        if checkin_at is not None:
            ci_end = min(trip_end, checkin_at + timedelta(minutes=ci_dur))
            if checkout_at is not None:
                ci_end = min(ci_end, checkout_at)
            if ci_end > checkin_at:
                ci_ev: dict[str, Any] = {
                    "event_id": f"{LOGISTICS_EVENT_PREFIX}checkin:{aid}",
                    "event_type": "HOTEL_CHECKIN",
                    "title": f"Nhận phòng tại {name}",
                    "start_at": checkin_at.isoformat(),
                    "end_at": ci_end.isoformat(),
                    "location_name": stay.get("address") or name,
                    "notes": "",
                    "buffer_before_mins": 0,
                    "buffer_after_mins": 0,
                }
                if has_stay_coords:
                    ci_ev["latitude"] = stay_lat
                    ci_ev["longitude"] = stay_lng
                events.append(ci_ev)

        if checkout_at is not None:
            co_start = max(trip_start, checkout_at - timedelta(minutes=co_dur))
            if ci_end is not None:
                co_start = max(co_start, ci_end)
            if checkout_at > co_start:
                co_ev: dict[str, Any] = {
                    "event_id": f"{LOGISTICS_EVENT_PREFIX}checkout:{aid}",
                    "event_type": "HOTEL_CHECKOUT",
                    "title": f"Trả phòng tại {name}",
                    "start_at": co_start.isoformat(),
                    "end_at": checkout_at.isoformat(),
                    "location_name": stay.get("address") or name,
                    "notes": "",
                    "buffer_before_mins": 0,
                    "buffer_after_mins": 0,
                }
                if has_stay_coords:
                    co_ev["latitude"] = stay_lat
                    co_ev["longitude"] = stay_lng
                events.append(co_ev)

    return events


def merge_schedule_fixed_events(
    existing_fixed_events: Sequence[Mapping[str, Any]],
    logistics_events: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Replace only logi:* events while preserving all user/manual BE-02 fixed_events without duplicates."""
    preserved = [
        dict(ev)
        for ev in existing_fixed_events
        if not str(ev.get("event_id") or "").startswith(LOGISTICS_EVENT_PREFIX)
    ]
    return preserved + [dict(ev) for ev in logistics_events]


def is_auto_suggested_unbooked(item: Mapping[str, Any]) -> bool:
    """Return True only for system-suggested catalog resources not yet booked/confirmed by the user."""
    return (
        item.get("data_source") == "CATALOG"
        and item.get("selection_state") == "SUGGESTED"
        and item.get("booking_status") == "NOT_BOOKED"
    )


def read_logistics_meta(meta: Mapping[str, Any] | None) -> dict[str, Any]:
    """Read persisted BE-03/BE05.3 logistics namespace cleanly (backwards-compatible with legacy trips)."""
    raw = (meta or {}).get(LOGISTICS_META_KEY)
    if not isinstance(raw, Mapping):
        return {
            "version": LOGISTICS_META_VERSION,
            "transportation": [],
            "accommodations": [],
            "accommodation_required": None,
        }
    out: dict[str, Any] = {
        "version": int(raw.get("version", LOGISTICS_META_VERSION)),
        "transportation": [dict(x) for x in raw.get("transportation", []) if isinstance(x, Mapping)],
        "accommodations": [dict(x) for x in raw.get("accommodations", []) if isinstance(x, Mapping)],
        "accommodation_required": raw.get("accommodation_required"),
    }
    if isinstance(raw.get("recommendations"), Mapping):
        out["recommendations"] = dict(raw["recommendations"])
    return out


def logistics_fingerprint(logistics_meta: Mapping[str, Any] | None) -> str:
    canonical = json.dumps(read_logistics_meta({LOGISTICS_META_KEY: logistics_meta} if logistics_meta and LOGISTICS_META_KEY not in logistics_meta else logistics_meta), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def format_transport_public(leg: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(leg)
    out["price_per_person"] = _money_float(_optional_money(leg.get("price_per_person"), "price_per_person"))
    if "price_min_per_person" in out:
        out["price_min_per_person"] = _money_float(_optional_money(leg.get("price_min_per_person"), "price_min_per_person"))
    if "price_max_per_person" in out:
        out["price_max_per_person"] = _money_float(_optional_money(leg.get("price_max_per_person"), "price_max_per_person"))
    out["total_cost"] = _money_float(_optional_money(leg.get("total_cost"), "total_cost"))
    if "total_cost_min" in out:
        out["total_cost_min"] = _money_float(_optional_money(leg.get("total_cost_min"), "total_cost_min"))
    if "total_cost_max" in out:
        out["total_cost_max"] = _money_float(_optional_money(leg.get("total_cost_max"), "total_cost_max"))
    out.setdefault("cost_status", "EXACT" if out.get("total_cost") is not None else "UNKNOWN")
    return out


def format_accommodation_public(stay: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(stay)
    out["price_per_room_per_night"] = _money_float(_optional_money(stay.get("price_per_room_per_night"), "price_per_room_per_night"))
    if "price_per_unit_per_night" in out:
        out["price_per_unit_per_night"] = _money_float(_optional_money(stay.get("price_per_unit_per_night"), "price_per_unit_per_night"))
    if "price_min_per_night" in out:
        out["price_min_per_night"] = _money_float(_optional_money(stay.get("price_min_per_night"), "price_min_per_night"))
    if "price_max_per_night" in out:
        out["price_max_per_night"] = _money_float(_optional_money(stay.get("price_max_per_night"), "price_max_per_night"))
    out["total_cost"] = _money_float(_optional_money(stay.get("total_cost"), "total_cost"))
    if "total_cost_min" in out:
        out["total_cost_min"] = _money_float(_optional_money(stay.get("total_cost_min"), "total_cost_min"))
    if "total_cost_max" in out:
        out["total_cost_max"] = _money_float(_optional_money(stay.get("total_cost_max"), "total_cost_max"))
    out.setdefault("room_count_source", "USER_PROVIDED" if out.get("room_count") is not None else "UNKNOWN")
    out.setdefault("pricing_mode", "PER_ROOM_PER_NIGHT")
    out.setdefault("cost_status", "EXACT" if out.get("total_cost") is not None else "UNKNOWN")
    out.setdefault("lower_bound_operator", None)
    out.setdefault("cost_warnings", [])
    return out


def build_bookings_list(logistics: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Build full TripWise booking management entries derived from the single logistics source."""
    bookings: list[dict[str, Any]] = []
    for leg in logistics.get("transportation", []):
        dir_label = "chiều đi" if leg.get("direction") == "OUTBOUND" else "chiều về"
        mode = leg.get("transport_mode", "UNDECIDED")
        mode_name = _MODE_LABELS_VI.get(mode, "phương tiện")
        provider = f" ({leg['provider_name']})" if leg.get("provider_name") else ""
        bookings.append({
            "booking_id": leg["transport_id"],
            "resource_type": "TRANSPORT",
            "direction": leg.get("direction"),
            "kind": _MODE_TO_ASSISTANT_KIND.get(mode, "other"),
            "label": f"Vé {mode_name} {dir_label}{provider}",
            "booking_status": leg.get("booking_status", "UNKNOWN"),
            "booking_status_source": leg.get("booking_status_source", "UNKNOWN"),
            "selection_state": leg.get("selection_state", "USER_SELECTED"),
            "verification_status": leg.get("verification_status", "UNVERIFIED"),
            "data_source": leg.get("data_source", "USER_PROVIDED"),
            "total_cost": _money_float(_optional_money(leg.get("total_cost"), "total_cost")),
            "currency": leg.get("currency", "VND"),
        })
    for stay in logistics.get("accommodations", []):
        bookings.append({
            "booking_id": stay["accommodation_id"],
            "resource_type": "ACCOMMODATION",
            "direction": None,
            "kind": "lodging",
            "label": stay["name"],
            "booking_status": stay.get("booking_status", "UNKNOWN"),
            "booking_status_source": stay.get("booking_status_source", "UNKNOWN"),
            "selection_state": stay.get("selection_state", "USER_SELECTED"),
            "verification_status": stay.get("verification_status", "UNVERIFIED"),
            "data_source": stay.get("data_source", "USER_PROVIDED"),
            "total_cost": _money_float(_optional_money(stay.get("total_cost"), "total_cost")),
            "currency": stay.get("currency", "VND"),
        })
    return bookings


def build_assistant_bookings_snapshot(logistics: Mapping[str, Any]) -> dict[str, list[dict[str, str]]]:
    """Build sanitized bookings snapshot strictly compatible with assistant_service.py.

    NEVER includes booking reference codes, payment info, CCCD/ID numbers, phone or notes.
    """
    rows: list[dict[str, str]] = []
    for leg in logistics.get("transportation", []):
        mode = leg.get("transport_mode", "UNDECIDED")
        dir_label = "chiều đi" if leg.get("direction") == "OUTBOUND" else "chiều về"
        if mode == "BUS":
            label = f"Vé xe {dir_label}"
        elif mode == "FLIGHT":
            label = f"Vé máy bay {dir_label}"
        elif mode == "TRAIN":
            label = f"Vé tàu {dir_label}"
        else:
            label = f"Phương tiện {dir_label}"
        rows.append({
            "kind": _MODE_TO_ASSISTANT_KIND.get(mode, "other"),
            "label": label,
            "status": str(leg.get("booking_status", "UNKNOWN")).lower(),
        })
    for stay in logistics.get("accommodations", []):
        rows.append({
            "kind": "lodging",
            "label": str(stay.get("name") or "Nơi lưu trú"),
            "status": str(stay.get("booking_status", "UNKNOWN")).lower(),
        })
    return {"bookings": rows}


def update_single_booking_status(
    logistics: Mapping[str, Any],
    booking_id: str,
    new_status: BookingStatus,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Update booking_status in the single source of truth; returns (updated_logistics, matched_booking)."""
    if new_status not in BOOKING_STATUSES:
        raise ValueError(f"Trạng thái đặt chỗ không hợp lệ: {new_status}.")

    updated: dict[str, Any] = {
        "version": int(logistics.get("version", LOGISTICS_META_VERSION)),
        "transportation": [dict(x) for x in logistics.get("transportation", [])],
        "accommodations": [dict(x) for x in logistics.get("accommodations", [])],
        "accommodation_required": logistics.get("accommodation_required"),
    }
    if isinstance(logistics.get("recommendations"), dict):
        updated["recommendations"] = dict(logistics["recommendations"])
    matched: dict[str, Any] | None = None

    for leg in updated["transportation"]:
        if leg["transport_id"] == booking_id:
            if leg.get("selection_state") == "SUGGESTED" and new_status == "CONFIRMED":
                leg["selection_state"] = "USER_CONFIRMED"
            elif new_status == "CONFIRMED":
                leg["selection_state"] = "USER_CONFIRMED"
            leg["booking_status"] = new_status
            leg["booking_status_source"] = "USER_CONFIRMED" if new_status == "CONFIRMED" else ("USER_PROVIDED" if new_status != "UNKNOWN" else "UNKNOWN")
            if new_status == "CONFIRMED" and leg.get("verification_status") in ("UNVERIFIED", "UNKNOWN"):
                leg["verification_status"] = "USER_CONFIRMED"
            matched = leg
            break

    if matched is None:
        for stay in updated["accommodations"]:
            if stay["accommodation_id"] == booking_id:
                if new_status == "CONFIRMED":
                    stay["selection_state"] = "USER_CONFIRMED"
                stay["booking_status"] = new_status
                stay["booking_status_source"] = "USER_CONFIRMED" if new_status == "CONFIRMED" else ("USER_PROVIDED" if new_status != "UNKNOWN" else "UNKNOWN")
                if new_status == "CONFIRMED" and stay.get("verification_status") in ("UNVERIFIED", "UNKNOWN"):
                    stay["verification_status"] = "USER_CONFIRMED"
                matched = stay
                break

    if matched is None:
        return updated, None
    booking_entry = next(b for b in build_bookings_list(updated) if b["booking_id"] == booking_id)
    return updated, booking_entry


def recommend_accommodations(
    catalog_places: Iterable[Any],
    *,
    destination_city: str,
    sightseeing_places: Sequence[Any] = (),
    preferred_type: AccommodationType | None = None,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Recommend up to 3 real verified lodging places in the destination city without fabricating price/availability."""
    city_token = destination_city.split(",", 1)[0].strip().casefold()
    if not city_token:
        return []

    anchors: list[tuple[float, float]] = []
    for p in sightseeing_places:
        lat = getattr(p, "latitude", None)
        lng = getattr(p, "longitude", None)
        if lat is not None and lng is not None:
            try:
                la, lo = float(lat), float(lng)
                if math.isfinite(la) and math.isfinite(lo):
                    anchors.append((la, lo))
            except (TypeError, ValueError):
                continue
    centroid = (
        (sum(a[0] for a in anchors) / len(anchors), sum(a[1] for a in anchors) / len(anchors))
        if anchors
        else None
    )

    ranked: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    for p in catalog_places:
        if getattr(p, "verification_status", None) != "verified":
            continue
        p_city = str(getattr(p, "city", None) or "").strip().casefold()
        if not p_city or (city_token not in p_city and p_city not in city_token):
            continue
        if not _is_lodging_place(p):
            continue

        inferred_type = _infer_accommodation_type(getattr(p, "category", None))
        type_mismatch = 1 if (preferred_type and inferred_type != preferred_type) else 0

        dist_km: float | None = None
        lat = getattr(p, "latitude", None)
        lng = getattr(p, "longitude", None)
        if centroid is not None and lat is not None and lng is not None:
            try:
                dist_km = round(haversine_km(centroid, (float(lat), float(lng))), 2)
            except (TypeError, ValueError):
                dist_km = None

        rating = float(p.rating_score) if getattr(p, "rating_score", None) is not None else None
        sort_key = (
            type_mismatch,
            dist_km if dist_km is not None else float("inf"),
            -(rating or 0.0),
            str(p.id),
        )
        ranked.append((
            sort_key,
            {
                "place_id": p.id,
                "name": p.name,
                "accommodation_type": inferred_type,
                "source_category": getattr(p, "category", None),
                "address": getattr(p, "address", None),
                "latitude": float(lat) if lat is not None else None,
                "longitude": float(lng) if lng is not None else None,
                "rating": rating,
                "distance_to_activities_km": dist_km,
                "price_per_room_per_night": None,
                "price_verified": False,
                "availability_verified": False,
                "selection_state": "SUGGESTED",
                "booking_status": "NOT_BOOKED",
                "data_source": "CATALOG",
                "verification_status": "UNVERIFIED",
                "note": "Gợi ý từ danh mục địa điểm đã xác minh; chưa xác minh giá phòng và tình trạng phòng trống.",
            },
        ))

    ranked.sort(key=lambda pair: pair[0])
    return [item for _, item in ranked[: max(1, min(3, limit))]]


def is_food_place(place: Any) -> bool:
    """Classify food/eatery stops strictly from trusted catalog metadata (never AI text)."""
    if place is None or _is_lodging_place(place):
        return False
    cat_raw = place.get("category") if isinstance(place, Mapping) else getattr(place, "category", None)
    cat = str(cat_raw or "").casefold()
    if not cat:
        return False
    return any(tok in cat for tok in _FOOD_CATEGORY_TOKENS)


def _validate_reserve_money(raw: Any, field_name: str) -> Decimal:
    if raw is None:
        return Decimal("0.00")
    if isinstance(raw, bool):
        raise ValueError(f"{field_name} không được là boolean.")
    if isinstance(raw, float) and not math.isfinite(raw):
        raise ValueError(f"{field_name} phải là số hữu hạn.")
    val = to_decimal_money(raw)
    if val is None or not val.is_finite() or val < 0:
        raise ValueError(f"{field_name} phải là số tiền không âm hợp lệ.")
    if val > _MAX_RESERVE_VND:
        raise ValueError(f"{field_name} vượt quá giới hạn tối đa cho phép.")
    return val.quantize(CENT, rounding=ROUND_HALF_UP)


def normalize_budget_reserves(raw: Any) -> dict[str, Any] | None:
    """Validate and normalize optional user budget reserves into a versioned JSON dict."""
    if raw is None:
        return None
    if hasattr(raw, "model_dump"):
        item = raw.model_dump()
    elif isinstance(raw, Mapping):
        item = dict(raw)
    else:
        raise ValueError("budget_reserves phải là một đối tượng hợp lệ.")
    meals = _validate_reserve_money(item.get("meals_vnd"), "meals_vnd")
    local_t = _validate_reserve_money(item.get("local_transport_vnd"), "local_transport_vnd")
    contingency = _validate_reserve_money(item.get("contingency_vnd"), "contingency_vnd")
    raw_inc = item.get("meals_includes_itinerary_food", True)
    if not isinstance(raw_inc, bool):
        raise ValueError("meals_includes_itinerary_food phải là boolean.")
    return {
        "version": BUDGET_RESERVES_META_VERSION,
        "currency": "VND",
        "meals_vnd": str(meals),
        "local_transport_vnd": str(local_t),
        "contingency_vnd": str(contingency),
        "meals_includes_itinerary_food": raw_inc,
    }


def read_budget_reserves_meta(meta: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Read normalized budget_reserves from Trip.budget_breakdown metadata."""
    if not isinstance(meta, Mapping):
        return None
    raw = meta.get(BUDGET_RESERVES_META_KEY)
    if not isinstance(raw, Mapping):
        return None
    try:
        return normalize_budget_reserves(raw)
    except ValueError:
        return None


def format_budget_reserves_public(reserves: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Return a clean, JSON-safe public representation of stored budget reserves."""
    if reserves is None or not isinstance(reserves, Mapping):
        return None
    norm = normalize_budget_reserves(reserves)
    assert norm is not None
    meals = Decimal(norm["meals_vnd"])
    local_t = Decimal(norm["local_transport_vnd"])
    contingency = Decimal(norm["contingency_vnd"])
    non_cont = (meals + local_t).quantize(CENT, rounding=ROUND_HALF_UP)
    total_res = (non_cont + contingency).quantize(CENT, rounding=ROUND_HALF_UP)
    return {
        "version": int(norm["version"]),
        "currency": norm["currency"],
        "meals_vnd": float(meals),
        "local_transport_vnd": float(local_t),
        "contingency_vnd": float(contingency),
        "non_contingency_reserves_vnd": float(non_cont),
        "total_reserves_vnd": float(total_res),
        "meals_includes_itinerary_food": bool(norm["meals_includes_itinerary_food"]),
        "meal_accounting_mode": "ENVELOPE_MAX" if norm["meals_includes_itinerary_food"] else "ADDITIVE",
    }


def budget_reserves_fingerprint(reserves: Mapping[str, Any] | None) -> str:
    """Stable content digest for optimistic concurrency checks across reserve updates."""
    norm = normalize_budget_reserves(reserves) if reserves is not None else None
    canonical = json.dumps(norm, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_trip_budget_summary(
    *,
    total_budget: Decimal | float | int,
    party_size: int,
    itinerary_rows: Sequence[Any],
    places_by_id: Mapping[str, Any],
    logistics: Mapping[str, Any],
    actual_expenses_total: Decimal | float = Decimal(0),
    budget_reserves: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute exact Decimal budget summary without double-counting homestays, meal envelopes, or actual expenses."""
    total_dec = money(total_budget or 0)
    party = max(1, int(party_size))
    alloc = allocate_budget(total_dec)
    norm_reserves = normalize_budget_reserves(budget_reserves) if budget_reserves is not None else None

    managed_accommodations = [
        stay for stay in logistics.get("accommodations", []) if stay.get("booking_status") != "CANCELLED"
    ]
    managed_place_ids = {stay.get("place_id") for stay in managed_accommodations if stay.get("place_id")}
    managed_transports = [
        leg for leg in logistics.get("transportation", []) if leg.get("booking_status") != "CANCELLED"
    ]

    # 1. Sightseeing / food / cafe itinerary totals (never double-count lodging managed in accommodations).
    known_ticket_total = Decimal(0)
    known_food_activity_total = Decimal(0)
    known_non_food_activity_total = Decimal(0)
    food_uncertain_min = Decimal(0)
    food_uncertain_max = Decimal(0)
    food_has_unknown = False
    food_has_lb = False
    food_has_strict_lb = False
    non_food_uncertain_min = Decimal(0)
    non_food_uncertain_max = Decimal(0)
    non_food_has_unknown = False
    non_food_has_lb = False
    non_food_has_strict_lb = False

    uncertain_min_extra = Decimal(0)
    uncertain_max_extra = Decimal(0)
    has_lower_bound = False
    has_strict_lower_bound = False
    accom_has_strict_lower_bound = False
    has_price_ranges = False
    range_cost_items_count = 0
    lower_bound_cost_items_count = 0
    unknown_cost_items_count = 0
    accommodation_warnings: list[str] = []
    seen_lodging_itinerary_places: set[str] = set()
    category_est: dict[str, Decimal] = {k: Decimal(0) for k in ("accommodation", "transport", "food", "tickets", "activities", "contingency")}

    for row in itinerary_rows:
        place = places_by_id.get(getattr(row, "place_id", None))
        pid = getattr(row, "place_id", None)
        # If this itinerary item is a lodging place managed in accommodations, skip ticket counting (avoid double count!).
        if pid and pid in managed_place_ids:
            continue
        # Even without managed accommodation, never count a repeated homestay's price more than once.
        if place is not None and _is_lodging_place(place) and pid:
            if pid in seen_lodging_itinerary_places:
                continue
            seen_lodging_itinerary_places.add(pid)

        stop_is_food = is_food_place(place)
        est_val = getattr(row, "estimated_cost", None)
        if place is not None:
            exact_dec, cost_est = estimate_itinerary_stop_cost(
                place,
                party_size=party,
                stored_cost=est_val,
            )
            if exact_dec is not None:
                known_ticket_total += exact_dec
                if stop_is_food:
                    known_food_activity_total += exact_dec
                else:
                    known_non_food_activity_total += exact_dec
                cat_label = str(getattr(place, "category", None) or "").casefold()
                if stop_is_food:
                    category_est["food"] += exact_dec
                elif any(s in cat_label for s in _CAFE_SHOPPING_TOKENS):
                    category_est["activities"] += exact_dec
                elif _is_lodging_place(place):
                    category_est["accommodation"] += exact_dec
                else:
                    category_est["tickets"] += exact_dec
            elif cost_est.is_unknown:
                # Truly unknown, unknown_unit, per_glass/per_item without quantity, or lodging without room/nights.
                unknown_cost_items_count += 1
                if stop_is_food:
                    food_has_unknown = True
                else:
                    non_food_has_unknown = True
            elif cost_est.is_lower_bound and cost_est.min_total is not None:
                # Lower-bound has a known minimum but unbounded maximum; NOT counted as completely unknown.
                has_lower_bound = True
                if cost_est.operator == ">":
                    has_strict_lower_bound = True
                lower_bound_cost_items_count += 1
                uncertain_min_extra += cost_est.min_total
                if stop_is_food:
                    food_has_lb = True
                    food_uncertain_min += cost_est.min_total
                    if cost_est.operator == ">":
                        food_has_strict_lb = True
                else:
                    non_food_has_lb = True
                    non_food_uncertain_min += cost_est.min_total
                    if cost_est.operator == ">":
                        non_food_has_strict_lb = True
            elif cost_est.is_range and cost_est.min_total is not None and cost_est.max_total is not None:
                # Bounded price range has both min and max; NOT counted as unknown!
                has_price_ranges = True
                range_cost_items_count += 1
                uncertain_min_extra += cost_est.min_total
                uncertain_max_extra += cost_est.max_total
                if stop_is_food:
                    food_uncertain_min += cost_est.min_total
                    food_uncertain_max += cost_est.max_total
                else:
                    non_food_uncertain_min += cost_est.min_total
                    non_food_uncertain_max += cost_est.max_total
            else:
                unknown_cost_items_count += 1
                if stop_is_food:
                    food_has_unknown = True
                else:
                    non_food_has_unknown = True
        elif est_val is not None:
            item_cost = money(est_val)
            known_ticket_total += item_cost
            known_non_food_activity_total += item_cost
            category_est["tickets"] += item_cost
        else:
            unknown_cost_items_count += 1
            non_food_has_unknown = True

    known_ticket_total = known_ticket_total.quantize(CENT, rounding=ROUND_HALF_UP)
    known_food_activity_total = known_food_activity_total.quantize(CENT, rounding=ROUND_HALF_UP)
    known_non_food_activity_total = known_non_food_activity_total.quantize(CENT, rounding=ROUND_HALF_UP)

    # 2. Transportation costs (outbound + return independent, supporting exact & bounded range prices).
    known_outbound_transport = Decimal(0)
    known_return_transport = Decimal(0)
    transport_range_min = Decimal(0)
    transport_range_max = Decimal(0)
    transport_has_unknown = False
    for leg in managed_transports:
        cost = _optional_money(leg.get("total_cost"), "total_cost")
        cost_min = _optional_money(leg.get("total_cost_min"), "total_cost_min")
        cost_max = _optional_money(leg.get("total_cost_max"), "total_cost_max")
        if cost is not None:
            if leg.get("direction") == "OUTBOUND":
                known_outbound_transport += cost
            else:
                known_return_transport += cost
        elif cost_min is not None and cost_max is not None and cost_max > cost_min:
            has_price_ranges = True
            range_cost_items_count += 1
            uncertain_min_extra += cost_min
            uncertain_max_extra += cost_max
            transport_range_min += cost_min
            transport_range_max += cost_max
        else:
            if leg.get("booking_status") != "NOT_REQUIRED":
                unknown_cost_items_count += 1
                transport_has_unknown = True
        pax = leg.get("passenger_count")
        if (
            isinstance(pax, int)
            and not isinstance(pax, bool)
            and pax < party
            and leg.get("transport_mode") not in ("PRIVATE_CAR", "MOTORBIKE")
        ):
            missing_pax = party - pax
            dir_label = "chiều đi" if leg.get("direction") == "OUTBOUND" else "chiều về"
            accommodation_warnings.append(
                f"Phương tiện {dir_label} hiện chỉ bao phủ {pax}/{party} khách "
                f"(còn thiếu {missing_pax} vé chưa có chi phí bổ sung)."
            )
            unknown_cost_items_count += 1
            transport_has_unknown = True
    known_transport_total = (known_outbound_transport + known_return_transport).quantize(CENT, rounding=ROUND_HALF_UP)
    transport_min_total = (known_transport_total + transport_range_min).quantize(CENT, rounding=ROUND_HALF_UP)
    transport_max_total: Decimal | None = (
        None if transport_has_unknown else (known_transport_total + transport_range_max).quantize(CENT, rounding=ROUND_HALF_UP)
    )
    category_est["transport"] += known_transport_total

    # 3. Accommodation costs (per room * nights or whole unit * nights, counted once each).
    known_accommodation_total = Decimal(0)
    accommodation_range_min = Decimal(0)
    accommodation_range_max = Decimal(0)
    accommodation_has_unbounded = False
    for stay in managed_accommodations:
        for w in stay.get("cost_warnings") or ():
            if isinstance(w, str) and w.strip():
                accommodation_warnings.append(w.strip())
        cost = _optional_money(stay.get("total_cost"), "total_cost")
        cost_min = _optional_money(stay.get("total_cost_min"), "total_cost_min")
        cost_max = _optional_money(stay.get("total_cost_max"), "total_cost_max")
        if cost is not None:
            known_accommodation_total += cost
        elif cost_min is not None and cost_max is not None and cost_max > cost_min:
            has_price_ranges = True
            range_cost_items_count += 1
            uncertain_min_extra += cost_min
            uncertain_max_extra += cost_max
            accommodation_range_min += cost_min
            accommodation_range_max += cost_max
        elif cost_min is not None and cost_max is None and stay.get("cost_status") == "LOWER_BOUND":
            has_lower_bound = True
            if stay.get("lower_bound_operator") == ">":
                has_strict_lower_bound = True
                accom_has_strict_lower_bound = True
            lower_bound_cost_items_count += 1
            uncertain_min_extra += cost_min
            accommodation_range_min += cost_min
            accommodation_has_unbounded = True
        else:
            if stay.get("booking_status") != "NOT_REQUIRED":
                unknown_cost_items_count += 1
                accommodation_has_unbounded = True
        stay_cap = stay.get("room_capacity")
        stay_units = (
            stay.get("unit_count")
            if stay.get("pricing_mode") == "PER_WHOLE_UNIT_PER_NIGHT"
            else stay.get("room_count")
        )
        cap_limit = (
            int(stay_units) * int(stay_cap)
            if (
                isinstance(stay_units, int)
                and not isinstance(stay_units, bool)
                and stay_units >= 1
                and isinstance(stay_cap, int)
                and not isinstance(stay_cap, bool)
                and stay_cap >= 1
            )
            else None
        )
        booked_guests = stay.get("guest_count")
        booked_limit = (
            int(booked_guests)
            if (isinstance(booked_guests, int) and not isinstance(booked_guests, bool) and booked_guests >= 1)
            else None
        )
        effective_covered = (
            min(cap_limit, booked_limit)
            if (cap_limit is not None and booked_limit is not None)
            else (cap_limit if cap_limit is not None else booked_limit)
        )
        if effective_covered is not None and effective_covered < party:
            missing_guests = party - effective_covered
            accommodation_warnings.append(
                f"Lưu trú '{stay.get('name', 'lưu trú')}' hiện chỉ đáp ứng {effective_covered}/{party} khách "
                f"(còn thiếu chỗ cho {missing_guests} khách chưa có chi phí bổ sung)."
            )
            unknown_cost_items_count += 1
            accommodation_has_unbounded = True
    known_accommodation_total = known_accommodation_total.quantize(CENT, rounding=ROUND_HALF_UP)
    accommodation_min_total = (known_accommodation_total + accommodation_range_min).quantize(CENT, rounding=ROUND_HALF_UP)
    accommodation_max_total: Decimal | None = (
        None if accommodation_has_unbounded else (known_accommodation_total + accommodation_range_max).quantize(CENT, rounding=ROUND_HALF_UP)
    )
    logistics_min_total = (transport_min_total + accommodation_min_total).quantize(CENT, rounding=ROUND_HALF_UP)
    logistics_max_total: Decimal | None = (
        None
        if (transport_max_total is None or accommodation_max_total is None)
        else (transport_max_total + accommodation_max_total).quantize(CENT, rounding=ROUND_HALF_UP)
    )
    category_est["accommodation"] += known_accommodation_total

    known_other_total = Decimal(0)
    has_unknown_costs = unknown_cost_items_count > 0
    has_logistics = bool(managed_transports or managed_accommodations)

    if norm_reserves is not None:
        meals_reserve_dec = Decimal(norm_reserves["meals_vnd"])
        local_transport_reserve_dec = Decimal(norm_reserves["local_transport_vnd"])
        contingency_reserve_dec = Decimal(norm_reserves["contingency_vnd"])
        meals_inc_food = bool(norm_reserves["meals_includes_itinerary_food"])
        meal_accounting_mode: str | None = "ENVELOPE_MAX" if meals_inc_food else "ADDITIVE"
        reserves_non_cont_dec = (meals_reserve_dec + local_transport_reserve_dec).quantize(CENT, rounding=ROUND_HALF_UP)
        total_reserves_dec = (reserves_non_cont_dec + contingency_reserve_dec).quantize(CENT, rounding=ROUND_HALF_UP)

        food_min_dec = (known_food_activity_total + food_uncertain_min).quantize(CENT, rounding=ROUND_HALF_UP)
        food_max_dec: Decimal | None = (
            None
            if (food_has_unknown or food_has_lb)
            else (known_food_activity_total + food_uncertain_max).quantize(CENT, rounding=ROUND_HALF_UP)
        )
        non_food_min_dec = (known_non_food_activity_total + non_food_uncertain_min).quantize(CENT, rounding=ROUND_HALF_UP)
        non_food_max_dec: Decimal | None = (
            None
            if (non_food_has_unknown or non_food_has_lb)
            else (known_non_food_activity_total + non_food_uncertain_max).quantize(CENT, rounding=ROUND_HALF_UP)
        )

        if meals_inc_food:
            effective_food_known = max(meals_reserve_dec, known_food_activity_total).quantize(CENT, rounding=ROUND_HALF_UP)
            effective_food_min = max(meals_reserve_dec, food_min_dec).quantize(CENT, rounding=ROUND_HALF_UP)
            effective_food_max = (
                None if food_max_dec is None else max(meals_reserve_dec, food_max_dec).quantize(CENT, rounding=ROUND_HALF_UP)
            )
            eff_food_strict_lb = food_has_strict_lb and food_min_dec >= meals_reserve_dec
        else:
            effective_food_known = (meals_reserve_dec + known_food_activity_total).quantize(CENT, rounding=ROUND_HALF_UP)
            effective_food_min = (meals_reserve_dec + food_min_dec).quantize(CENT, rounding=ROUND_HALF_UP)
            effective_food_max = (
                None if food_max_dec is None else (meals_reserve_dec + food_max_dec).quantize(CENT, rounding=ROUND_HALF_UP)
            )
            eff_food_strict_lb = food_has_strict_lb

        effective_strict_lb = non_food_has_strict_lb or accom_has_strict_lower_bound or eff_food_strict_lb

        expected_expenditure_known = (
            known_transport_total
            + known_accommodation_total
            + known_non_food_activity_total
            + effective_food_known
            + local_transport_reserve_dec
        ).quantize(CENT, rounding=ROUND_HALF_UP)
        expected_expenditure_min = (
            transport_min_total
            + accommodation_min_total
            + non_food_min_dec
            + effective_food_min
            + local_transport_reserve_dec
        ).quantize(CENT, rounding=ROUND_HALF_UP)
        expected_expenditure_max: Decimal | None = (
            None
            if (
                has_unknown_costs
                or has_lower_bound
                or transport_max_total is None
                or accommodation_max_total is None
                or non_food_max_dec is None
                or effective_food_max is None
            )
            else (
                transport_max_total
                + accommodation_max_total
                + non_food_max_dec
                + effective_food_max
                + local_transport_reserve_dec
            ).quantize(CENT, rounding=ROUND_HALF_UP)
        )

        allocated_known_total = (expected_expenditure_known + contingency_reserve_dec).quantize(CENT, rounding=ROUND_HALF_UP)
        allocated_min_total = (expected_expenditure_min + contingency_reserve_dec).quantize(CENT, rounding=ROUND_HALF_UP)
        allocated_max_total: Decimal | None = (
            None
            if expected_expenditure_max is None
            else (expected_expenditure_max + contingency_reserve_dec).quantize(CENT, rounding=ROUND_HALF_UP)
        )

        known_estimated_total = allocated_known_total
        estimated_min_total = allocated_min_total
        estimated_max_total = allocated_max_total
        remaining_budget = (total_dec - allocated_known_total).quantize(CENT, rounding=ROUND_HALF_UP)
        remaining_budget_max = (total_dec - allocated_min_total).quantize(CENT, rounding=ROUND_HALF_UP)
        remaining_budget_min: Decimal | None = (
            None if allocated_max_total is None else (total_dec - allocated_max_total).quantize(CENT, rounding=ROUND_HALF_UP)
        )
        expected_per_person = (expected_expenditure_known / Decimal(party)).quantize(CENT, rounding=ROUND_HALF_UP)
        allocated_per_person = (allocated_known_total / Decimal(party)).quantize(CENT, rounding=ROUND_HALF_UP)
        per_person_estimated = allocated_per_person

        # Update category display estimates with user reserves (no meal double-counting).
        category_est["food"] = effective_food_known
        category_est["transport"] += local_transport_reserve_dec
        category_est["contingency"] += contingency_reserve_dec

        estimate_scope = (
            "full_trip_with_user_reserves_partial"
            if (has_unknown_costs or has_lower_bound)
            else "full_trip_with_user_reserves_complete"
        )
        msg_min_extra = max(Decimal("0.00"), (allocated_min_total - allocated_known_total).quantize(CENT, rounding=ROUND_HALF_UP))
        msg_max_extra = (
            None
            if (has_lower_bound or has_unknown_costs or allocated_max_total is None)
            else max(Decimal("0.00"), (allocated_max_total - allocated_known_total).quantize(CENT, rounding=ROUND_HALF_UP))
        )
        budget_status_message, within_budget_certain = build_budget_status_message(
            total_budget=total_dec,
            known_total=allocated_known_total,
            unknown_count=unknown_cost_items_count,
            uncertain_min_extra=msg_min_extra,
            uncertain_max_extra=msg_max_extra,
            has_lower_bound=has_lower_bound,
            has_strict_lower_bound=effective_strict_lb,
        )
        strict_over = total_dec > 0 and (
            estimated_min_total > total_dec or (effective_strict_lb and estimated_min_total >= total_dec)
        )
    else:
        meals_reserve_dec = Decimal("0.00")
        local_transport_reserve_dec = Decimal("0.00")
        contingency_reserve_dec = Decimal("0.00")
        total_reserves_dec = Decimal("0.00")
        meal_accounting_mode = None
        effective_food_known = known_food_activity_total

        known_estimated_total = (
            known_ticket_total + known_transport_total + known_accommodation_total + known_other_total
        ).quantize(CENT, rounding=ROUND_HALF_UP)
        remaining_budget = (total_dec - known_estimated_total).quantize(CENT, rounding=ROUND_HALF_UP)
        per_person_estimated = (known_estimated_total / Decimal(party)).quantize(CENT, rounding=ROUND_HALF_UP)

        if not has_logistics:
            estimate_scope = "known_ticket_costs_only"
        elif has_unknown_costs or has_lower_bound:
            estimate_scope = "known_trip_costs_partial"
        else:
            estimate_scope = "known_trip_costs_complete"

        budget_status_message, within_budget_certain = build_budget_status_message(
            total_budget=total_dec,
            known_total=known_estimated_total,
            unknown_count=unknown_cost_items_count,
            uncertain_min_extra=uncertain_min_extra,
            uncertain_max_extra=None if (has_lower_bound or has_unknown_costs) else uncertain_max_extra,
            has_lower_bound=has_lower_bound,
            has_strict_lower_bound=has_strict_lower_bound,
        )
        estimated_min_total = (known_estimated_total + uncertain_min_extra).quantize(CENT, rounding=ROUND_HALF_UP)
        estimated_max_total = (
            None
            if (has_lower_bound or has_unknown_costs)
            else (known_estimated_total + uncertain_max_extra).quantize(CENT, rounding=ROUND_HALF_UP)
        )
        expected_expenditure_known = known_estimated_total
        expected_expenditure_min = estimated_min_total
        expected_expenditure_max = estimated_max_total
        allocated_known_total = known_estimated_total
        allocated_min_total = estimated_min_total
        allocated_max_total = estimated_max_total
        remaining_budget_max = (total_dec - estimated_min_total).quantize(CENT, rounding=ROUND_HALF_UP)
        remaining_budget_min = (
            None if estimated_max_total is None else (total_dec - estimated_max_total).quantize(CENT, rounding=ROUND_HALF_UP)
        )
        expected_per_person = per_person_estimated
        allocated_per_person = per_person_estimated
        strict_over = total_dec > 0 and (
            estimated_min_total > total_dec or (has_strict_lower_bound and estimated_min_total >= total_dec)
        )

    budget_warnings: list[str] = list(accommodation_warnings)
    if has_unknown_costs:
        budget_warnings.append(
            f"Dự toán chưa đầy đủ: còn {unknown_cost_items_count} mục chưa rõ chi phí (chưa tính vào tổng dự toán)."
        )
    if strict_over or (
        total_dec > 0
        and estimated_max_total is not None
        and estimated_min_total <= total_dec < estimated_max_total
    ):
        budget_warnings.append(budget_status_message)
    elif has_lower_bound:
        budget_warnings.append(budget_status_message)
    if strict_over:
        budget_warnings.append("Tổng chi phí dự toán tối thiểu vượt quá ngân sách chuyến đi.")
    budget_warnings = list(dict.fromkeys(budget_warnings))

    actual_dec = money(actual_expenses_total or 0)
    labels = {
        "accommodation": "Lưu trú",
        "transport": "Di chuyển",
        "food": "Ăn uống",
        "tickets": "Vé tham quan",
        "activities": "Hoạt động / cà phê",
        "contingency": "Dự phòng",
    }
    fe_keys = {"activities": "shopping_cafe"}
    total_f = float(total_dec)

    return {
        "currency": "VND",
        "total_budget": total_f,
        "total_estimated": float(known_estimated_total),
        "known_ticket_total": float(known_ticket_total),
        "known_non_food_activity_total": float(known_non_food_activity_total),
        "known_food_activity_total": float(known_food_activity_total),
        "effective_food_total": float(effective_food_known),
        "known_outbound_transport_total": float(known_outbound_transport),
        "known_return_transport_total": float(known_return_transport),
        "known_transport_total": float(known_transport_total),
        "transport_min_total": float(transport_min_total),
        "transport_max_total": float(transport_max_total) if transport_max_total is not None else None,
        "known_accommodation_total": float(known_accommodation_total),
        "accommodation_min_total": float(accommodation_min_total),
        "accommodation_max_total": float(accommodation_max_total) if accommodation_max_total is not None else None,
        "logistics_min_total": float(logistics_min_total),
        "logistics_max_total": float(logistics_max_total) if logistics_max_total is not None else None,
        "meal_reserve_vnd": float(meals_reserve_dec),
        "local_transport_reserve_vnd": float(local_transport_reserve_dec),
        "contingency_reserve_vnd": float(contingency_reserve_dec),
        "total_reserves_vnd": float(total_reserves_dec),
        "meal_accounting_mode": meal_accounting_mode,
        "budget_reserves": format_budget_reserves_public(norm_reserves),
        "known_other_total": float(known_other_total),
        "known_estimated_total": float(known_estimated_total),
        "estimated_min_total": float(estimated_min_total),
        "estimated_max_total": float(estimated_max_total) if estimated_max_total is not None else None,
        "expected_expenditure_total": float(expected_expenditure_known),
        "expected_expenditure_min_total": float(expected_expenditure_min),
        "expected_expenditure_max_total": float(expected_expenditure_max) if expected_expenditure_max is not None else None,
        "allocated_budget_total": float(allocated_known_total),
        "allocated_budget_min_total": float(allocated_min_total),
        "allocated_budget_max_total": float(allocated_max_total) if allocated_max_total is not None else None,
        "actual_expenses_total": float(actual_dec),
        "remaining_budget": float(remaining_budget),
        "remaining_budget_min": float(remaining_budget_min) if remaining_budget_min is not None else None,
        "remaining_budget_max": float(remaining_budget_max),
        "per_person_estimated": float(per_person_estimated),
        "expected_per_person": float(expected_per_person),
        "allocated_per_person": float(allocated_per_person),
        "estimate_scope": estimate_scope,
        "has_unknown_costs": has_unknown_costs,
        "unknown_cost_items_count": unknown_cost_items_count,
        "range_cost_items_count": range_cost_items_count,
        "lower_bound_cost_items_count": lower_bound_cost_items_count,
        "has_lower_bound_costs": has_lower_bound,
        "has_price_range_costs": has_price_ranges,
        "within_budget_certain": within_budget_certain,
        "budget_status_message": budget_status_message,
        "budget_warnings": budget_warnings,
        "categories": [
            {
                "key": fe_keys.get(k, k),
                "label": labels[k],
                "allocated": float(v),
                "estimated": float(category_est[k]),
                "percentage": round(float(v) / total_f * 100, 2) if total_f else 0,
            }
            for k, v in alloc.items()
        ],
    }


def compute_activity_budget_context(
    *,
    total_budget: Decimal | float | int,
    party_size: int,
    logistics: Mapping[str, Any] | None,
    budget_reserves: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute real remaining activity budget (preserving EXACT/RANGE/LOWER_BOUND/UNKNOWN/INSUFFICIENT_DATA and reserves)."""
    logi = dict(logistics or {})
    norm_reserves = normalize_budget_reserves(budget_reserves) if budget_reserves is not None else None
    summary = compute_trip_budget_summary(
        total_budget=total_budget,
        party_size=party_size,
        itinerary_rows=(),
        places_by_id={},
        logistics=logi,
        budget_reserves=norm_reserves,
    )
    active_transports = [
        leg for leg in logi.get("transportation", []) if leg.get("booking_status") != "CANCELLED"
    ]
    active_stays = [
        stay for stay in logi.get("accommodations", []) if stay.get("booking_status") != "CANCELLED"
    ]
    managed_place_ids = sorted({str(stay["place_id"]) for stay in active_stays if stay.get("place_id")})

    total_dec = money(total_budget or 0)
    logi_min_dec = money(summary["logistics_min_total"])
    logi_max_dec = money(summary["logistics_max_total"]) if summary["logistics_max_total"] is not None else None
    reserves_total_dec = money(summary["total_reserves_vnd"])
    committed_min_dec = (logi_min_dec + reserves_total_dec).quantize(CENT, rounding=ROUND_HALF_UP)
    committed_max_dec: Decimal | None = (
        None if logi_max_dec is None else (logi_max_dec + reserves_total_dec).quantize(CENT, rounding=ROUND_HALF_UP)
    )
    has_unknown = bool(summary["has_unknown_costs"])
    has_lb = bool(summary["has_lower_bound_costs"])
    has_strict_lb = any(
        stay.get("cost_status") == "LOWER_BOUND" and stay.get("lower_bound_operator") == ">"
        for stay in active_stays
    )
    has_insufficient = any(stay.get("cost_status") == "INSUFFICIENT_DATA" for stay in active_stays)
    lower_bound_operator = (">" if has_strict_lb else ">=") if has_lb else None

    if not active_transports and not active_stays:
        cost_status = "NONE"
    elif has_insufficient:
        cost_status = "INSUFFICIENT_DATA"
    elif has_unknown:
        cost_status = "UNKNOWN"
    elif has_lb:
        cost_status = "LOWER_BOUND"
    elif logi_max_dec is not None and logi_max_dec > logi_min_dec:
        cost_status = "RANGE"
    else:
        cost_status = "EXACT"

    logistics_exceeds = (
        (total_dec > 0 and (committed_min_dec > total_dec or (has_strict_lb and committed_min_dec >= total_dec)))
        or (total_dec == 0 and committed_min_dec > 0)
    )
    shortfall_min_dec = (
        (committed_min_dec - total_dec).quantize(CENT, rounding=ROUND_HALF_UP)
        if committed_min_dec > total_dec
        else Decimal("0.00")
    )
    remaining_max_dec = max(Decimal("0.00"), (total_dec - committed_min_dec).quantize(CENT, rounding=ROUND_HALF_UP))
    if logistics_exceeds or total_dec == 0:
        remaining_min_dec: Decimal | None = Decimal("0.00")
    elif committed_max_dec is not None and not has_unknown and not has_lb:
        remaining_min_dec = max(Decimal("0.00"), (total_dec - committed_max_dec).quantize(CENT, rounding=ROUND_HALF_UP))
    else:
        remaining_min_dec = None

    within_budget_certain: bool | None
    if logistics_exceeds:
        within_budget_certain = False
    elif has_unknown or has_lb or committed_max_dec is None:
        within_budget_certain = None
    elif total_dec == 0:
        within_budget_certain = True if committed_max_dec == 0 else False
    elif committed_max_dec <= total_dec:
        within_budget_certain = True
    else:
        within_budget_certain = None

    reserves_public = format_budget_reserves_public(norm_reserves)
    if norm_reserves is not None:
        if norm_reserves["meals_includes_itinerary_food"]:
            scope_note = (
                "Ngân sách hoạt động còn lại đã trừ phương tiện, lưu trú và các khoản dự trù "
                "(ăn uống, di chuyển nội thành, dự phòng). Các quán ăn/nhà hàng trong lịch trình "
                "được tính trong quỹ ăn uống meals_vnd (không cộng trùng), chỉ phần vượt meals_vnd "
                "mới trừ vào remaining_max_vnd; vé tham quan và cà phê trừ trực tiếp vào remaining_max_vnd."
            )
        else:
            scope_note = (
                "Ngân sách hoạt động còn lại đã trừ phương tiện, lưu trú và các khoản dự trù "
                "(ăn uống, di chuyển nội thành, dự phòng). Mọi điểm tham quan và ăn uống xếp thêm "
                "trong lịch trình đều tính cộng thêm vào remaining_max_vnd."
            )
    else:
        scope_note = (
            "Ngân sách hoạt động còn lại dành cho ăn uống, vé tham quan và trải nghiệm; "
            "phương tiện và lưu trú đã được tính riêng ở logistics_summary và không được trừ hai lần."
        )

    out: dict[str, Any] = {
        "currency": "VND",
        "total_trip_budget_vnd": float(total_dec),
        "transport_min_vnd": float(summary["transport_min_total"]),
        "transport_max_vnd": summary["transport_max_total"],
        "accommodation_min_vnd": float(summary["accommodation_min_total"]),
        "accommodation_max_vnd": summary["accommodation_max_total"],
        "logistics_min_vnd": float(logi_min_dec),
        "logistics_max_vnd": float(logi_max_dec) if logi_max_dec is not None else None,
        "logistics_cost_status": cost_status,
        "lower_bound_operator": lower_bound_operator,
        "has_unknown_logistics_costs": has_unknown,
        "has_lower_bound_logistics_costs": has_lb,
        "has_strict_lower_bound_logistics_costs": has_strict_lb,
        "remaining_min_vnd": float(remaining_min_dec) if remaining_min_dec is not None else None,
        "remaining_max_vnd": float(remaining_max_dec),
        "logistics_exceeds_budget": logistics_exceeds,
        "shortfall_min_vnd": float(shortfall_min_dec),
        "within_budget_certain": within_budget_certain,
        "managed_accommodation_place_ids": managed_place_ids,
        "budget_status_message": summary["budget_status_message"],
        "scope_note": scope_note,
    }
    if reserves_public is not None:
        out.update({
            "budget_reserves": reserves_public,
            "meals_reserve_vnd": reserves_public["meals_vnd"],
            "local_transport_reserve_vnd": reserves_public["local_transport_vnd"],
            "contingency_reserve_vnd": reserves_public["contingency_vnd"],
            "total_reserves_vnd": reserves_public["total_reserves_vnd"],
            "meals_includes_itinerary_food": reserves_public["meals_includes_itinerary_food"],
            "meal_accounting_mode": reserves_public["meal_accounting_mode"],
            "committed_min_vnd": float(committed_min_dec),
            "committed_max_vnd": float(committed_max_dec) if committed_max_dec is not None else None,
        })
    return out


def build_logistics_summary_for_ai(logistics: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Return a sanitized, allowlisted transport/stay summary for AI planning (never includes PII or booking references)."""
    if not logistics or not isinstance(logistics, Mapping):
        return None
    active_t = [
        leg
        for leg in logistics.get("transportation", ())
        if isinstance(leg, Mapping) and leg.get("booking_status") != "CANCELLED"
    ]
    active_a = [
        stay
        for stay in logistics.get("accommodations", ())
        if isinstance(stay, Mapping) and stay.get("booking_status") != "CANCELLED"
    ]
    if not active_t and not active_a:
        return None
    return {
        "transportation": [
            {
                "direction": leg.get("direction"),
                "transport_mode": leg.get("transport_mode"),
                "provider_name": leg.get("provider_name"),
                "departure_location": leg.get("departure_location"),
                "arrival_location": leg.get("arrival_location"),
                "meeting_location": leg.get("meeting_location"),
                "meeting_at": leg.get("meeting_at"),
                "departure_at": leg.get("departure_at"),
                "arrival_at": leg.get("arrival_at"),
                "passenger_count": leg.get("passenger_count"),
                "booking_status": leg.get("booking_status"),
                "selection_state": leg.get("selection_state"),
                "cost_status": leg.get("cost_status"),
            }
            for leg in active_t
        ],
        "accommodations": [
            {
                "place_id": stay.get("place_id"),
                "name": stay.get("name"),
                "accommodation_type": stay.get("accommodation_type"),
                "address": stay.get("address"),
                "checkin_at": stay.get("checkin_at"),
                "checkout_at": stay.get("checkout_at"),
                "nights": stay.get("nights"),
                "room_count": stay.get("room_count"),
                "unit_count": stay.get("unit_count"),
                "guest_count": stay.get("guest_count"),
                "latitude": stay.get("latitude"),
                "longitude": stay.get("longitude"),
                "booking_status": stay.get("booking_status"),
                "selection_state": stay.get("selection_state"),
                "cost_status": stay.get("cost_status"),
            }
            for stay in active_a
        ],
    }


def merge_checklist_items(
    existing_items: Sequence[Any] | None,
    *,
    generated_base_labels: Sequence[str] | None = None,
    logistics: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Merge auto-generated weather/base & logistics checklist tasks while preserving user items and checked state.

    Rules:
    - Never auto-mark personal items as checked.
    - Never remove user-added items.
    - Preserve existing checked state across regenerations.
    - Remove booking tasks once CONFIRMED or NOT_REQUIRED; reopen (checked=False) if CANCELLED.
    """
    existing_dicts: list[dict[str, Any]] = []
    for j, raw in enumerate(existing_items or ()):
        if isinstance(raw, Mapping):
            item = dict(raw)
            item.setdefault("checklist_id", f"chk_{j + 1}")
            item.setdefault("label", "")
            item.setdefault("category", "Chuẩn bị")
            item.setdefault("checked", False)
            existing_dicts.append(item)
        else:
            existing_dicts.append({
                "checklist_id": f"chk_{j + 1}",
                "label": str(raw),
                "category": "Chuẩn bị",
                "checked": False,
            })

    checked_by_id = {x["checklist_id"]: bool(x.get("checked", False)) for x in existing_dicts}
    checked_by_label = {x["label"]: bool(x.get("checked", False)) for x in existing_dicts if x.get("label")}

    # Separate user-added items from auto-generated base & logistics items.
    user_items: list[dict[str, Any]] = []
    prior_base_items: list[dict[str, Any]] = []
    for item in existing_dicts:
        cid = str(item["checklist_id"])
        if cid.startswith(LOGISTICS_CHECKLIST_PREFIX):
            continue
        if (
            item.get("source") == "USER"
            or item.get("is_custom") is True
            or cid.startswith("chk_custom_")
            or (not cid.startswith("chk_"))
        ):
            user_items.append(item)
        else:
            prior_base_items.append(item)

    # 1. Base / weather items (regenerate if generated_base_labels provided, else keep prior).
    merged: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    if generated_base_labels is not None:
        for idx, label in enumerate(dict.fromkeys(generated_base_labels), start=1):
            cid = f"chk_{idx}"
            merged.append({
                "checklist_id": cid,
                "label": label,
                "category": "Chuẩn bị",
                "checked": checked_by_label.get(label, False),
                "source": "SYSTEM",
            })
            seen_ids.add(cid)
    else:
        for item in prior_base_items:
            cid = item["checklist_id"]
            if cid not in seen_ids:
                merged.append(item)
                seen_ids.add(cid)

    # 2. Deterministic logistics tasks (no duplicates, reflect CONFIRMED/NOT_REQUIRED/CANCELLED).
    logi = logistics or {}
    has_flight = False
    for leg in logi.get("transportation", []):
        tid = leg["transport_id"]
        status = leg.get("booking_status", "UNKNOWN")
        mode = leg.get("transport_mode", "UNDECIDED")
        dir_label = "chiều đi" if leg.get("direction") == "OUTBOUND" else "chiều về"
        mode_label = _MODE_LABELS_VI.get(mode, "phương tiện")

        if mode == "FLIGHT" and status != "CANCELLED":
            has_flight = True

        if status in ("UNKNOWN", "NOT_BOOKED", "PENDING", "CANCELLED"):
            cid = f"{LOGISTICS_CHECKLIST_PREFIX}book_transport_{tid}"
            if status == "CANCELLED":
                label = f"Đặt lại vé {mode_label} {dir_label} (vé trước đã hủy)"
                checked = False
            else:
                label = f"Đặt vé {mode_label} {dir_label}"
                checked = checked_by_id.get(cid, False)
            if cid not in seen_ids:
                merged.append({
                    "checklist_id": cid,
                    "label": label,
                    "category": "Di chuyển",
                    "checked": checked,
                    "source": "LOGISTICS",
                })
                seen_ids.add(cid)

        if status != "CANCELLED" and (leg.get("meeting_location") or leg.get("meeting_at")):
            cid = f"{LOGISTICS_CHECKLIST_PREFIX}meeting_{tid}"
            time_suffix = ""
            if leg.get("meeting_at"):
                try:
                    m_dt = _parse_optional_dt(leg["meeting_at"], "meeting_at")
                    if m_dt is not None:
                        time_suffix = f" lúc {m_dt.strftime('%H:%M')}"
                except ValueError:
                    time_suffix = ""
            loc_suffix = f": {leg['meeting_location']}" if leg.get("meeting_location") else ""
            if cid not in seen_ids:
                merged.append({
                    "checklist_id": cid,
                    "label": f"Xác nhận điểm tập trung {dir_label}{time_suffix}{loc_suffix}",
                    "category": "Di chuyển",
                    "checked": checked_by_id.get(cid, False),
                    "source": "LOGISTICS",
                })
                seen_ids.add(cid)

    for stay in logi.get("accommodations", []):
        aid = stay["accommodation_id"]
        status = stay.get("booking_status", "UNKNOWN")
        name = stay["name"]

        if status in ("UNKNOWN", "NOT_BOOKED", "PENDING", "CANCELLED"):
            cid = f"{LOGISTICS_CHECKLIST_PREFIX}book_stay_{aid}"
            if status == "CANCELLED":
                label = f"Đặt lại phòng tại {name} (đặt phòng trước đã hủy)"
                checked = False
            else:
                label = f"Đặt phòng tại {name}"
                checked = checked_by_id.get(cid, False)
            if cid not in seen_ids:
                merged.append({
                    "checklist_id": cid,
                    "label": label,
                    "category": "Lưu trú",
                    "checked": checked,
                    "source": "LOGISTICS",
                })
                seen_ids.add(cid)

        if status not in ("CANCELLED", "NOT_REQUIRED"):
            cid = f"{LOGISTICS_CHECKLIST_PREFIX}checkin_stay_{aid}"
            if cid not in seen_ids:
                merged.append({
                    "checklist_id": cid,
                    "label": f"Xác nhận thời gian nhận phòng tại {name}",
                    "category": "Lưu trú",
                    "checked": checked_by_id.get(cid, False),
                    "source": "LOGISTICS",
                })
                seen_ids.add(cid)

    if has_flight:
        cid = f"{LOGISTICS_CHECKLIST_PREFIX}docs_flight"
        if cid not in seen_ids:
            merged.append({
                "checklist_id": cid,
                "label": "Kiểm tra CCCD/hộ chiếu và quy định hành lý máy bay",
                "category": "Giấy tờ",
                "checked": checked_by_id.get(cid, False),
                "source": "LOGISTICS",
            })
            seen_ids.add(cid)

    # 3. Always preserve user-added items at the end without altering their checked state.
    for u_item in user_items:
        cid = u_item["checklist_id"]
        if cid not in seen_ids:
            merged.append(u_item)
            seen_ids.add(cid)

    return merged


async def compute_logistics_transfer_checks(
    logistics: Mapping[str, Any],
    first_sightseeing_place: Any | None,
    route_provider: Callable[..., Awaitable[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Estimate/verify transfers from arrival station to lodging and from lodging to first stop.

    Never fabricates verified travel times: emits explicit warnings when unverified or missing coordinates.
    """
    checks: list[dict[str, Any]] = []
    outbound = next(
        (leg for leg in logistics.get("transportation", []) if leg.get("direction") == "OUTBOUND" and leg.get("booking_status") != "CANCELLED"),
        None,
    )
    stay = next(
        (s for s in logistics.get("accommodations", []) if s.get("booking_status") != "CANCELLED"),
        None,
    )

    async def _check_leg(leg_name: str, a_label: str, a_coords: tuple[float, float] | None, b_label: str, b_coords: tuple[float, float] | None):
        if a_coords is None or b_coords is None:
            checks.append({
                "leg": leg_name,
                "from": a_label,
                "to": b_label,
                "distance_km": None,
                "duration_mins": None,
                "verified": False,
                "warning": f"Chưa đủ tọa độ để kiểm tra quãng đường từ {a_label} đến {b_label}.",
            })
            return
        try:
            route = await route_provider(a_coords, b_coords, "driving")
        except Exception:
            route = estimate_route(a_coords, b_coords, "driving")
        verified = bool(route.get("verified") is True)
        checks.append({
            "leg": leg_name,
            "from": a_label,
            "to": b_label,
            "distance_km": route.get("distance_km"),
            "duration_mins": route.get("duration_mins"),
            "source": route.get("source"),
            "verified": verified,
            "warning": None if verified else f"Thời gian di chuyển từ {a_label} đến {b_label} chỉ là ước tính, chưa xác minh qua dịch vụ định tuyến.",
        })

    stay_coords = (float(stay["latitude"]), float(stay["longitude"])) if (stay and stay.get("latitude") is not None and stay.get("longitude") is not None) else None
    if outbound and stay:
        arr_coords = (
            (float(outbound["arrival_latitude"]), float(outbound["arrival_longitude"]))
            if (outbound.get("arrival_latitude") is not None and outbound.get("arrival_longitude") is not None)
            else None
        )
        await _check_leg(
            "arrival_to_accommodation",
            outbound.get("arrival_location") or "Điểm đến phương tiện",
            arr_coords,
            stay["name"],
            stay_coords,
        )

    if stay and first_sightseeing_place is not None:
        p_lat = getattr(first_sightseeing_place, "latitude", None)
        p_lng = getattr(first_sightseeing_place, "longitude", None)
        p_coords = (float(p_lat), float(p_lng)) if (p_lat is not None and p_lng is not None) else None
        await _check_leg(
            "accommodation_to_first_activity",
            stay["name"],
            stay_coords,
            getattr(first_sightseeing_place, "name", "Điểm tham quan đầu tiên"),
            p_coords,
        )

    return checks


def compute_logistics_completeness(
    schedule: ResolvedSchedule | None,
    logistics: Mapping[str, Any],
) -> dict[str, Any]:
    """Summarize whether transport/accommodation info still needs user input (Task 9 #2)."""
    outbound_legs = [
        leg for leg in logistics.get("transportation", [])
        if leg.get("direction") == "OUTBOUND" and leg.get("booking_status") != "CANCELLED"
    ]
    has_outbound_times = any(leg.get("departure_at") and leg.get("arrival_at") for leg in outbound_legs) or (
        schedule is not None and schedule.destination_arrival_at is not None
    )
    origin_city = schedule.origin_city if schedule is not None else None
    needs_transport_schedule = bool(
        (origin_city and not has_outbound_times)
        or any(leg.get("schedule_status") == "NEEDS_SCHEDULE_INFO" for leg in logistics.get("transportation", []))
    )
    warnings: list[str] = []
    if needs_transport_schedule:
        warnings.append("Chưa có giờ khởi hành/đến nơi cụ thể; thông tin di chuyển chưa được xác minh.")
    recs = logistics.get("recommendations")
    if isinstance(recs, dict):
        for sec_key in ("transport", "accommodation"):
            sec = recs.get(sec_key)
            if isinstance(sec, dict):
                for w in sec.get("warnings") or []:
                    if isinstance(w, str) and w and w not in warnings:
                        warnings.append(w)
    return {
        "needs_transport_schedule": needs_transport_schedule,
        "has_verified_transport_schedule": False,
        "warnings": warnings,
    }
