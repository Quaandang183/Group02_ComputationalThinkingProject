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
from typing import Any, Dict, Optional, Tuple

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


def parse_opening_hours(opening_hours: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """
    Trích (open_time, close_time) có căn cứ từ chuỗi `opening_hours`:
    - Hỗ trợ lịch theo ngày trong tuần (`Thứ Hai08:00–22:00 | ...`), giờ qua đêm (`18:00–02:00`),
      và mở cửa 24/24 (`Mở cửa cả ngày`, `24 giờ`, `24/24`).
    - Không tự suy diễn giờ tham quan từ trạng thái tạm (`Đang mở cửa`) hoặc giờ `Nhận phòng`/`Trả phòng`.
    """
    if not opening_hours or not isinstance(opening_hours, str):
        return None, None
    text = opening_hours.strip()
    if not text:
        return None, None
    lower = text.lower()

    # Giờ nhận/trả phòng lưu trú không phải giờ tham quan
    if "nhận phòng" in lower or "trả phòng" in lower:
        return None, None

    if "cả ngày" in lower or "24 giờ" in lower or "24/24" in lower:
        return "00:00", "23:59"

    m = TIME_RANGE_RE.search(text)
    if m:
        open_t = _pad_hhmm(m.group(1))
        close_t = _pad_hhmm(m.group(2))
        if open_t and close_t:
            return open_t, close_t

    return None, None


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
    Chuẩn hóa thông tin giá từ `budget_tier` và `extra_data.price_range_vnd`.
    Phân biệt rõ: 0đ (miễn phí), giá ước tính theo đơn vị (người / phòng / nguyên căn), và None (chưa rõ).
    """
    extra = place_dict.get("extra_data") if isinstance(place_dict.get("extra_data"), dict) else {}
    budget_tier = place_dict.get("budget_tier")
    source = place_dict.get("source_type") or "raw_data"
    checked_at = place_dict.get("verified_at") or place_dict.get("updated_at")

    # 1. Object budget_tier có estimated_cost_per_person_vnd (kể cả 0đ)
    if isinstance(budget_tier, dict):
        cost = budget_tier.get("estimated_cost_per_person_vnd")
        if isinstance(cost, (int, float)):
            val = float(cost)
            return val, {
                "currency": "VND",
                "price_min": val,
                "price_max": val,
                "unit": "per_person",
                "tier": budget_tier.get("tier"),
                "source": source,
                "checked_at": checked_at,
            }

    # 2. Chuỗi extra_data.price_range_vnd (hoặc budget_tier dạng chuỗi)
    raw_text = extra.get("price_range_vnd")
    if not raw_text and isinstance(budget_tier, str):
        raw_text = budget_tier
    if isinstance(raw_text, str) and raw_text.strip():
        lower = raw_text.strip().lower()
        if "miễn phí" in lower or "free" in lower or lower in ("0", "0đ", "0 đ", "0 vnd"):
            return 0.0, {
                "currency": "VND",
                "price_min": 0.0,
                "price_max": 0.0,
                "unit": "ticket",
                "raw_text": raw_text.strip(),
                "source": source,
                "checked_at": checked_at,
            }

        unit = "per_person"
        if "nguyên căn" in lower:
            unit = "per_whole_unit_per_night"
        elif "đêm" in lower or "phòng" in lower:
            unit = "per_room_per_night"
        elif "vé" in lower:
            unit = "ticket"

        matches = PRICE_NUM_RE.findall(raw_text)
        nums = [_parse_vnd_amount(n, u) for n, u in matches if n]
        # Loại bỏ các số quá nhỏ vô lý do dính chữ (trừ 0)
        nums = [x for x in nums if x == 0 or x >= 1000]
        if nums:
            p_min, p_max = min(nums), max(nums)
            return float(p_min), {
                "currency": "VND",
                "price_min": p_min,
                "price_max": p_max,
                "unit": unit,
                "raw_text": raw_text.strip(),
                "source": source,
                "checked_at": checked_at,
            }

    return None, {
        "currency": "VND",
        "price_min": None,
        "price_max": None,
        "unit": "unknown",
        "source": source,
        "checked_at": checked_at,
    }


def _extract_ticket_price(place_dict: Dict[str, Any]) -> Optional[float]:
    """Giữ tương thích ngược cho các caller cũ chỉ lấy số ticket_price."""
    price, _ = extract_price_info(place_dict)
    return price


def map_place_record(p: Dict[str, Any], now_utc: datetime) -> Dict[str, Any]:
    """Hàm ánh xạ dùng chung cho cả thêm mới và cập nhật Place từ raw_data JSON."""
    extra = p.get("extra_data") if isinstance(p.get("extra_data"), dict) else {}
    open_t, close_t = parse_opening_hours(p.get("opening_hours"))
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
        "verification_status": p.get("verification_status", "verified"),
        "verified_at": now_utc if p.get("verification_status", "verified") == "verified" else None,
        "updated_at": now_utc,
    }


def _hash_demo_password(plain_password: str) -> str:
    """Băm mật khẩu demo bằng Bcrypt (cảnh báo rõ nếu môi trường chưa cài passlib/bcrypt)."""
    try:
        from app.core.security import get_password_hash
        return get_password_hash(plain_password)
    except Exception:
        import hashlib
        print(
            "⚠️ [WARN] Chưa cài passlib/bcrypt — dùng SHA-256 tạm (cần cài requirements.txt để đăng nhập /api/auth/login)."
        )
        return "sha256$" + hashlib.sha256(plain_password.encode("utf-8")).hexdigest()


def _parse_iso_datetime(value: Optional[str]) -> Optional[datetime]:
    """Chuyển chuỗi ISO-8601 thành đối tượng datetime."""
    if not value:
        return None
    return datetime.fromisoformat(value)


def seed_demo_data(db) -> dict:
    """
    Nạp bộ dữ liệu mẫu Demo hoàn chỉnh từ raw_data/demo_seed_data.json theo cơ chế idempotent.
    """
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
        existing = db.query(Place).filter(Place.id == p["id"]).first()
        if not existing:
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
        user = db.query(User).filter(User.id == u["id"]).first()
        if not user:
            user = User(
                id=u["id"],
                email=u["email"].strip().lower(),
                hashed_password=demo_pw_hash,
                full_name=u.get("full_name"),
                avatar_url=u.get("avatar_url"),
                created_at=now_utc,
            )
            db.add(user)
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
        trip = db.query(Trip).filter(Trip.id == t["id"]).first()
        if not trip:
            trip = Trip(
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
            db.add(trip)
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


def seed_places_from_file(db, raw_path: Path = RAW_DATA_PATH) -> Tuple[int, int]:
    """Đọc file places JSON và nạp/cập nhật vào DB dùng chung hàm map_place_record."""
    if not raw_path.exists():
        raise FileNotFoundError(f"Không tìm thấy file dữ liệu tại {raw_path}")

    with open(raw_path, "r", encoding="utf-8") as f:
        places_data = json.load(f)

    now_utc = datetime.now(timezone.utc)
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

        mapped = map_place_record(p, now_utc)
        existing = db.query(Place).filter(Place.id == pid).first()
        if existing:
            for field, value in mapped.items():
                if field != "id":
                    setattr(existing, field, value)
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
