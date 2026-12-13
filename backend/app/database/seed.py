#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TRIPWISE - Automatic Database Seed Script (seed.py)
Đọc dữ liệu địa điểm sạch từ raw_data/dalat_places_cleaned.json và tự động
nạp vào Database (hỗ trợ cả PostgreSQL / Supabase lẫn SQLite).
"""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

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


def _extract_ticket_price(place_dict: Dict[str, Any]) -> Optional[float]:
    """Trích chi phí ước tính/giá vé từ trường budget_tier của dữ liệu Đà Lạt."""
    budget_tier = place_dict.get("budget_tier")
    if isinstance(budget_tier, dict):
        cost = budget_tier.get("estimated_cost_per_person_vnd")
        if isinstance(cost, (int, float)):
            return float(cost)
    return None


def _parse_iso_datetime(value: Optional[str]) -> Optional[datetime]:
    """Chuyển chuỗi ISO-8601 thành đối tượng datetime."""
    if not value:
        return None
    return datetime.fromisoformat(value)


def seed_demo_data(db) -> dict:
    """
    Nạp bộ dữ liệu mẫu Demo hoàn chỉnh từ raw_data/demo_seed_data.json theo cơ chế idempotent:
    - Địa điểm Hà Nội & TP.HCM
    - Mock Users & UserProfiles
    - 3 chuyến đi mẫu (Đà Lạt, Hà Nội, TP.HCM), thành viên nhóm, lịch trình
    - Check-in GPS mẫu, thông báo mưa/tắc đường/check-in, và khoản chi tiêu nhóm.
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

    # A. Nạp thêm địa điểm mẫu Hà Nội & TP.HCM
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
                    is_indoor=p.get("is_indoor", False),
                    cultural_note=p.get("cultural_note"),
                    tags=p.get("tags", []),
                    rating_score=p.get("rating_score"),
                    verification_status=p.get("verification_status", "verified"),
                    updated_at=now_utc,
                )
            )
            stats["extra_places"] += 1
    db.flush()

    # B. Nạp Mock Users & UserProfiles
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
        existing_profile = db.query(UserProfile).filter(UserProfile.user_id == u["id"]).first()
        if not existing_profile:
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

    # C. Nạp Trips, TripMembers & Itineraries (Đà Lạt, Hà Nội, TP.HCM)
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
            exists_m = (
                db.query(TripMember)
                .filter(TripMember.trip_id == t["id"], TripMember.user_id == m["user_id"])
                .first()
            )
            if not exists_m:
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
            exists_it = db.query(Itinerary).filter(Itinerary.id == it["id"]).first()
            if not exists_it:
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

    # D. Nạp ActivityCheckins mẫu
    for c in demo.get("checkins", []):
        exists_c = (
            db.query(ActivityCheckin)
            .filter(
                ActivityCheckin.itinerary_id == c["itinerary_id"],
                ActivityCheckin.user_id == c["user_id"],
            )
            .first()
        )
        if not exists_c:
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

    # E. Nạp Notifications mẫu (WEATHER / TRAFFIC / CHECKIN)
    for n in demo.get("notifications", []):
        exists_n = (
            db.query(Notification)
            .filter(
                Notification.trip_id == n["trip_id"],
                Notification.user_id == n["user_id"],
                Notification.type == n["type"],
                Notification.title == n["title"],
            )
            .first()
        )
        if not exists_n:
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

    # F. Nạp Expenses & ExpenseSplits mẫu
    for e in demo.get("expenses", []):
        exists_e = (
            db.query(Expense)
            .filter(
                Expense.trip_id == e["trip_id"],
                Expense.payer_id == e["payer_id"],
                Expense.title == e["title"],
            )
            .first()
        )
        if not exists_e:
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


