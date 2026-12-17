#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TRIPWISE - Automatic Database Seed Script (seed.py)
Đọc dữ liệu địa điểm sạch từ raw_data/dalat_places_cleaned.json và nạp tự động
vào Database (hỗ trợ cả PostgreSQL / Supabase lẫn SQLite) theo cơ chế idempotent.
"""

import json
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


def _parse_iso_datetime(value: Optional[str]) -> Optional[datetime]:
    """Chuyển chuỗi ISO-8601 thành đối tượng datetime (trả None nếu lỗi định dạng)."""
    if not value or not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    try:
        dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def parse_opening_schedule(opening_hours: Optional[str]) -> Tuple[Optional[str], Optional[str], Dict[str, Any]]:
    """
    R04: Phân tích `opening_hours` thành `(open_time, close_time, opening_schedule)`:
    - Lưu nguyên lịch theo thứ (`mon..sun`), phân biệt ngày `closed` vs `unknown`, hỗ trợ nhiều ca & giờ qua đêm.
    - Chỉ điền `(open_time, close_time)` chung khi lịch đồng nhất cho cả 7 ngày (hoặc giờ đơn áp dụng chung).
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

    if "cả ngày" in lower or "24 giờ" in lower or "24/24" in lower:
        days = {d: {"closed": False, "shifts": [{"open": "00:00", "close": "23:59", "overnight": False}]} for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}
        return "00:00", "23:59", {"status": "open_24h", "raw": raw, "days": days}

    # Trạng thái tạm không đủ căn cứ cả tuần
    if "đang mở cửa" in lower or "đóng cửa vào" in lower:
        return None, None, {"status": "temporary_status_only", "raw": raw, "days": {}}

    # Tách theo từng ngày nếu chuỗi có tên thứ trong tuần
    segments = [seg.strip() for seg in raw.split("|") if seg.strip()]
    days_schedule: Dict[str, Any] = {}
    for seg in segments:
        seg_l = seg.lower()
        matched_day = None
        for vn_day, code in DAY_MAP.items():
            if vn_day in seg_l:
                matched_day = code
                break
        if matched_day is None:
            continue

        if "đóng cửa" in seg_l or "nghỉ" in seg_l:
            days_schedule[matched_day] = {"closed": True, "shifts": []}
            continue

        shifts = []
        for o_raw, c_raw in TIME_RANGE_RE.findall(seg):
            o_pad, c_pad = _pad_hhmm(o_raw), _pad_hhmm(c_raw)
            if o_pad and c_pad:
                shifts.append({"open": o_pad, "close": c_pad, "overnight": c_pad <= o_pad})
        if shifts:
            days_schedule[matched_day] = {"closed": False, "shifts": shifts}
        else:
            days_schedule[matched_day] = {"closed": None, "shifts": []}

    if days_schedule:
        # Chỉ gán open_time/close_time chung nếu đủ 7 ngày, không có ngày đóng, và mỗi ngày đều có đúng 1 ca giống nhau
        if len(days_schedule) == 7 and all(not info.get("closed") and len(info.get("shifts", [])) == 1 for info in days_schedule.values()):
            unique_pairs = {(info["shifts"][0]["open"], info["shifts"][0]["close"]) for info in days_schedule.values()}
            if len(unique_pairs) == 1:
                o_t, c_t = next(iter(unique_pairs))
                return o_t, c_t, {"status": "weekly_uniform", "raw": raw, "days": days_schedule}
        return None, None, {"status": "weekly_variable", "raw": raw, "days": days_schedule}

    # Chuỗi đơn không có thứ (VD: "18:00–02:00" hoặc "08:00–12:00, 14:00–21:00")
    shifts = []
    for o_raw, c_raw in TIME_RANGE_RE.findall(raw):
        o_pad, c_pad = _pad_hhmm(o_raw), _pad_hhmm(c_raw)
        if o_pad and c_pad:
            shifts.append({"open": o_pad, "close": c_pad, "overnight": c_pad <= o_pad})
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
    Đọc `extra_data.weather_suitability` giữ nguyên 4 trạng thái:
    - 'Trong nhà' -> is_indoor = True
    - 'Ngoài trời' -> is_indoor = False
    - 'Cả hai' -> is_indoor = True (dùng được khi trời mưa)
    - None / chưa rõ -> is_indoor = None (không tự gán thành ngoài trời)
    """
    extra = place_dict.get("extra_data") if isinstance(place_dict.get("extra_data"), dict) else {}
    ws = extra.get("weather_suitability")
    if not ws or not isinstance(ws, str):
        return None, None
    ws_clean = ws.strip()
    lower = ws_clean.lower()
    if "trong nhà" in lower:
        return "Trong nhà", True
    if "ngoài trời" in lower:
        return "Ngoài trời", False
    if "cả hai" in lower:
        return "Cả hai", True
    return ws_clean, None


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
        if isinstance(cost, (int, float)):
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
    R03: `verified_at` chỉ lấy từ nguồn hợp lệ (không tự gán `now_utc`).
    """
    extra = p.get("extra_data") if isinstance(p.get("extra_data"), dict) else {}
    open_t, close_t, schedule = parse_opening_schedule(p.get("opening_hours"))
    weather_suit, is_indoor = parse_weather_suitability(p)
    ticket_price, price_meta = extract_price_info(p)

    duration = extra.get("estimated_duration_mins")
    avg_duration = int(duration) if isinstance(duration, (int, float)) and duration > 0 else None

    lat = p.get("lat")
    lng = p.get("lng")
    if isinstance(lat, (int, float)) and isinstance(lng, (int, float)):
        lat_val, lng_val = float(lat), float(lng)
        if not (8.0 <= lat_val <= 24.0 and 102.0 <= lng_val <= 110.0):
            lat_val, lng_val = None, None
    else:
        lat_val, lng_val = None, None

    tags = p.get("travel_style_json") or p.get("travel_style") or []
    if not isinstance(tags, list):
        tags = []

    raw_verified_at = _parse_iso_datetime(p.get("verified_at"))
    raw_status = p.get("verification_status") or "unverified"

    return {
        "id": p["place_id"],
        "name": p.get("name", "Chưa đặt tên"),
        "city": p.get("city") or "Đà Lạt",
        "category": p.get("category"),
        "address": p.get("address"),
        "latitude": lat_val,
        "longitude": lng_val,
        "open_time": open_t,
        "close_time": close_t,
        "opening_hours_raw": p.get("opening_hours"),
        "opening_schedule": schedule,
        "avg_duration_mins": avg_duration,
        "ticket_price": ticket_price,
        "price_metadata": price_meta,
        "is_indoor": is_indoor,
        "weather_suitability": weather_suit,
        "cultural_note": p.get("must_try_signature"),
        "tags": tags,
        "rating_score": p.get("rating_score"),
        "image_url": p.get("cover_image_url"),
        "cover_image_url": p.get("cover_image_url"),
        "images": p.get("images") or [],
        "google_maps_url": p.get("google_maps_url"),
        "source_type": p.get("source_type"),
        "verification_status": raw_status,
        "verified_at": raw_verified_at,
        "updated_at": now_utc,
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


def seed_places_from_file(db, raw_path: Path = RAW_DATA_PATH, now_utc: Optional[datetime] = None) -> Tuple[int, int]:
    """
    Đọc file places JSON và nạp/cập nhật vào DB dùng chung hàm `map_place_record()`.
    R03: Giữ `verified_at` cũ hợp lệ nếu nội dung không đổi; nếu thay đổi mà thiếu `verified_at` mới -> `needs_review`.
    """
    if not raw_path.exists():
        raise FileNotFoundError(f"Không tìm thấy file dữ liệu tại {raw_path}")

    with open(raw_path, "r", encoding="utf-8") as f:
        places_data = json.load(f)

    run_time = now_utc or datetime.now(timezone.utc)
    seen_ids: set[str] = set()
    count_inserted = 0
    count_updated = 0

    for p in places_data:
        pid = p.get("place_id")
        if not pid:
            continue
        if pid in seen_ids:
            raise ValueError(f"Phát hiện place_id trùng lặp trong dữ liệu nguồn: {pid}")
        seen_ids.add(pid)

        mapped = map_place_record(p, run_time)
        existing = db.query(Place).filter(Place.id == pid).first()
        if existing:
            core_fields = (
                "name", "address", "latitude", "longitude",
                "opening_hours_raw", "ticket_price", "weather_suitability",
            )
            changed = any(getattr(existing, f) != mapped[f] for f in core_fields)

            for field, value in mapped.items():
                if field in ("id", "verified_at", "verification_status"):
                    continue
                setattr(existing, field, value)

            # Bảo toàn verified_at hợp lệ khi chạy lại cùng dữ liệu
            if mapped["verified_at"] is not None:
                existing.verified_at = mapped["verified_at"]
            elif changed and existing.verification_status == "verified":
                existing.verification_status = "needs_review"
            elif mapped["verification_status"] == "excluded_non_dalat":
                existing.verification_status = "excluded_non_dalat"

            count_updated += 1
        else:
            db.add(Place(**mapped))
            count_inserted += 1

    db.commit()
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
