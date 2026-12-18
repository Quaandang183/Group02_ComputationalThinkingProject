#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TRIPWISE - Automatic Database Seed Script (seed.py)
Đọc dữ liệu địa điểm sạch từ raw_data/dalat_places_cleaned.json và nạp tự động
vào Database (hỗ trợ cả PostgreSQL / Supabase lẫn SQLite) theo cơ chế idempotent.
"""

import json
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import inspect, text

# Thêm đường dẫn backend vào sys.path để import chuẩn 'app.'
CURRENT_DIR = Path(__file__).resolve().parent
BACKEND_DIR = CURRENT_DIR.parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.database.connection import Base, SessionLocal, engine
from app.database.models import (
    ActivityCheckin,
    Expense,
    ExpenseSplit,
    Itinerary,
    Notification,
    Place,
    Trip,
    TripMember,
    User,
    UserProfile,
)

RAW_DATA_PATH = CURRENT_DIR / "raw_data" / "dalat_places_cleaned.json"
DEMO_DATA_PATH = CURRENT_DIR / "raw_data" / "demo_seed_data.json"

TIME_RANGE_RE = re.compile(r"(\d{1,2}:\d{2})\s*[–\-~]+\s*(\d{1,2}:\d{2})")
PRICE_NUM_RE = re.compile(r"(\d+(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)\s*(k|nghìn|tr|triệu|đ|vnd)?", re.IGNORECASE)

DAY_MAP = {
    "thứ hai": "mon",
    "thứ 2": "mon",
    "thứ ba": "tue",
    "thứ 3": "tue",
    "thứ tư": "wed",
    "thứ 4": "wed",
    "thứ năm": "thu",
    "thứ 5": "thu",
    "thứ sáu": "fri",
    "thứ 6": "fri",
    "thứ bảy": "sat",
    "thứ 7": "sat",
    "chủ nhật": "sun",
}

WEEKDAY_ORDER = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY_NAMES_REGEX = "|".join(sorted((re.escape(k) for k in DAY_MAP), key=len, reverse=True))
# Note: Google Maps scraped Vietnamese strings concatenate day names directly with times/text
# (e.g. "Thứ Bảy05:15–06:15", "Chủ NhậtMở cửa cả ngày", "Thứ BaĐóng cửa"), so no trailing \b.
DAY_NAME_RE = re.compile(rf"(?<!\w)({_DAY_NAMES_REGEX})", re.IGNORECASE)
DAY_RANGE_RE = re.compile(
    rf"(?<!\w)({_DAY_NAMES_REGEX})\s*(?:[–\-~]|đến|tới)\s*({_DAY_NAMES_REGEX})",
    re.IGNORECASE,
)

EXCLUDED_STATUS_PREFIX = "excluded"
EXCLUDED_STATUSES = frozenset({"excluded_non_dalat", "excluded", "archived", "revoked"})
EXPLICIT_NON_VERIFIED_STATUSES = frozenset({"unverified", "needs_review", "pending_review", "rejected"})
NON_TICKET_PRICE_UNITS = frozenset({"per_room_per_night", "per_whole_unit_per_night"})
NON_TICKET_PRICE_TYPES = frozenset({"room_rate", "whole_unit_rate", "lower_bound"})
CORE_VERIFICATION_FIELDS = (
    "name",
    "address",
    "latitude",
    "longitude",
    "opening_hours_raw",
    "ticket_price",
    "weather_suitability",
)

TEMP_STATUS_KEYWORDS = (
    "đang mở cửa",
    "đóng cửa vào",
    "đã đóng cửa",
    "đóng cửa hôm nay",
    "đóng cửa sau",
    "sắp đóng cửa",
    "sắp mở cửa",
    "mở cửa lúc",
    "tạm đóng cửa",
    "tạm nghỉ",
)

OPEN_24H_KEYWORDS = (
    "cả ngày",
    "24 giờ",
    "24/24",
    "24h",
)

CLOSED_DAY_KEYWORDS = (
    "đóng cửa",
    "nghỉ",
    "closed",
)


def ensure_places_schema_columns(bind_engine=engine) -> List[str]:
    """
    R01: Nâng cấp an toàn bảng `places` đang có sẵn dữ liệu mà không xóa bảng.
    Trả về danh sách các cột vừa được bổ sung.
    """
    insp = inspect(bind_engine)
    if "places" not in insp.get_table_names():
        return []

    existing_cols = {c["name"] for c in insp.get_columns("places")}
    dialect = bind_engine.dialect.name
    json_sql = "JSONB DEFAULT '{}'::jsonb" if dialect == "postgresql" else "TEXT"
    ts_sql = "TIMESTAMPTZ" if dialect == "postgresql" else "DATETIME"

    needed = {
        "opening_hours_raw": "TEXT",
        "opening_schedule": json_sql,
        "price_metadata": json_sql,
        "weather_suitability": "VARCHAR(30)",
        "source_type": "VARCHAR(50)",
        "verified_at": ts_sql,
    }
    added: List[str] = []
    with bind_engine.begin() as conn:
        for col_name, col_def in needed.items():
            if col_name not in existing_cols:
                conn.execute(text(f"ALTER TABLE places ADD COLUMN {col_name} {col_def}"))
                added.append(col_name)
    return added


def _pad_hhmm(hhmm: str) -> Optional[str]:
    """Chuẩn hóa chuỗi giờ H:MM hoặc HH:MM về HH:MM (00:00..23:59)."""
    parts = hhmm.strip().split(":")
    if len(parts) != 2:
        return None
    try:
        h, m = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return f"{h:02d}:{m:02d}"


def _normalize_utc(dt: Optional[datetime]) -> Optional[datetime]:
    """Chuẩn hóa datetime về timezone UTC (SQLite có thể trả về naive UTC datetime)."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_iso_datetime(value: Optional[Any]) -> Optional[datetime]:
    """Chuyển chuỗi ISO-8601 (hoặc datetime) thành datetime UTC (trả None nếu lỗi định dạng)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return _normalize_utc(value)
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    try:
        dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        return _normalize_utc(dt)
    except ValueError:
        return None


def _parse_verified_at(value: Any, run_time: datetime) -> Tuple[Optional[datetime], bool, bool]:
    """
    Phân tích và kiểm tra `verified_at` so với `run_time` (UTC).
    Trả về `(parsed_utc_dt, was_provided, is_invalid)`:
    - Không lấy `run_time` làm `verified_at`.
    - Từ chối chuỗi sai định dạng, kiểu dữ liệu không hợp lệ, hoặc mốc thời gian ở tương lai (> run_time).
    """
    if value is None:
        return None, False, False
    if isinstance(value, str) and not value.strip():
        return None, False, False
    parsed = _parse_iso_datetime(value)
    if parsed is None:
        return None, True, True
    ref_time = _normalize_utc(run_time) or datetime.now(timezone.utc)
    if parsed > ref_time:
        return None, True, True
    return parsed, True, False


def _is_valid_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _values_differ(old_val: Any, new_val: Any) -> bool:
    if old_val is None and new_val is None:
        return False
    if old_val is None or new_val is None:
        return True
    if _is_valid_number(old_val) and _is_valid_number(new_val):
        return abs(float(old_val) - float(new_val)) > 1e-7
    return old_val != new_val


def _parse_gps_pair(place_dict: Dict[str, Any]) -> Tuple[Optional[float], Optional[float], bool]:
    """
    Phân tích cặp tọa độ (lat, lng) như một đơn vị nguyên tử:
    - Chỉ hợp lệ khi CẢ hai đều là số hữu hạn và nằm trong biên lãnh thổ Việt Nam.
    - Nếu thiếu một tọa độ hoặc ngoài biên -> trả `(None, None, False)`.
    """
    lat = place_dict.get("lat")
    lng = place_dict.get("lng")
    if _is_valid_number(lat) and _is_valid_number(lng):
        lat_val, lng_val = float(lat), float(lng)
        if 8.0 <= lat_val <= 24.0 and 102.0 <= lng_val <= 110.0:
            return lat_val, lng_val, True
    return None, None, False


def _is_excluded_status(status: Optional[str]) -> bool:
    if not isinstance(status, str):
        return False
    s = status.strip().lower()
    return bool(s) and (s in EXCLUDED_STATUSES or s.startswith(EXCLUDED_STATUS_PREFIX))


def _is_legacy_place_row(existing: Place) -> bool:
    """
    Nhận diện bản ghi cũ từ schema trước PR #38 (chưa từng có bất kỳ cột metadata mới nào được nạp).
    """
    return (
        not existing.opening_schedule
        and not existing.price_metadata
        and existing.opening_hours_raw is None
        and existing.weather_suitability is None
        and existing.source_type is None
        and existing.verified_at is None
    )


def _has_meaningful_price(ticket_price: Optional[float], price_meta: Optional[Dict[str, Any]]) -> bool:
    if ticket_price is not None:
        return True
    if not isinstance(price_meta, dict):
        return False
    if price_meta.get("price_min") is not None or price_meta.get("price_max") is not None:
        return True
    if price_meta.get("price_type") in ("ticket", "estimated_per_person", "room_rate", "whole_unit_rate", "lower_bound"):
        return True
    if price_meta.get("unit") in ("ticket", "per_person", "per_room_per_night", "per_whole_unit_per_night"):
        return True
    return False


def _is_semantic_non_ticket_price(price_meta: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(price_meta, dict):
        return False
    return (
        price_meta.get("unit") in NON_TICKET_PRICE_UNITS
        or price_meta.get("price_type") in NON_TICKET_PRICE_TYPES
    )


def _expand_day_range(start_code: str, end_code: str) -> List[str]:
    start_idx = WEEKDAY_ORDER.index(start_code)
    end_idx = WEEKDAY_ORDER.index(end_code)
    if start_idx <= end_idx:
        return list(WEEKDAY_ORDER[start_idx : end_idx + 1])
    return list(WEEKDAY_ORDER[start_idx:]) + list(WEEKDAY_ORDER[: end_idx + 1])


def _extract_shifts(text_segment: str) -> List[Dict[str, Any]]:
    shifts: List[Dict[str, Any]] = []
    for o_raw, c_raw in TIME_RANGE_RE.findall(text_segment):
        o_pad, c_pad = _pad_hhmm(o_raw), _pad_hhmm(c_raw)
        if o_pad and c_pad:
            shifts.append({"open": o_pad, "close": c_pad, "overnight": c_pad <= o_pad})
    return shifts


def parse_opening_schedule(opening_hours: Optional[str]) -> Tuple[Optional[str], Optional[str], Dict[str, Any]]:
    """
    R04 / DB-F04: Phân tích `opening_hours` thành `(open_time, close_time, opening_schedule)`:
    - Nhận diện cấu trúc lịch tuần (có tên thứ) TRƯỚC khi xử lý từ khóa mở cửa cả ngày toàn cục.
    - Xử lý từng ngày độc lập: hỗ trợ một ngày 24h, một ngày đóng cửa, nhiều ca, giờ qua đêm,
      các khoảng giờ viết liền nhau, thiếu thông tin một ngày, và dải thứ (VD: Thứ Hai - Chủ Nhật).
    - Phân biệt rõ `OPEN` (`closed=False`), `CLOSED` (`closed=True`), và `UNKNOWN` (`closed=None`).
    - Không tự điền lịch cho những ngày thiếu dữ liệu.
    - Chỉ điền `(open_time, close_time)` chung khi lịch đồng nhất cả 7 ngày hoặc khung giờ đơn chung.
    - Không tự suy diễn giờ tham quan từ `"Đang mở cửa"` hoặc giờ `"Check-in/Check-out"`, `"Nhận/Trả phòng"`.
    """
    if not opening_hours or not isinstance(opening_hours, str):
        return None, None, {"status": "unknown", "raw": None, "days": {}}

    raw = opening_hours.strip()
    if not raw:
        return None, None, {"status": "unknown", "raw": "", "days": {}}

    lower = raw.lower()

    if any(k in lower for k in ("nhận phòng", "trả phòng", "check-in", "check-out")):
        return None, None, {"status": "checkin_checkout_only", "raw": raw, "days": {}}

    # 1. Nhận diện cấu trúc lịch theo thứ TRƯỚC khi kiểm tra từ khóa "cả ngày" toàn cục
    if DAY_NAME_RE.search(raw):
        segments = [seg.strip() for seg in re.split(r"[|\n;]+", raw) if seg.strip()]
        days_schedule: Dict[str, Any] = {}
        for seg in segments:
            seg_l = seg.lower()
            range_match = DAY_RANGE_RE.search(seg)
            if range_match:
                d_start = DAY_MAP[range_match.group(1).lower()]
                d_end = DAY_MAP[range_match.group(2).lower()]
                target_days = _expand_day_range(d_start, d_end)
                content_part = seg[range_match.end() :]
            else:
                day_matches = DAY_NAME_RE.findall(seg)
                if not day_matches:
                    continue
                target_days = []
                for dm in day_matches:
                    code = DAY_MAP[dm.lower()]
                    if code not in target_days:
                        target_days.append(code)
                first_match = DAY_NAME_RE.search(seg)
                content_part = seg[first_match.end() :] if first_match else seg

            content_l = content_part.lower()
            if any(k in content_l for k in OPEN_24H_KEYWORDS):
                day_info: Dict[str, Any] = {
                    "state": "OPEN",
                    "closed": False,
                    "open_24h": True,
                    "shifts": [{"open": "00:00", "close": "23:59", "overnight": False}],
                }
            elif any(k in content_l for k in CLOSED_DAY_KEYWORDS):
                day_info = {"state": "CLOSED", "closed": True, "shifts": []}
            else:
                shifts = _extract_shifts(content_part)
                if shifts:
                    day_info = {"state": "OPEN", "closed": False, "shifts": shifts}
                else:
                    day_info = {"state": "UNKNOWN", "closed": None, "shifts": []}

            for code in target_days:
                days_schedule[code] = {
                    **day_info,
                    "shifts": [dict(s) for s in day_info["shifts"]],
                }

        if days_schedule:
            if len(days_schedule) == 7 and all(info.get("open_24h") is True for info in days_schedule.values()):
                return "00:00", "23:59", {"status": "open_24h", "raw": raw, "days": days_schedule}
            if len(days_schedule) == 7 and all(
                info.get("state") == "OPEN" and info.get("closed") is False and len(info.get("shifts", [])) == 1
                for info in days_schedule.values()
            ):
                unique_pairs = {(info["shifts"][0]["open"], info["shifts"][0]["close"]) for info in days_schedule.values()}
                if len(unique_pairs) == 1:
                    o_t, c_t = next(iter(unique_pairs))
                    return o_t, c_t, {"status": "weekly_uniform", "raw": raw, "days": days_schedule}
            return None, None, {"status": "weekly_variable", "raw": raw, "days": days_schedule}

    # 2. Trạng thái tạm thời (không có lịch tuần) — không đủ căn cứ cả tuần
    if any(k in lower for k in TEMP_STATUS_KEYWORDS):
        return None, None, {"status": "temporary_status_only", "raw": raw, "days": {}}

    # 3. Chuỗi mở cửa 24h / cả ngày không có tên thứ
    if any(k in lower for k in OPEN_24H_KEYWORDS):
        days = {
            d: {
                "state": "OPEN",
                "closed": False,
                "open_24h": True,
                "shifts": [{"open": "00:00", "close": "23:59", "overnight": False}],
            }
            for d in WEEKDAY_ORDER
        }
        return "00:00", "23:59", {"status": "open_24h", "raw": raw, "days": days}

    # 4. Chuỗi đơn không có thứ (VD: "18:00–02:00", "08:00–12:00, 14:00–21:00", "05:15–06:1517:15–18:15")
    shifts = _extract_shifts(raw)
    if len(shifts) == 1:
        return shifts[0]["open"], shifts[0]["close"], {"status": "daily_single_shift", "raw": raw, "shifts": shifts}
    if len(shifts) > 1:
        return None, None, {"status": "daily_multi_shift", "raw": raw, "shifts": shifts}

    return None, None, {"status": "unparsed", "raw": raw, "days": {}}


def parse_opening_hours(opening_hours: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """Giữ chữ ký cũ trả về `(open_time, close_time)` dựa trên `parse_opening_schedule()`."""
    o_t, c_t, _ = parse_opening_schedule(opening_hours)
    return o_t, c_t


def parse_weather_suitability(place_dict: Dict[str, Any]) -> Tuple[Optional[str], Optional[bool]]:
    """
    Đọc `extra_data.weather_suitability` (hoặc top-level `weather_suitability` / boolean `is_indoor`)
    giữ nguyên 4 trạng thái:
    - 'Trong nhà' -> is_indoor = True
    - 'Ngoài trời' -> is_indoor = False
    - 'Cả hai' -> is_indoor = True (dùng được khi trời mưa)
    - None / chưa rõ -> is_indoor = None (không tự gán thành ngoài trời)
    """
    extra = place_dict.get("extra_data") if isinstance(place_dict.get("extra_data"), dict) else {}
    ws = extra.get("weather_suitability")
    if not _is_non_empty_str(ws):
        ws = place_dict.get("weather_suitability")
    if _is_non_empty_str(ws):
        ws_clean = ws.strip()
        lower = ws_clean.lower()
        if "trong nhà" in lower:
            return "Trong nhà", True
        if "ngoài trời" in lower:
            return "Ngoài trời", False
        if "cả hai" in lower:
            return "Cả hai", True
        return ws_clean, None
    if isinstance(place_dict.get("is_indoor"), bool):
        return None, place_dict["is_indoor"]
    return None, None


def _parse_vnd_amount(raw_num: str, unit_hint: Optional[str]) -> float:
    if re.fullmatch(r"\d+(?:[.,]\d{3})+", raw_num):
        cleaned = raw_num.replace(".", "").replace(",", "")
    else:
        cleaned = raw_num.replace(".", "").replace(",", ".")
    val = float(cleaned)
    u = (unit_hint or "").lower()
    if u in ("k", "nghìn"):
        return val * 1000.0
    if u in ("tr", "triệu"):
        return val * 1_000_000.0
    return val


def extract_price_info(place_dict: Dict[str, Any]) -> Tuple[Optional[float], Dict[str, Any]]:
    """
    R02: Chuẩn hóa thông tin giá từ `budget_tier` và `extra_data.price_range_vnd`:
    - Giữ chuỗi gốc, tiền tệ, đơn vị, giá min/max, `price_type`, `operator`, nguồn và ngày tra cứu.
    - KHÔNG đưa giá phòng (`per_room_per_night`), nguyên căn (`per_whole_unit_per_night`),
      hoặc cận dưới (`> 1,000,000 VND`) vào `ticket_price` (để `ticket_price = None`).
    - Phân biệt rõ vé miễn phí (`0.0`, `price_type="ticket"`), vé có giá (`price_type="ticket"`),
      và chi phí ăn uống ước tính theo người (`price_type="estimated_per_person"`).
    """
    extra = place_dict.get("extra_data") if isinstance(place_dict.get("extra_data"), dict) else {}
    budget_tier = place_dict.get("budget_tier")
    source = place_dict.get("source_type") or "raw_data"
    checked_at = place_dict.get("verified_at") or place_dict.get("price_checked_at")

    # 1. Object budget_tier có estimated_cost_per_person_vnd
    if isinstance(budget_tier, dict):
        cost = budget_tier.get("estimated_cost_per_person_vnd")
        if _is_valid_number(cost) and float(cost) >= 0.0:
            val = float(cost)
            is_free_ticket = val == 0.0
            return val, {
                "currency": "VND",
                "price_min": val,
                "price_max": val,
                "unit": "ticket" if is_free_ticket else "per_person",
                "price_type": "ticket" if is_free_ticket else "estimated_per_person",
                "operator": "=",
                "raw_text": extra.get("price_range_vnd") or f"{int(val)} VND/người",
                "tier": budget_tier.get("tier"),
                "source": source,
                "checked_at": checked_at,
            }

    # 2. Chuỗi extra_data.price_range_vnd hoặc budget_tier dạng chuỗi
    raw_text = extra.get("price_range_vnd")
    if not raw_text and isinstance(budget_tier, str):
        raw_text = budget_tier
    if isinstance(raw_text, str) and raw_text.strip():
        raw_clean = raw_text.strip()
        lower = raw_clean.lower()

        if "miễn phí" in lower or "free" in lower or lower in ("0", "0đ", "0 đ", "0 vnd"):
            return 0.0, {
                "currency": "VND",
                "price_min": 0.0,
                "price_max": 0.0,
                "unit": "ticket",
                "price_type": "ticket",
                "operator": "=",
                "raw_text": raw_clean,
                "source": source,
                "checked_at": checked_at,
            }

        # Xác định đơn vị rõ ràng từ chuỗi nguồn (không đoán từ con số)
        unit = "unknown"
        price_type = "unknown"
        if "nguyên căn" in lower:
            unit, price_type = "per_whole_unit_per_night", "whole_unit_rate"
        elif "phòng" in lower or "/ đêm" in lower or "/đêm" in lower or "đêm" in lower:
            unit, price_type = "per_room_per_night", "room_rate"
        elif "vé" in lower:
            unit, price_type = "ticket", "ticket"
        elif "người" in lower or "/pax" in lower:
            unit, price_type = "per_person", "estimated_per_person"

        matches = PRICE_NUM_RE.findall(raw_clean)
        nums = [_parse_vnd_amount(n, u) for n, u in matches if n]
        nums = [x for x in nums if x == 0 or x >= 1000]

        if raw_clean.startswith(">") or "trên " in lower or "từ " in lower:
            if nums:
                return None, {
                    "currency": "VND",
                    "price_min": nums[0],
                    "price_max": None,
                    "unit": unit,
                    "price_type": "lower_bound",
                    "operator": ">",
                    "raw_text": raw_clean,
                    "source": source,
                    "checked_at": checked_at,
                }

        if nums:
            p_min, p_max = min(nums), max(nums)
            # Chỉ gán ticket_price cho vé hoặc giá ước tính/người rõ ràng; KHÔNG gán giá phòng/nguyên căn/unknown
            ticket_val = float(p_min) if unit in ("ticket", "per_person") else None
            return ticket_val, {
                "currency": "VND",
                "price_min": p_min,
                "price_max": p_max,
                "unit": unit,
                "price_type": price_type,
                "operator": "range" if p_min != p_max else "=",
                "raw_text": raw_clean,
                "source": source,
                "checked_at": checked_at,
            }

    return None, {
        "currency": "VND",
        "price_min": None,
        "price_max": None,
        "unit": "unknown",
        "price_type": "unknown",
        "operator": None,
        "raw_text": raw_text.strip() if isinstance(raw_text, str) else None,
        "source": source,
        "checked_at": checked_at,
    }


def _extract_ticket_price(place_dict: Dict[str, Any]) -> Optional[float]:
    """Giữ tương thích ngược trả về `ticket_price` từ `extract_price_info()`."""
    price, _ = extract_price_info(place_dict)
    return price


def map_place_record(p: Dict[str, Any], now_utc: datetime) -> Dict[str, Any]:
    """
    Hàm ánh xạ dùng chung cho cả thêm mới và cập nhật Place từ raw_data JSON.
    R03 / DB-F02: `verified_at` chỉ lấy từ nguồn hợp lệ (không tự gán `now_utc`, từ chối tương lai/lỗi định dạng).
    """
    extra = p.get("extra_data") if isinstance(p.get("extra_data"), dict) else {}
    open_t, close_t, schedule = parse_opening_schedule(p.get("opening_hours"))
    weather_suit, is_indoor = parse_weather_suitability(p)
    ticket_price, price_meta = extract_price_info(p)

    duration = extra.get("estimated_duration_mins")
    avg_duration = int(duration) if _is_valid_number(duration) and float(duration) > 0 else None

    lat_val, lng_val, _ = _parse_gps_pair(p)

    tags = p.get("travel_style_json") or p.get("travel_style") or []
    if not isinstance(tags, list):
        tags = []

    run_time = _normalize_utc(now_utc) or datetime.now(timezone.utc)
    raw_verified_at, _, verified_at_invalid = _parse_verified_at(p.get("verified_at"), run_time)
    raw_status_val = p.get("verification_status")
    raw_status = raw_status_val.strip() if _is_non_empty_str(raw_status_val) else "unverified"
    if raw_status == "verified" and verified_at_invalid:
        raw_status = "needs_review"

    raw_name = p.get("name")
    name_val = raw_name.strip() if _is_non_empty_str(raw_name) else "Chưa đặt tên"
    raw_city = p.get("city")
    city_val = raw_city.strip() if _is_non_empty_str(raw_city) else "Đà Lạt"
    raw_images = p.get("images")
    images_val = raw_images if isinstance(raw_images, list) else []
    raw_rating = p.get("rating_score")
    rating_val = raw_rating if _is_valid_number(raw_rating) else None

    return {
        "id": p["place_id"],
        "name": name_val,
        "city": city_val,
        "category": p.get("category") if _is_non_empty_str(p.get("category")) else None,
        "address": p.get("address") if _is_non_empty_str(p.get("address")) else None,
        "latitude": lat_val,
        "longitude": lng_val,
        "open_time": open_t,
        "close_time": close_t,
        "opening_hours_raw": p.get("opening_hours") if _is_non_empty_str(p.get("opening_hours")) else None,
        "opening_schedule": schedule,
        "avg_duration_mins": avg_duration,
        "ticket_price": ticket_price,
        "price_metadata": price_meta,
        "is_indoor": is_indoor,
        "weather_suitability": weather_suit,
        "cultural_note": p.get("must_try_signature") if _is_non_empty_str(p.get("must_try_signature")) else None,
        "tags": tags,
        "rating_score": rating_val,
        "image_url": p.get("cover_image_url") if _is_non_empty_str(p.get("cover_image_url")) else None,
        "cover_image_url": p.get("cover_image_url") if _is_non_empty_str(p.get("cover_image_url")) else None,
        "images": images_val,
        "google_maps_url": p.get("google_maps_url") if _is_non_empty_str(p.get("google_maps_url")) else None,
        "source_type": p.get("source_type") if _is_non_empty_str(p.get("source_type")) else None,
        "verification_status": raw_status,
        "verified_at": raw_verified_at,
        "updated_at": run_time,
    }


def _hash_demo_password(plain_password: str) -> str:
    """Băm mật khẩu demo bằng Bcrypt (cảnh báo rõ nếu môi trường chưa cài passlib/bcrypt)."""
    try:
        from app.core.security import get_password_hash
        return get_password_hash(plain_password)
    except Exception:
        import hashlib
        print("⚠️ [WARN] Chưa cài passlib/bcrypt — dùng SHA-256 tạm.")
        return "sha256$" + hashlib.sha256(plain_password.encode("utf-8")).hexdigest()


def seed_demo_data(db) -> dict:
    """Nạp bộ dữ liệu mẫu Demo hoàn chỉnh từ raw_data/demo_seed_data.json theo cơ chế idempotent."""
    if not DEMO_DATA_PATH.exists():
        print(f"⚠️ Không tìm thấy file dữ liệu demo tại {DEMO_DATA_PATH}, bỏ qua bước nạp demo.")
        return {}

    with open(DEMO_DATA_PATH, "r", encoding="utf-8") as f:
        demo = json.load(f)

    now_utc = datetime.now(timezone.utc)
    stats = {
        "extra_places": 0,
        "users": 0,
        "trips": 0,
        "members": 0,
        "itineraries": 0,
        "checkins": 0,
        "notifications": 0,
        "expenses": 0,
    }

    for p in demo.get("extra_places", []):
        if not db.query(Place).filter(Place.id == p["id"]).first():
            db.add(
                Place(
                    id=p["id"],
                    name=p["name"],
                    city=p.get("city"),
                    category=p.get("category"),
                    address=p.get("address"),
                    latitude=p.get("latitude"),
                    longitude=p.get("longitude"),
                    open_time=p.get("open_time"),
                    close_time=p.get("close_time"),
                    avg_duration_mins=p.get("avg_duration_mins"),
                    ticket_price=p.get("ticket_price"),
                    is_indoor=p.get("is_indoor"),
                    cultural_note=p.get("cultural_note"),
                    tags=p.get("tags", []),
                    rating_score=p.get("rating_score"),
                    verification_status=p.get("verification_status", "verified"),
                    updated_at=now_utc,
                )
            )
            stats["extra_places"] += 1
    db.flush()

    demo_pw_hash = _hash_demo_password(demo.get("demo_password_plain", "TripWise@2026"))
    for u in demo.get("users", []):
        if not db.query(User).filter(User.id == u["id"]).first():
            db.add(
                User(
                    id=u["id"],
                    email=u["email"].strip().lower(),
                    hashed_password=demo_pw_hash,
                    full_name=u.get("full_name"),
                    avatar_url=u.get("avatar_url"),
                    created_at=now_utc,
                )
            )
            db.flush()
            stats["users"] += 1

        prof_data = u.get("profile", {})
        if not db.query(UserProfile).filter(UserProfile.user_id == u["id"]).first():
            db.add(
                UserProfile(
                    user_id=u["id"],
                    travel_styles=prof_data.get("travel_styles", []),
                    food_preferences=prof_data.get("food_preferences", []),
                    budget_level=prof_data.get("budget_level", "Trung bình"),
                    disliked_tags=prof_data.get("disliked_tags", []),
                )
            )
    db.flush()

    for t in demo.get("trips", []):
        if not db.query(Trip).filter(Trip.id == t["id"]).first():
            db.add(
                Trip(
                    id=t["id"],
                    owner_id=t["owner_id"],
                    title=t["title"],
                    destination_city=t["destination_city"],
                    start_date=_parse_iso_datetime(t.get("start_date")),
                    end_date=_parse_iso_datetime(t.get("end_date")),
                    total_budget=t.get("total_budget", 0.0),
                    status=t.get("status", "DRAFT"),
                    invite_code=t["invite_code"],
                    budget_breakdown=t.get("budget_breakdown", {}),
                    checklist_items=t.get("checklist_items", []),
                    created_at=now_utc,
                )
            )
            db.flush()
            stats["trips"] += 1

        for m in t.get("members", []):
            if not db.query(TripMember).filter(TripMember.trip_id == t["id"], TripMember.user_id == m["user_id"]).first():
                db.add(
                    TripMember(
                        trip_id=t["id"],
                        user_id=m["user_id"],
                        role=m.get("role", "MEMBER"),
                        invite_code=m["invite_code"],
                        joined_at=now_utc,
                    )
                )
                stats["members"] += 1

        for it in t.get("itineraries", []):
            if not db.query(Itinerary).filter(Itinerary.id == it["id"]).first():
                db.add(
                    Itinerary(
                        id=it["id"],
                        trip_id=t["id"],
                        place_id=it.get("place_id"),
                        day_number=it.get("day_number", 1),
                        order_index=it.get("order_index", 0),
                        start_time=it.get("start_time"),
                        end_time=it.get("end_time"),
                        travel_time_mins=it.get("travel_time_mins", 0),
                        distance_km=it.get("distance_km", 0.0),
                        estimated_cost=it.get("estimated_cost", 0.0),
                        match_score=it.get("match_score", 0),
                        ai_reason=it.get("ai_reason"),
                        status=it.get("status", "PENDING"),
                    )
                )
                stats["itineraries"] += 1
    db.flush()

    for c in demo.get("checkins", []):
        if not db.query(ActivityCheckin).filter(
            ActivityCheckin.itinerary_id == c["itinerary_id"],
            ActivityCheckin.user_id == c["user_id"],
        ).first():
            db.add(
                ActivityCheckin(
                    itinerary_id=c["itinerary_id"],
                    user_id=c["user_id"],
                    checkin_lat=c.get("checkin_lat"),
                    checkin_lng=c.get("checkin_lng"),
                    checked_in_at=now_utc,
                )
            )
            stats["checkins"] += 1

    for n in demo.get("notifications", []):
        if not db.query(Notification).filter(
            Notification.trip_id == n["trip_id"],
            Notification.user_id == n["user_id"],
            Notification.type == n["type"],
            Notification.title == n["title"],
        ).first():
            db.add(
                Notification(
                    trip_id=n["trip_id"],
                    user_id=n["user_id"],
                    type=n["type"],
                    title=n["title"],
                    message=n["message"],
                    action_payload=n.get("action_payload", {}),
                    is_read=n.get("is_read", False),
                    created_at=now_utc,
                )
            )
            stats["notifications"] += 1

    for e in demo.get("expenses", []):
        if not db.query(Expense).filter(
            Expense.trip_id == e["trip_id"],
            Expense.payer_id == e["payer_id"],
            Expense.title == e["title"],
        ).first():
            exp = Expense(
                trip_id=e["trip_id"],
                payer_id=e["payer_id"],
                itinerary_id=e.get("itinerary_id"),
                title=e["title"],
                amount=e["amount"],
                category=e.get("category"),
                split_type=e.get("split_type", "EQUAL"),
                created_at=now_utc,
            )
            db.add(exp)
            db.flush()
            for sp in e.get("splits", []):
                db.add(
                    ExpenseSplit(
                        expense_id=exp.id,
                        user_id=sp["user_id"],
                        owed_amount=sp["owed_amount"],
                        is_settled=sp.get("is_settled", False),
                    )
                )
            stats["expenses"] += 1

    db.commit()
    return stats


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _apply_place_update(existing: Place, p: Dict[str, Any], mapped: Dict[str, Any], run_time: datetime) -> None:
    """
    Cập nhật bản ghi Place hiện có theo chính sách BE05.1 (DB-F01 / DB-F02 / DB-F03):
    1. Chống ghi đè bởi dữ liệu xác minh cũ hơn (`incoming.verified_at < existing.verified_at`).
    2. Bảo toàn dữ liệu đã xác minh khi nguồn mới thiếu/null/rỗng, cập nhật GPS theo cặp,
       hỗ trợ xóa chủ động qua `clear_fields`/`revoked_fields`, và chuẩn hóa lại `ticket_price`
       nếu nguồn mới xác định rõ là giá phòng/nguyên căn/cận dưới.
    3. Phân biệt bổ sung metadata lần đầu sau migration legacy với thay đổi nội dung thực sự.
    4. Đồng bộ vòng đời `verification_status` và `verified_at` theo thứ tự ưu tiên an toàn:
       exclusion > explicit non-verified > valid newer re-verification > invalid verified_at > change detection.
    """
    existing_status = (existing.verification_status or "unverified").strip()
    raw_status_in = p.get("verification_status")
    incoming_status = raw_status_in.strip() if _is_non_empty_str(raw_status_in) else None

    existing_verified_at = _normalize_utc(existing.verified_at)
    incoming_verified_at, _, verified_at_invalid = _parse_verified_at(p.get("verified_at"), run_time)

    is_stale_verification = (
        incoming_verified_at is not None
        and existing_verified_at is not None
        and incoming_verified_at < existing_verified_at
    )
    is_newer_verification = (
        incoming_verified_at is not None
        and (existing_verified_at is None or incoming_verified_at > existing_verified_at)
    )

    # Không cho phép snapshot xác minh cũ hơn ghi đè dữ liệu hoặc quyết định xác minh mới hơn
    # (trừ trường hợp nguồn gửi trạng thái loại trừ tường minh).
    if is_stale_verification and not _is_excluded_status(incoming_status):
        return

    is_legacy = _is_legacy_place_row(existing)
    old_core = {f: getattr(existing, f) for f in CORE_VERIFICATION_FIELDS}

    raw_clear = p.get("clear_fields") or p.get("revoked_fields") or []
    clear_fields = {str(x).strip().lower() for x in raw_clear if isinstance(x, str) and x.strip()} if isinstance(raw_clear, (list, tuple, set)) else set()

    # 1. GPS: cập nhật nguyên tử theo cặp (lat, lng), không trộn mới/cũ, không xóa GPS hợp lệ khi nguồn thiếu/lỗi
    if clear_fields & {"gps", "coordinates", "latitude", "longitude", "lat", "lng"}:
        existing.latitude = None
        existing.longitude = None
    else:
        lat_val, lng_val, gps_valid = _parse_gps_pair(p)
        if gps_valid:
            existing.latitude = lat_val
            existing.longitude = lng_val

    # 2. Giá: bảo toàn 0.0 (miễn phí) vs None (chưa rõ); sửa ticket_price sai từ schema cũ cho giá phòng/nguyên căn/cận dưới
    if clear_fields & {"price", "ticket_price", "price_metadata"}:
        existing.ticket_price = None
        existing.price_metadata = {
            "currency": "VND",
            "price_min": None,
            "price_max": None,
            "unit": "unknown",
            "price_type": "unknown",
            "operator": None,
            "raw_text": None,
            "source": mapped.get("source_type") or existing.source_type or "raw_data",
            "checked_at": None,
        }
    elif mapped["ticket_price"] is not None:
        existing.ticket_price = mapped["ticket_price"]
        existing.price_metadata = mapped["price_metadata"]
    elif _is_semantic_non_ticket_price(mapped["price_metadata"]):
        existing.ticket_price = None
        existing.price_metadata = mapped["price_metadata"]
    elif _has_meaningful_price(None, mapped["price_metadata"]):
        if existing.ticket_price is None:
            existing.price_metadata = mapped["price_metadata"]
    else:
        if existing.ticket_price is None and not _has_meaningful_price(existing.ticket_price, existing.price_metadata):
            existing.price_metadata = mapped["price_metadata"]

    # 3. Giờ mở cửa: cập nhật đồng bộ bộ 4 trường, không xóa lịch đã có nếu nguồn thiếu
    if clear_fields & {"opening_hours", "opening_hours_raw", "opening_schedule", "open_time", "close_time"}:
        existing.opening_hours_raw = None
        existing.open_time = None
        existing.close_time = None
        existing.opening_schedule = {"status": "unknown", "raw": None, "days": {}}
    elif _is_non_empty_str(p.get("opening_hours")):
        existing.opening_hours_raw = mapped["opening_hours_raw"]
        existing.open_time = mapped["open_time"]
        existing.close_time = mapped["close_time"]
        existing.opening_schedule = mapped["opening_schedule"]
    else:
        if not existing.opening_hours_raw and not existing.open_time and not existing.close_time and not existing.opening_schedule:
            existing.opening_schedule = mapped["opening_schedule"]

    # 4. Thời tiết & is_indoor: phân biệt False vs None; chuẩn hóa legacy default=False khi migration lần đầu
    if clear_fields & {"weather_suitability", "is_indoor"}:
        existing.weather_suitability = None
        existing.is_indoor = None
    elif _is_non_empty_str(mapped["weather_suitability"]) or isinstance(p.get("is_indoor"), bool):
        existing.weather_suitability = mapped["weather_suitability"]
        existing.is_indoor = mapped["is_indoor"]
    elif is_legacy:
        existing.weather_suitability = None
        existing.is_indoor = None

    # 5. Các trường chuỗi vô hướng
    if _is_non_empty_str(p.get("name")):
        existing.name = mapped["name"]
    if _is_non_empty_str(p.get("city")):
        existing.city = mapped["city"]
    elif not _is_non_empty_str(existing.city):
        existing.city = "Đà Lạt"

    for field in ("category", "address", "cultural_note", "google_maps_url", "source_type", "image_url", "cover_image_url"):
        if field in clear_fields:
            setattr(existing, field, None)
        elif _is_non_empty_str(mapped[field]):
            setattr(existing, field, mapped[field])
        elif isinstance(getattr(existing, field), str) and not getattr(existing, field).strip():
            setattr(existing, field, None)

    # 6. Danh sách (tags, images)
    for list_field in ("tags", "images"):
        if list_field in clear_fields:
            setattr(existing, list_field, [])
        elif isinstance(mapped[list_field], list) and len(mapped[list_field]) > 0:
            setattr(existing, list_field, mapped[list_field])
        elif getattr(existing, list_field) is None:
            setattr(existing, list_field, [])

    # 7. Trường số tùy chọn (avg_duration_mins, rating_score)
    for num_field in ("avg_duration_mins", "rating_score"):
        if num_field in clear_fields:
            setattr(existing, num_field, None)
        elif mapped[num_field] is not None:
            setattr(existing, num_field, mapped[num_field])

    # 8. Đánh giá thay đổi nội dung thực sự (loại trừ bổ sung metadata lần đầu của bản ghi legacy)
    substantive_changed = False
    for f in CORE_VERIFICATION_FIELDS:
        old_v = old_core[f]
        new_v = getattr(existing, f)
        if isinstance(old_v, str) and not old_v.strip() and new_v is None:
            continue
        if not _values_differ(old_v, new_v):
            continue
        if is_legacy:
            if f in ("opening_hours_raw", "weather_suitability") and old_v is None:
                continue
            if f == "ticket_price" and (
                old_v is None
                or (new_v is None and _is_semantic_non_ticket_price(mapped["price_metadata"]))
            ):
                continue
        substantive_changed = True
        break

    # 9. Đồng bộ vòng đời verification_status và verified_at theo thứ tự ưu tiên rõ ràng
    if _is_excluded_status(incoming_status):
        existing.verification_status = incoming_status
    elif _is_excluded_status(existing_status):
        # Không tự phục hồi bản ghi đã bị loại trừ chỉ vì lần seed thông thường
        if (
            p.get("restore_excluded") is True
            and incoming_status == "verified"
            and is_newer_verification
            and not verified_at_invalid
        ):
            existing.verification_status = "verified"
            existing.verified_at = incoming_verified_at
    elif incoming_status in EXPLICIT_NON_VERIFIED_STATUSES:
        existing.verification_status = incoming_status
    elif incoming_status == "verified" and is_newer_verification and not verified_at_invalid:
        existing.verified_at = incoming_verified_at
        existing.verification_status = "verified"
    elif verified_at_invalid:
        if substantive_changed and existing_status == "verified":
            existing.verification_status = "needs_review"
    else:
        if substantive_changed and existing_status == "verified":
            existing.verification_status = "needs_review"

    existing.updated_at = run_time


def seed_places_from_file(db, raw_path: Path = RAW_DATA_PATH, now_utc: Optional[datetime] = None) -> Tuple[int, int]:
    """
    Đọc file places JSON và nạp/cập nhật vào DB dùng chung hàm `map_place_record()`.
    Đảm bảo:
    - Kiểm tra trùng lặp `place_id` trước khi ghi và rollback toàn bộ transaction nếu phát sinh lỗi.
    - Bảo toàn dữ liệu đã xác minh (DB-F03), phân biệt bổ sung metadata lần đầu với thay đổi thực sự (DB-F01),
      và đồng bộ `verification_status`/`verified_at` (DB-F02).
    """
    if not raw_path.exists():
        raise FileNotFoundError(f"Không tìm thấy file dữ liệu tại {raw_path}")

    with open(raw_path, "r", encoding="utf-8") as f:
        places_data = json.load(f)

    if not isinstance(places_data, list):
        raise ValueError("Dữ liệu nguồn places phải là danh sách JSON.")

    run_time = _normalize_utc(now_utc) or datetime.now(timezone.utc)

    # Kiểm tra trùng place_id trước khi sửa đổi DB để tránh cập nhật dở dang
    seen_ids: set[str] = set()
    valid_records: List[Dict[str, Any]] = []
    for p in places_data:
        if not isinstance(p, dict):
            raise ValueError("Mỗi bản ghi địa điểm phải là JSON object.")
        pid = p.get("place_id")
        if not pid:
            continue
        if pid in seen_ids:
            raise ValueError(f"Phát hiện place_id trùng lặp trong dữ liệu nguồn: {pid}")
        seen_ids.add(pid)
        valid_records.append(p)

    count_inserted = 0
    count_updated = 0
    try:
        for p in valid_records:
            pid = p["place_id"]
            mapped = map_place_record(p, run_time)
            existing = db.query(Place).filter(Place.id == pid).first()
            if existing:
                _apply_place_update(existing, p, mapped, run_time)
                count_updated += 1
            else:
                db.add(Place(**mapped))
                count_inserted += 1

        db.commit()
    except Exception:
        db.rollback()
        raise
    return count_inserted, count_updated


def seed_database(include_demo: bool = True):
    print("=============================================================")
    print("🚀 BẮT ĐẦU SEED DỮ LIỆU ĐỊA ĐIỂM & DEMO VÀO DATABASE (TRIPWISE)")
    print("=============================================================")

    Base.metadata.create_all(bind=engine)
    ensure_places_schema_columns(engine)
    db = SessionLocal()
    try:
        count_inserted, count_updated = seed_places_from_file(db, RAW_DATA_PATH)
        print(f"Nạp Place hoàn tất: Thêm mới {count_inserted}, cập nhật {count_updated}.")

        if include_demo:
            demo_stats = seed_demo_data(db)
            if demo_stats:
                print(f"Nạp dữ liệu Demo hoàn tất: {demo_stats}")
    except Exception as e:
        db.rollback()
        print(f"❌ Lỗi trong quá trình Seed data: {e}", file=sys.stderr)
        raise
    finally:
        db.close()


if __name__ == "__main__":
    seed_database(include_demo="--no-demo" not in sys.argv)
