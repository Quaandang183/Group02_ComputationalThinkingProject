"""Acceptance tests D01-D10 + R01-R07 for TripWise Database & Security."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import auth_routes, culture_routes, trip_routes
from app.core.security import create_access_token, get_password_hash
from app.database.connection import Base, get_db
from app.database.models import ActivityCheckin, Itinerary, Place, Trip, User
from app.database import queries, seed
from app.modules.planning.budget_planner import split_equal


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    @event.listens_for(engine, "connect")
    def _fk(conn, _):
        conn.execute("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def test_r01_upgrade_legacy_db_preserves_existing_data(tmp_path):
    """R01: Tạo DB schema cũ có sẵn place + itinerary + bản ghi ngoài catalog, nâng cấp và seed lại."""
    db_path = tmp_path / "legacy.db"
    eng = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    with eng.begin() as conn:
        conn.execute(text("""
            CREATE TABLE places (
                id VARCHAR(64) PRIMARY KEY,
                name VARCHAR(255) NOT NULL,
                city VARCHAR(100),
                category VARCHAR(100),
                address TEXT,
                latitude FLOAT,
                longitude FLOAT,
                open_time VARCHAR(50),
                close_time VARCHAR(50),
                avg_duration_mins INTEGER,
                ticket_price FLOAT,
                is_indoor BOOLEAN DEFAULT 0,
                cultural_note TEXT,
                tags TEXT,
                image_url TEXT,
                cover_image_url TEXT,
                images TEXT,
                rating_score NUMERIC(3, 2),
                google_maps_url TEXT,
                verification_status VARCHAR(50) DEFAULT 'verified',
                updated_at DATETIME
            )
        """))
        conn.execute(text("""
            CREATE TABLE itineraries (
                id VARCHAR(36) PRIMARY KEY,
                place_id VARCHAR(64),
                day_number INTEGER NOT NULL DEFAULT 1
            )
        """))
        conn.execute(text("""
            INSERT INTO places (id, name, city, category, is_indoor, verification_status)
            VALUES ('custom_ext_01', 'Custom Place Outside Catalog', 'Đà Lạt', 'Café', 0, 'verified')
        """))
        conn.execute(text("INSERT INTO itineraries (id, place_id, day_number) VALUES ('it_1', 'custom_ext_01', 1)"))

    added = seed.ensure_places_schema_columns(eng)
    assert set(added) == {"opening_hours_raw", "opening_schedule", "price_metadata", "weather_suitability", "source_type", "verified_at"}
    # Run migration a second time -> idempotent, 0 errors
    assert seed.ensure_places_schema_columns(eng) == []

    Session = sessionmaker(bind=eng, autocommit=False, autoflush=False)
    s = Session()
    ins1, upd1 = seed.seed_places_from_file(s, seed.RAW_DATA_PATH)
    assert ins1 == 266 and upd1 == 0
    ins2, upd2 = seed.seed_places_from_file(s, seed.RAW_DATA_PATH)
    assert ins2 == 0 and upd2 == 266

    # Custom record & itinerary preserved
    ext = s.get(Place, "custom_ext_01")
    assert ext is not None and ext.name == "Custom Place Outside Catalog" and ext.is_indoor is False
    it_row = s.execute(text("SELECT place_id FROM itineraries WHERE id = 'it_1'")).scalar()
    assert it_row == "custom_ext_01"
    s.close()
    eng.dispose()


def test_d01_duplicate_place_id_rejected(db, tmp_path):
    bad_file = tmp_path / "dup.json"
    bad_file.write_text(
        json.dumps([
            {"place_id": "dup_01", "name": "A", "category": "Café"},
            {"place_id": "dup_01", "name": "B", "category": "Café"},
        ]),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="dup_01"):
        seed.seed_places_from_file(db, bad_file)


def test_d02_gps_missing_out_of_bounds_and_shared_pins(db, tmp_path):
    sample = tmp_path / "gps.json"
    sample.write_text(
        json.dumps([
            {"place_id": "gps_missing", "name": "No GPS", "lat": None, "lng": None},
            {"place_id": "gps_oob", "name": "Out of VN", "lat": 48.85, "lng": 2.35},
            {"place_id": "pin_shared_1", "name": "Shop 1", "lat": 11.944284, "lng": 108.356446},
            {"place_id": "pin_shared_2", "name": "Shop 2", "lat": 11.944284, "lng": 108.356446},
        ]),
        encoding="utf-8",
    )
    inserted, _ = seed.seed_places_from_file(db, sample)
    assert inserted == 4
    assert db.get(Place, "gps_missing").latitude is None
    assert db.get(Place, "gps_oob").latitude is None
    assert db.get(Place, "pin_shared_1").latitude == 11.944284
    assert db.get(Place, "pin_shared_2").latitude == 11.944284


def test_d03_r04_opening_hours_and_weekly_schedule(db):
    seed.seed_places_from_file(db, seed.RAW_DATA_PATH)
    # R04: Anna's Coffee House (dalat_ffb6d08e1b) closed Tuesday, Monday 07:30-17:00
    anna = db.get(Place, "dalat_ffb6d08e1b")
    assert anna is not None
    assert anna.open_time is None and anna.close_time is None
    assert anna.opening_schedule["days"]["tue"]["closed"] is True
    assert anna.opening_schedule["days"]["mon"]["shifts"] == [{"open": "07:30", "close": "17:00", "overnight": False}]

    # Multi-shift, overnight, 24h, temporary status, checkin/out
    o1, c1, s1 = seed.parse_opening_schedule("08:00–12:00, 14:00–21:00")
    assert (o1, c1) == (None, None) and len(s1["shifts"]) == 2
    o2, c2, s2 = seed.parse_opening_schedule("18:00–02:00")
    assert (o2, c2) == ("18:00", "02:00") and s2["shifts"][0]["overnight"] is True
    assert seed.parse_opening_hours("Mở cửa cả ngày") == ("00:00", "23:59")
    assert seed.parse_opening_hours("Đang mở cửa · Đóng cửa vào 20:45") == (None, None)
    assert seed.parse_opening_hours("Check-in 14:00 / Check-out 12:00") == (None, None)


def test_d04_four_weather_suitability_states(db):
    seed.seed_places_from_file(db, seed.RAW_DATA_PATH)
    states = {r[0] for r in db.query(Place.weather_suitability).distinct().all()}
    assert {"Trong nhà", "Ngoài trời", "Cả hai", None}.issubset(states)
    unknown = db.query(Place).filter(Place.weather_suitability.is_(None)).first()
    assert unknown is not None and unknown.is_indoor is None


def test_d05_r02_price_semantics_stored_in_db(db):
    seed.seed_places_from_file(db, seed.RAW_DATA_PATH)

    # 1. Free ticket -> 0.0
    p_free, m_free = seed.extract_price_info({"extra_data": {"price_range_vnd": "Miễn phí"}})
    assert p_free == 0.0 and m_free["price_type"] == "ticket"

    # 2. Unknown price -> None
    p_null, m_null = seed.extract_price_info({"budget_tier": None, "extra_data": {}})
    assert p_null is None and m_null["unit"] == "unknown"

    # 3. Food 160,000/person -> estimated_per_person (not ticket)
    food = db.get(Place, "dalat_1d3d9a49f5")
    assert food.ticket_price == 160000.0 and food.price_metadata["price_type"] == "estimated_per_person"

    # 4. 500,000-800,000/room/night -> both bounds kept, ticket_price=None
    p_room, m_room = seed.extract_price_info({"extra_data": {"price_range_vnd": "500.000 - 800.000đ/đêm"}})
    assert p_room is None and m_room["price_min"] == 500000.0 and m_room["price_max"] == 800000.0
    assert m_room["unit"] == "per_room_per_night"

    # 5. homestay_dalat_006 read back from DB: 700k-1600k whole unit, ticket_price=None
    h6 = db.get(Place, "homestay_dalat_006")
    assert h6.ticket_price is None
    assert h6.price_metadata["unit"] == "per_whole_unit_per_night"
    assert h6.price_metadata["price_min"] == 700000.0 and h6.price_metadata["price_max"] == 1600000.0

    # 6. > 1,000,000 VND read back from DB: lower_bound, price_max=None, ticket_price=None
    for pid in ("fc_dl_2c0d6f8090", "fc_dl_a5e917ce34", "fc_dl_2b50311176"):
        row = db.get(Place, pid)
        assert row.ticket_price is None
        assert row.price_metadata["operator"] == ">"
        assert row.price_metadata["price_min"] == 1000000.0 and row.price_metadata["price_max"] is None


def test_r03_verified_at_and_reseed_behavior(db, tmp_path):
    """R03: Không dùng thời điểm chạy seed làm verified_at; giữ verified_at cũ khi dữ liệu không đổi."""
    src = tmp_path / "r03.json"
    t1 = datetime(2026, 12, 17, 1, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 18, 1, 0, tzinfo=timezone.utc)

    src.write_text(json.dumps([
        {"place_id": "p_nodate", "name": "No Date", "category": "Café", "verification_status": "verified"},
        {"place_id": "p_valid", "name": "Valid Date", "category": "Café", "verification_status": "verified", "verified_at": "2026-12-10T08:00:00Z"},
        {"place_id": "p_baddate", "name": "Bad Date", "category": "Café", "verification_status": "verified", "verified_at": "not-a-date"},
    ]), encoding="utf-8")

    seed.seed_places_from_file(db, src, now_utc=t1)
    assert db.get(Place, "p_nodate").verified_at is None
    assert db.get(Place, "p_baddate").verified_at is None
    assert db.get(Place, "p_valid").verified_at.replace(tzinfo=timezone.utc) == datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)

    # Re-seed at t2 with unchanged data -> preserve p_valid verified_at, p_nodate stays None
    seed.seed_places_from_file(db, src, now_utc=t2)
    assert db.get(Place, "p_nodate").verified_at is None
    assert db.get(Place, "p_valid").verified_at.replace(tzinfo=timezone.utc) == datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)

    # Change core field without new verified_at -> flagged needs_review
    src.write_text(json.dumps([
        {"place_id": "p_valid", "name": "Valid Date Renamed", "category": "Café", "verification_status": "verified"}
    ]), encoding="utf-8")
    seed.seed_places_from_file(db, src, now_utc=t2 + timedelta(hours=1))
    assert db.get(Place, "p_valid").verification_status == "needs_review"


def test_d06_seed_insert_reseed_and_update(db, tmp_path):
    src = tmp_path / "places.json"
    src.write_text(json.dumps([{"place_id": "p_upd_1", "name": "Old Name", "category": "Café"}]), encoding="utf-8")
    assert seed.seed_places_from_file(db, src) == (1, 0)
    assert seed.seed_places_from_file(db, src) == (0, 1)
    assert db.query(Place).count() == 1

    src.write_text(json.dumps([{"place_id": "p_upd_1", "name": "New Name", "category": "Café"}]), encoding="utf-8")
    seed.seed_places_from_file(db, src)
    assert db.get(Place, "p_upd_1").name == "New Name"


def test_d07_d08_d09_d10_and_db03_db04_e2e(db):
    seed.seed_places_from_file(db, seed.RAW_DATA_PATH)
    seed.seed_demo_data(db)

    cabin = db.query(Place).filter(Place.category == "Stay / Lakeside Valley Cabin").first()
    cafe = db.query(Place).filter(Place.category == "Café").first()
    grill = db.query(Place).filter(Place.category == "Quán nướng").first()
    assert cabin is not None and trip_routes._place_category(cabin) == "accommodation"
    assert cafe is not None and trip_routes._place_category(cafe) == "shopping_cafe"
    assert grill is not None and trip_routes._place_category(grill) == "food"

    owner = db.get(User, "demo-user-01")
    outsider = queries.create_user(db, "outsider_acc@tripwise.vn", get_password_hash("Outside@123"), "Outsider")
    db.commit()

    trip_nb = queries.create_trip(
        db,
        owner_id=owner.id,
        title="Đà Lạt 3N2Đ Xe Đêm",
        destination_city="Đà Lạt",
        start_date=datetime(2026, 12, 18, 0, 0),
        end_date=datetime(2026, 12, 20, 23, 59),
        total_budget=Decimal("6000000"),
    )
    trip_nb.budget_breakdown = {
        "origin_city": "TP.HCM",
        "outbound_overnight": {"departure": "2026-12-17 23:00", "arrival": "2026-12-18 06:00"},
        "return_trip": {"departure": "2026-12-20 14:00", "arrival": "2026-12-20 21:00"},
        "lodging_place_id": "homestay_dalat_003",
    }
    db.commit()
    reopened = db.get(Trip, trip_nb.id)
    assert reopened is not None and reopened.budget_breakdown["outbound_overnight"]["arrival"] == "2026-12-18 06:00"

    app = FastAPI()
    app.include_router(auth_routes.router, prefix="/api/auth")
    app.include_router(trip_routes.router, prefix="/api/trips")
    app.include_router(culture_routes.router, prefix="/api")
    app.dependency_overrides[get_db] = lambda: (yield db)

    client = TestClient(app)
    outsider_tok = create_access_token({"sub": outsider.id})
    owner_tok = create_access_token({"sub": owner.id})
    assert client.get("/api/trips/demo-trip-dalat-01", headers={"Authorization": f"Bearer {outsider_tok}"}).status_code in (403, 404)
    assert client.get("/api/trips/demo-trip-dalat-01", headers={"Authorization": f"Bearer {owner_tok}"}).status_code == 200

    notices = client.get("/api/notifications?trip_id=demo-trip-dalat-01", headers={"Authorization": f"Bearer {owner_tok}"}).json()["notifications"]
    assert any(n["type"] == "WEATHER_ALERT" for n in notices)

    with pytest.raises(IntegrityError):
        db.add(ActivityCheckin(itinerary_id="demo-itin-dl-01", user_id="demo-user-01", checkin_lat=11.93, checkin_lng=108.44))
        db.commit()
    db.rollback()
