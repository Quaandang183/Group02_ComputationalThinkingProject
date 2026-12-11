"""TripWise query repository. Sections 1/2 retain public Security & DB interfaces."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.exc import IntegrityError

from app.database.models import (ActivityCheckin, BenchmarkItinerary, Expense, ExpenseSplit,
    Itinerary, Notification, Place, RouteCluster, Trip, TripMember, User, UserFavorite, UserProfile)
from app.modules.tool_usage.maps_service import haversine_km
from app.utils.exporter import generate_invite_code

# 1. AUTH & SECURITY QUERIES (Security & DB)
def get_user_by_email(db: Session, email: str) -> Optional[User]:
    return db.query(User).filter(func.lower(User.email) == func.lower(email.strip())).first()


def get_user_by_id(db: Session, user_id: str) -> Optional[User]:
    return db.query(User).filter(User.id == user_id).first()


def create_user(db: Session, email: str, hashed_password: str, full_name: Optional[str] = None) -> User:
    """Retain main's IntegrityError behavior for auth_routes.py."""
    user = User(email=email.strip().lower(), hashed_password=hashed_password, full_name=full_name)
    db.add(user)
    db.flush()
    db.add(UserProfile(user_id=user.id, travel_styles=[], budget_level="Trung bình"))
    db.commit()
    db.refresh(user)
    return user


def trip_exists(db: Session, trip_id: str) -> bool:
    return db.query(Trip.id).filter(Trip.id == trip_id).first() is not None


def is_user_trip_owner(db: Session, user_id: str, trip_id: str) -> bool:
    return db.query(Trip.id).filter(Trip.id == trip_id, Trip.owner_id == user_id).first() is not None


def is_user_in_trip(db: Session, user_id: str, trip_id: str) -> bool:
    if is_user_trip_owner(db, user_id, trip_id):
        return True
    return db.query(TripMember.id).filter(TripMember.trip_id == trip_id, TripMember.user_id == user_id).first() is not None


def get_trip_member_by_invite_code(db: Session, invite_code: str) -> Optional[TripMember]:
    return db.query(TripMember).filter(TripMember.invite_code == invite_code.strip().upper()).first()


def get_trip_by_invite_code(db: Session, invite_code: str) -> Optional[Trip]:
    # Use the canonical Trip code only; individual member defaults are not shared invite tokens.
    return db.query(Trip).filter(Trip.invite_code == invite_code.strip().upper()).first()

# 2. PLACES & SEED QUERIES (Security & DB)
def get_place_by_id(db: Session, place_id: str) -> Optional[Place]:
    return db.query(Place).filter(Place.id == place_id).first()


def _normalize_tags(tags: Optional[List[str]]) -> set[str]:
    return {str(tag).strip().casefold() for tag in (tags or []) if tag and str(tag).strip()}


def _place_matches_tags(place_tags: Any, required_tags: set[str], excluded_tags: Optional[set[str]] = None) -> bool:
    values = _normalize_tags(place_tags if isinstance(place_tags, list) else [])
    return not bool(values & (excluded_tags or set())) and (not required_tags or bool(values & required_tags))


def get_verified_places(db: Session, category: Optional[str] = None, cluster_id: Optional[str] = None,
                        limit: int = 20, offset: int = 0, *, city: Optional[str] = None,
                        tags: Optional[List[str]] = None, is_indoor: Optional[bool] = None,
                        max_price: Optional[float] = None) -> List[Place]:
    """Support main's parameters and the Security & DB PR's keyword filters."""
    q = db.query(Place).filter(Place.verification_status == "verified")
    if city:
        q = q.filter(Place.city.ilike(f"%{city.strip()}%"))
    if category:
        q = q.filter(Place.category.ilike(f"%{category.strip()}%"))
    if cluster_id:
        if hasattr(Place, "cluster_id"):
            q = q.filter(Place.cluster_id == cluster_id)
        else:
            # No cluster_id column on main: resolve through RouteCluster.raw_json key_places.
            cluster = db.query(RouteCluster).filter(RouteCluster.cluster_id == cluster_id).first()
            ids = [p.get("place_id") for p in (cluster.raw_json or {}).get("key_places", []) if isinstance(p, dict)] if cluster else []
            q = q.filter(Place.id.in_(ids))
    if is_indoor is not None:
        q = q.filter(Place.is_indoor == is_indoor)
    if max_price is not None:
        q = q.filter(Place.ticket_price.isnot(None), Place.ticket_price <= max_price)
    q = q.order_by(Place.rating_score.desc().nullslast(), Place.id)
    required = _normalize_tags(tags)
    if required:
        return [p for p in q.all() if _place_matches_tags(p.tags, required)][offset:offset+limit]
    return q.offset(offset).limit(limit).all()


