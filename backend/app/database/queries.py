"""
TRIPWISE - Optimized Database Queries & CRUD Repository (queries.py)
Phân chia nghiêm ngặt thành 4 khu vực theo quy tắc làm việc nhóm:
1. AUTH & SECURITY QUERIES (Phụ trách: Security & DB)
2. PLACES & SEED QUERIES (Phụ trách: Security & DB)
3. TRIP, GROUP & CHECK-IN QUERIES (Phụ trách: Backend)
4. NOTICE & EXPENSE QUERIES (Phụ trách: Backend)
"""

import math
from typing import Any, Dict, List, Optional
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database.models import (
    ActivityCheckin,
    BenchmarkItinerary,
    Expense,
    ExpenseSplit,
    Itinerary,
    Notification,
    Place,
    RouteCluster,
    Trip,
    TripMember,
    User,
    UserFavorite,
    UserProfile,
)


def _normalize_tags(tags: Optional[List[str]]) -> set[str]:
    """Chuẩn hóa danh sách tags về chữ thường, loại bỏ khoảng trắng thừa."""
    if not tags:
        return set()
    return {str(tag).strip().lower() for tag in tags if tag and str(tag).strip()}


def _place_matches_tags(
    place_tags: Any,
    required_tags: set[str],
    excluded_tags: Optional[set[str]] = None,
) -> bool:
    """Kiểm tra tags của địa điểm có khớp ít nhất 1 tag yêu cầu và không vi phạm tag loại trừ."""
    normalized_place_tags = _normalize_tags(place_tags if isinstance(place_tags, list) else [])
    if excluded_tags and (normalized_place_tags & excluded_tags):
        return False
    if not required_tags:
        return True
    return bool(normalized_place_tags & required_tags)


# ==============================================================================
# 1. AUTH & SECURITY QUERIES (Security & DB)
# ==============================================================================
def get_user_by_email(db: Session, email: str) -> Optional[User]:
    """Tìm kiếm người dùng theo email duy nhất."""
    return db.query(User).filter(func.lower(User.email) == func.lower(email.strip())).first()


def get_user_by_id(db: Session, user_id: str) -> Optional[User]:
    """Tìm kiếm người dùng theo ID định danh."""
    return db.query(User).filter(User.id == user_id).first()


def create_user(db: Session, email: str, hashed_password: str, full_name: Optional[str] = None) -> User:
    """Tạo mới tài khoản người dùng và hồ sơ du lịch mặc định (UserProfile) an toàn đồng thời."""
    clean_email = email.strip().lower()
    user = User(email=clean_email, hashed_password=hashed_password, full_name=full_name)
    try:
        db.add(user)
        db.flush()

        profile = UserProfile(user_id=user.id, travel_styles=[], budget_level="Trung bình")
        db.add(profile)
        db.commit()
        db.refresh(user)
        return user
    except IntegrityError as exc:
        db.rollback()
        raise ValueError("Email đã tồn tại trong hệ thống.") from exc


def trip_exists(db: Session, trip_id: str) -> bool:
    """Kiểm tra nhanh chuyến đi có tồn tại trong Database không (chỉ truy vấn khóa chính)."""
    return db.query(Trip.id).filter(Trip.id == trip_id).first() is not None


def is_user_trip_owner(db: Session, user_id: str, trip_id: str) -> bool:
    """Kiểm tra người dùng có phải là Trưởng nhóm (Owner) của chuyến đi không."""
    is_owner = db.query(Trip.id).filter(Trip.id == trip_id, Trip.owner_id == user_id).first()
    if is_owner:
        return True
    owner_member = (
        db.query(TripMember.id)
        .filter(
            TripMember.trip_id == trip_id,
            TripMember.user_id == user_id,
            TripMember.role == "OWNER",
        )
        .first()
    )
    return owner_member is not None