def seed_database():
    print("=============================================================")
    print("🚀 BẮT ĐẦU SEED DỮ LIỆU ĐỊA ĐIỂM & DEMO VÀO DATABASE (TRIPWISE)")
    print("=============================================================")

    # 1. Tự động khởi tạo cấu trúc 13 bảng ORM nếu chưa có
    print("1. Đang kiểm tra và khởi tạo cấu trúc bảng CSDL (SQLAlchemy ORM)...")
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    now_utc = datetime.now(timezone.utc)

    try:
        # 2. Đọc file raw_data Đà Lạt
        if not RAW_DATA_PATH.exists():
            print(f"❌ Lỗi: Không tìm thấy file dữ liệu tại {RAW_DATA_PATH}", file=sys.stderr)
            sys.exit(1)

        with open(RAW_DATA_PATH, "r", encoding="utf-8") as f:
            places_data = json.load(f)

        print(f"2. Đã đọc {len(places_data)} địa điểm sạch từ raw_data/dalat_places_cleaned.json.")

        # 3. Nạp địa điểm vào bảng Place (idempotent)
        count_inserted = 0
        count_updated = 0

        for p in places_data:
            pid = p.get("place_id")
            if not pid:
                continue

            ticket_price = _extract_ticket_price(p)
            existing = db.query(Place).filter(Place.id == pid).first()
            if existing:
                existing.name = p.get("name", existing.name)
                existing.address = p.get("address", existing.address)
                existing.latitude = p.get("lat", existing.latitude)
                existing.longitude = p.get("lng", existing.longitude)
                existing.category = p.get("category", existing.category)
                existing.ticket_price = ticket_price if ticket_price is not None else existing.ticket_price
                existing.tags = p.get("travel_style_json") or p.get("travel_style", [])
                existing.image_url = p.get("cover_image_url", existing.image_url)
                existing.cover_image_url = p.get("cover_image_url", existing.cover_image_url)
                existing.images = p.get("images", existing.images)
                existing.rating_score = p.get("rating_score", existing.rating_score)
                existing.verification_status = p.get("verification_status", "verified")
                existing.updated_at = now_utc
                count_updated += 1
            else:
                db.add(
                    Place(
                        id=pid,
                        name=p.get("name", "Chưa đặt tên"),
                        city="Đà Lạt",
                        address=p.get("address"),
                        latitude=p.get("lat"),
                        longitude=p.get("lng"),
                        category=p.get("category"),
                        ticket_price=ticket_price,
                        tags=p.get("travel_style_json") or p.get("travel_style", []),
                        cultural_note=p.get("must_try_signature"),
                        rating_score=p.get("rating_score"),
                        image_url=p.get("cover_image_url"),
                        cover_image_url=p.get("cover_image_url"),
                        images=p.get("images", []),
                        verification_status=p.get("verification_status", "verified"),
                        updated_at=now_utc,
                    )
                )
                count_inserted += 1
        db.commit()

        print(f"3. Nạp Place hoàn tất: Thêm mới {count_inserted} địa điểm, cập nhật {count_updated} địa điểm.")

        # 4. Nạp bộ dữ liệu Demo (Mock Users, Trips Hà Nội/Đà Lạt/TP.HCM, Check-ins, Notice, Expenses)
        demo_stats = seed_demo_data(db)
        if demo_stats:
            print(
                "4. Nạp dữ liệu Demo hoàn tất: "
                f"+{demo_stats['extra_places']} địa điểm HN/HCM, "
                f"+{demo_stats['users']} users, "
                f"+{demo_stats['trips']} chuyến đi, "
                f"+{demo_stats['members']} thành viên nhóm, "
                f"+{demo_stats['itineraries']} chặng lịch trình, "
                f"+{demo_stats['checkins']} check-in GPS, "
                f"+{demo_stats['notifications']} thông báo, "
                f"+{demo_stats['expenses']} khoản chi tiêu."
            )

        print("=============================================================")
        print("🎉 HOÀN TẤT SEED DỮ LIỆU! DATABASE ĐÃ SẴN SÀNG SỬ DỤNG.")
        print("=============================================================")

    except Exception as e:
        db.rollback()
        print(f"❌ Lỗi trong quá trình Seed data: {e}", file=sys.stderr)
        raise e
    finally:
        db.close()


if __name__ == "__main__":
    seed_database()