def filter_places_by_tags(db: Session, tags: List[str], city: Optional[str] = None,
                          category: Optional[str] = None, exclude_tags: Optional[List[str]] = None,
                          is_indoor: Optional[bool] = None, max_price: Optional[float] = None, limit: int = 20) -> List[Place]:
    rows = get_verified_places(db, category=category, city=city, is_indoor=is_indoor, max_price=max_price, limit=10000)
    return [p for p in rows if _place_matches_tags(p.tags, _normalize_tags(tags), _normalize_tags(exclude_tags))][:limit]


def get_nearby_places_haversine(db: Session, user_lat: float, user_lng: float, radius_km: float = 5.0,
                                max_results: int = 20, *, category: Optional[str] = None,
                                tags: Optional[List[str]] = None, is_indoor: Optional[bool] = None) -> List[Dict[str, Any]]:
    """Filter verified catalog places using exact Haversine distance."""
    import math
    haversine_km((user_lat, user_lng), (user_lat, user_lng))
    if not math.isfinite(radius_km) or radius_km <= 0:
        raise ValueError("radius must be positive")
    q = db.query(Place).filter(Place.latitude.isnot(None), Place.longitude.isnot(None), Place.verification_status == "verified")
    if category: q = q.filter(Place.category.ilike(f"%{category.strip()}%"))
    if is_indoor is not None: q = q.filter(Place.is_indoor == is_indoor)
    results = []
    for p in q.all():
        if not _place_matches_tags(p.tags, _normalize_tags(tags)): continue
        try: distance = haversine_km((user_lat,user_lng),(float(p.latitude),float(p.longitude)))
        except (TypeError, ValueError): continue
        if distance <= radius_km:
            results.append({"place_id":p.id,"name":p.name,"category":p.category,"address":p.address,
                "rating_score":float(p.rating_score) if p.rating_score is not None else None,
                "cover_image_url":p.cover_image_url,"lat":p.latitude,"lng":p.longitude,
                "is_indoor":p.is_indoor,"tags":p.tags or [],"distance_km":round(distance,2)})
    return sorted(results,key=lambda x:(x["distance_km"],x["place_id"]))[:max_results]


def search_places_text(db: Session, keyword: str, limit: int = 20) -> List[Place]:
    clean_kw = f"%{keyword.strip()}%"
    return db.query(Place).filter(Place.verification_status == "verified", or_(Place.name.ilike(clean_kw), Place.address.ilike(clean_kw), Place.category.ilike(clean_kw))).order_by(Place.rating_score.desc().nullslast(),Place.id).limit(limit).all()

# 3. TRIP, GROUP & CHECK-IN QUERIES (Backend)
def lock_trip(db: Session, trip_id: str) -> Trip | None:
    """Serialize trip mutations on PostgreSQL; SQLite relies on its write lock."""
    if db.get_bind().dialect.name == "sqlite":
        db.query(Trip).filter(Trip.id == trip_id).update({Trip.id: Trip.id}, synchronize_session=False)
    return db.query(Trip).filter(Trip.id == trip_id).with_for_update().populate_existing().first()


def create_trip(db: Session, *, owner_id: str, title: str, destination_city: str,
                start_date: datetime, end_date: datetime, total_budget: Decimal) -> Trip:
    """Create trip and owner membership atomically; caller commits."""
    for _ in range(5):
        code = generate_invite_code()
        if not db.query(Trip.id).filter(Trip.invite_code == code).first():
            break
    else:
        raise RuntimeError("Unable to generate a unique invite code")
    trip = Trip(owner_id=owner_id,title=title,destination_city=destination_city,start_date=start_date,end_date=end_date,total_budget=total_budget,invite_code=code,status="DRAFT")
    db.add(trip); db.flush()
    db.add(TripMember(trip_id=trip.id,user_id=owner_id,role="OWNER"))
    db.flush()
    return trip


def list_trip_members(db: Session, trip: Trip) -> list[dict[str, Any]]:
    """Include owners of older trips even when no owner membership row exists."""
    rows = db.query(TripMember,User).join(User,User.id==TripMember.user_id).filter(TripMember.trip_id==trip.id).order_by(TripMember.joined_at,TripMember.id).all()
    members = {u.id:{"user_id":u.id,"full_name":u.full_name,"avatar_url":u.avatar_url,"role":"OWNER" if u.id==trip.owner_id else "MEMBER","joined_at":m.joined_at} for m,u in rows}
    if trip.owner_id not in members:
        owner=db.get(User,trip.owner_id)
        if owner:
            members[owner.id]={"user_id":owner.id,"full_name":owner.full_name,"avatar_url":owner.avatar_url,"role":"OWNER","joined_at":trip.created_at}
    return sorted(members.values(),key=lambda m:(m["role"]!="OWNER",m["user_id"]))