def is_user_in_trip(db: Session, user_id: str, trip_id: str) -> bool:
    """Kiểm tra quyền bảo mật: User có thuộc nhóm chuyến đi này không (Owner hoặc Member)."""
    is_owner = db.query(Trip.id).filter(Trip.id == trip_id, Trip.owner_id == user_id).first()
    if is_owner:
        return True
    is_member = (
        db.query(TripMember.id)
        .filter(TripMember.trip_id == trip_id, TripMember.user_id == user_id)
        .first()
    )
    return is_member is not None


def get_trip_member_by_invite_code(db: Session, invite_code: str) -> Optional[TripMember]:
    """Tra cứu nhanh bản ghi thành viên theo mã mời nhóm (tận dụng unique index invite_code)."""
    clean_code = invite_code.strip().upper()
    return db.query(TripMember).filter(TripMember.invite_code == clean_code).first()


def get_trip_by_invite_code(db: Session, invite_code: str) -> Optional[Trip]:
    """Tra cứu nhanh chuyến đi theo mã mời nhóm trên bảng trips hoặc trip_members."""
    clean_code = invite_code.strip().upper()
    trip = db.query(Trip).filter(Trip.invite_code == clean_code).first()
    if trip:
        return trip
    member = db.query(TripMember).filter(TripMember.invite_code == clean_code).first()
    if member:
        return db.query(Trip).filter(Trip.id == member.trip_id).first()
    return None


# ==============================================================================
# 2. PLACES & SEED QUERIES (Security & DB)
# ==============================================================================
def get_place_by_id(db: Session, place_id: str) -> Optional[Place]:
    """Lấy chi tiết địa điểm du lịch kèm ảnh và thông tin đặc trưng."""
    return db.query(Place).filter(Place.id == place_id).first()


def get_verified_places(
    db: Session,
    category: Optional[str] = None,
    city: Optional[str] = None,
    tags: Optional[List[str]] = None,
    is_indoor: Optional[bool] = None,
    max_price: Optional[float] = None,
    limit: int = 20,
    offset: int = 0,
) -> List[Place]:
    """
    Lấy danh sách các địa điểm đã kiểm duyệt, hỗ trợ lọc theo thành phố, danh mục,
    tags, trong nhà/ngoài trời và giá vé tối đa. Tối ưu 1 truy vấn (tránh N+1 query).
    """
    q = db.query(Place).filter(Place.verification_status == "verified")
    if city:
        q = q.filter(Place.city.ilike(f"%{city.strip()}%"))
    if category:
        q = q.filter(Place.category.ilike(f"%{category.strip()}%"))
    if is_indoor is not None:
        q = q.filter(Place.is_indoor == is_indoor)
    if max_price is not None:
        q = q.filter(or_(Place.ticket_price.is_(None), Place.ticket_price <= max_price))

    q = q.order_by(Place.rating_score.desc().nullslast())

    required_tags = _normalize_tags(tags)
    if not required_tags:
        return q.offset(offset).limit(limit).all()

    candidates = q.all()
    filtered = [p for p in candidates if _place_matches_tags(p.tags, required_tags)]
    return filtered[offset : offset + limit]


def filter_places_by_tags(
    db: Session,
    tags: List[str],
    city: Optional[str] = None,
    category: Optional[str] = None,
    exclude_tags: Optional[List[str]] = None,
    is_indoor: Optional[bool] = None,
    max_price: Optional[float] = None,
    limit: int = 20,
) -> List[Place]:
    """
    Lọc địa điểm đã kiểm duyệt theo danh sách tags mong muốn và loại trừ các disliked_tags.
    Tương thích đồng thời SQLite JSON và PostgreSQL JSONB, tránh N+1 query.
    """
    q = db.query(Place).filter(Place.verification_status == "verified")
    if city:
        q = q.filter(Place.city.ilike(f"%{city.strip()}%"))
    if category:
        q = q.filter(Place.category.ilike(f"%{category.strip()}%"))
    if is_indoor is not None:
        q = q.filter(Place.is_indoor == is_indoor)
    if max_price is not None:
        q = q.filter(or_(Place.ticket_price.is_(None), Place.ticket_price <= max_price))

    candidates = q.order_by(Place.rating_score.desc().nullslast()).all()
    required_tags = _normalize_tags(tags)
    excluded_set = _normalize_tags(exclude_tags)

    results = [
        p for p in candidates if _place_matches_tags(p.tags, required_tags, excluded_set)
    ]
    return results[:limit]