def add_trip_member_by_invite_code(db: Session, invite_code: str, user_id: str) -> Trip:
    """Join a trip by its canonical code; duplicate memberships are rejected."""
    trip = get_trip_by_invite_code(db,invite_code)
    if not trip: raise LookupError("Mã mời không tồn tại")
    trip=lock_trip(db,trip.id)
    if trip is None or trip.invite_code != invite_code.strip().upper(): raise LookupError("Mã mời không tồn tại")
    if trip.status == "COMPLETED": raise ValueError("Chuyến đi đã kết thúc")
    if is_user_in_trip(db,user_id,trip.id): raise ValueError("Bạn đã là thành viên chuyến đi")
    if len(list_trip_members(db,trip)) >= 30: raise ValueError("Nhóm đã đủ 30 thành viên")
    db.add(TripMember(trip_id=trip.id,user_id=user_id,role="MEMBER")); db.flush()
    return trip


def record_activity_checkin(db: Session, itinerary_id: str, user_id: str, latitude: float, longitude: float, checked_in_at: datetime) -> ActivityCheckin:
    """Insert once; the ORM unique constraint protects concurrent duplicates."""
    row=ActivityCheckin(itinerary_id=itinerary_id,user_id=user_id,checkin_lat=latitude,checkin_lng=longitude,checked_in_at=checked_in_at)
    db.add(row); db.flush(); return row


def list_itinerary_rows(db: Session, trip_id: str) -> list[Itinerary]:
    return db.query(Itinerary).filter(Itinerary.trip_id==trip_id).order_by(Itinerary.day_number,Itinerary.order_index,Itinerary.id).all()


def count_item_checkins(db: Session, item_id: str, member_ids: list[str]) -> int:
    return int(db.query(func.count(ActivityCheckin.id)).filter(ActivityCheckin.itinerary_id==item_id,ActivityCheckin.user_id.in_(member_ids)).scalar() or 0)

# 4. NOTICE & EXPENSE QUERIES (Backend)
def get_user_notifications(db: Session, user_id: str, trip_id: str | None = None, unread_only: bool = False, limit: int = 100) -> list[Notification]:
    q=db.query(Notification).filter(Notification.user_id==user_id)
    if trip_id is not None: q=q.filter(Notification.trip_id==trip_id)
    if unread_only: q=q.filter(Notification.is_read.is_(False))
    return q.order_by(Notification.created_at.desc(),Notification.id.desc()).limit(limit).all()


def count_unread_notifications(db: Session, user_id: str, trip_id: str | None = None) -> int:
    q=db.query(func.count(Notification.id)).filter(Notification.user_id==user_id,Notification.is_read.is_(False))
    if trip_id is not None: q=q.filter(Notification.trip_id==trip_id)
    return int(q.scalar() or 0)


def mark_notification_as_read(db: Session, notification_id: int, user_id: str) -> Notification | None:
    row=db.query(Notification).filter(Notification.id==notification_id,Notification.user_id==user_id).first()
    if row: row.is_read=True; db.flush()
    return row


def create_expense_and_splits(db: Session, *, trip_id: str, payer_id: str, title: str, amount: Decimal,
                              category: str | None, split_type: str, shares: dict[str, Decimal], itinerary_id: str | None = None) -> Expense:
    """Persist an expense and all shares in one caller-managed transaction."""
    from app.modules.planning.budget_planner import split_custom
    shares=split_custom(amount,shares)
    expense=Expense(trip_id=trip_id,payer_id=payer_id,title=title,amount=amount,category=category,split_type=split_type,itinerary_id=itinerary_id)
    db.add(expense); db.flush()
    for uid,value in shares.items():
        db.add(ExpenseSplit(expense_id=expense.id,user_id=uid,owed_amount=value,is_settled=(uid==payer_id or value==0)))
    db.flush(); return expense


def list_expenses(db: Session, trip_id: str) -> list[Expense]:
    return db.query(Expense).options(selectinload(Expense.splits)).filter(Expense.trip_id==trip_id).order_by(Expense.created_at.desc(),Expense.id.desc()).all()