def get_nearby_places_haversine(
    db: Session,
    user_lat: float,
    user_lng: float,
    radius_km: float = 5.0,
    category: Optional[str] = None,
    tags: Optional[List[str]] = None,
    is_indoor: Optional[bool] = None,
    max_results: int = 20,
) -> List[Dict[str, Any]]:
    """
    Tìm kiếm các địa điểm trong bán kính GPS bằng Bounding-Box SQL (ăn index tọa độ)
    kết hợp tính khoảng cách chính xác bằng công thức Haversine.
    """
    lat_delta = radius_km / 111.0
    cos_lat = max(math.cos(math.radians(user_lat)), 1e-6)
    lng_delta = radius_km / (111.320 * cos_lat)

    q = db.query(Place).filter(
        Place.verification_status == "verified",
        Place.latitude.isnot(None),
        Place.longitude.isnot(None),
        Place.latitude.between(user_lat - lat_delta, user_lat + lat_delta),
        Place.longitude.between(user_lng - lng_delta, user_lng + lng_delta),
    )
    if category:
        q = q.filter(Place.category.ilike(f"%{category.strip()}%"))
    if is_indoor is not None:
        q = q.filter(Place.is_indoor == is_indoor)

    places = q.all()
    required_tags = _normalize_tags(tags)

    results = []
    r = 6371.0  # Bán kính Trái Đất (km)
    lat1 = math.radians(user_lat)
    lng1 = math.radians(user_lng)

    for p in places:
        if required_tags and not _place_matches_tags(p.tags, required_tags):
            continue

        lat2 = math.radians(p.latitude)
        lng2 = math.radians(p.longitude)
        dlat = lat2 - lat1
        dlng = lng2 - lng1

        a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
        c = 2 * math.asin(math.sqrt(min(1.0, a)))
        distance = r * c

        if distance <= radius_km:
            results.append({
                "place_id": p.id,
                "name": p.name,
                "category": p.category,
                "address": p.address,
                "rating_score": float(p.rating_score) if p.rating_score else None,
                "cover_image_url": p.cover_image_url,
                "lat": p.latitude,
                "lng": p.longitude,
                "is_indoor": p.is_indoor,
                "tags": p.tags or [],
                "distance_km": round(distance, 2),
            })

    results.sort(key=lambda x: x["distance_km"])
    return results[:max_results]


def search_places_text(db: Session, keyword: str, limit: int = 20) -> List[Place]:
    """Tìm kiếm nhanh địa điểm theo từ khóa tên hoặc địa chỉ."""
    clean_kw = f"%{keyword.strip()}%"
    return (
        db.query(Place)
        .filter(
            Place.verification_status == "verified",
            or_(Place.name.ilike(clean_kw), Place.address.ilike(clean_kw), Place.category.ilike(clean_kw)),
        )
        .order_by(Place.rating_score.desc().nullslast())
        .limit(limit)
        .all()
    )


# ==============================================================================
# 3. TRIP, GROUP & CHECK-IN QUERIES (Backend)
# ==============================================================================
# Khu vực dành riêng cho bạn phụ trách Backend chính triển khai:
# - create_trip()
# - add_trip_member_by_invite_code()
# - record_activity_checkin()
# ==============================================================================


# ==============================================================================
# 4. NOTICE & EXPENSE QUERIES (Backend)
# ==============================================================================
# Khu vực dành riêng cho bạn phụ trách Backend chính triển khai:
# - get_user_notifications()
# - mark_notification_as_read()
# - create_expense_and_splits()
# ==============================================================================
