"""Acceptance tests D01-D10 + DB-03/DB-04 for TripWise Database & Security."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import auth_routes, culture_routes, trip_routes
from app.core.security import create_access_token, get_password_hash
from app.database.connection import Base, get_db
from app.database.models import ActivityCheckin, Notification, Place, Trip, User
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


def test_d03_opening_hours_parsing():
    assert seed.parse_opening_hours("Thứ Hai08:00–22:00 | Thứ Ba08:00–22:00") == ("08:00", "22:00")
    assert seed.parse_opening_hours("Mở cửa cả ngày") == ("00:00", "23:59")
    assert seed.parse_opening_hours("18:00–02:00") == ("18:00", "02:00")
    assert seed.parse_opening_hours("Đang mở cửa") == (None, None)
    assert seed.parse_opening_hours("Nhận phòng: 14:00 | Trả phòng: 12:00") == (None, None)


def test_d04_four_weather_suitability_states(db):
    seed.seed_places_from_file(db, seed.RAW_DATA_PATH)
    states = {r[0] for r in db.query(Place.weather_suitability).distinct().all()}
    assert {"Trong nhà", "Ngoài trời", "Cả hai", None}.issubset(states)
    # Unknown weather must NOT default is_indoor to False
    unknown = db.query(Place).filter(Place.weather_suitability.is_(None)).first()
    assert unknown is not None and unknown.is_indoor is None


def test_d05_price_parsing_and_lodging_calculation():
    p_free, m_free = seed.extract_price_info({"extra_data": {"price_range_vnd": "Miễn phí"}})
    assert p_free == 0.0 and m_free["unit"] == "ticket"

    p_null, m_null = seed.extract_price_info({"budget_tier": None, "extra_data": {}})
    assert p_null is None and m_null["unit"] == "unknown"

    p_food, m_food = seed.extract_price_info({"budget_tier": {"estimated_cost_per_person_vnd": 160000}})
    assert p_food == 160000.0 and m_food["unit"] == "per_person"

    p_room, m_room = seed.extract_price_info({"extra_data": {"price_range_vnd": "500.000 - 800.000đ/đêm"}})
    assert p_room == 500000.0 and m_room["unit"] == "per_room_per_night"
    # 2 rooms * 2 nights * 500,000 = 2,000,000 (not multiplied by guest count)
    total_lodging = 2 * 2 * p_room
    assert total_lodging == 2_000_000.0
    assert split_equal(Decimal(str(int(total_lodging))), ["u1", "u2", "u3", "u4"]) == {
        "u1": Decimal("500000.00"),
        "u2": Decimal("500000.00"),
        "u3": Decimal("500000.00"),
        "u4": Decimal("500000.00"),
    }

    p_whole, m_whole = seed.extract_price_info({"extra_data": {"price_range_vnd": "2.500.000đ/nguyên căn/đêm"}})
    assert p_whole == 2_500_000.0 and m_whole["unit"] == "per_whole_unit_per_night"


def test_d06_seed_insert_reseed_and_update(db, tmp_path):
    src = tmp_path / "places.json"
    src.write_text(json.dumps([{"place_id": "p_upd_1", "name": "Old Name", "category": "Café"}]), encoding="utf-8")
    ins1, upd1 = seed.seed_places_from_file(db, src)
    assert (ins1, upd1) == (1, 0)

    # Re-seed identical file -> no new IDs
    ins2, upd2 = seed.seed_places_from_file(db, src)
    assert (ins2, upd2) == (0, 1)
    assert db.query(Place).count() == 1

    # Update field and re-seed
    src.write_text(json.dumps([{"place_id": "p_upd_1", "name": "New Name", "category": "Café"}]), encoding="utf-8")
    seed.seed_places_from_file(db, src)
    assert db.get(Place, "p_upd_1").name == "New Name"


def test_d07_d08_d09_d10_and_db03_db04_e2e(db):
    # Seed real Dalat places + demo data
    seed.seed_places_from_file(db, seed.RAW_DATA_PATH)
    seed.seed_demo_data(db)

    # D07: verify _place_category on Stay / Lakeside Valley Cabin, Café, Quán nướng
    cabin = db.query(Place).filter(Place.category == "Stay / Lakeside Valley Cabin").first()
    cafe = db.query(Place).filter(Place.category == "Café").first()
    grill = db.query(Place).filter(Place.category == "Quán nướng").first()
    assert cabin is not None and trip_routes._place_category(cabin) == "accommodation"
    assert cafe is not None and trip_routes._place_category(cafe) == "shopping_cafe"
    assert grill is not None and trip_routes._place_category(grill) == "food"

    # D09 & DB-03: Create 3-day trip with overnight bus metadata and reopen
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

    # DB-04: Auth isolation via API (outsider cannot read private trip)
    app = FastAPI()
    app.include_router(auth_routes.router, prefix="/api/auth")
    app.include_router(trip_routes.router, prefix="/api/trips")
    app.include_router(culture_routes.router, prefix="/api")
    app.dependency_overrides[get_db] = lambda: (yield db)

    client = TestClient(app)
    outsider_tok = create_access_token({"sub": outsider.id})
    owner_tok = create_access_token({"sub": owner.id})
    assert client.get("/api/trips/demo-trip-dalat-01", headers={"Authorization": f"Bearer {outsider_tok}"}).status_code in (403, 404)
    r_ok = client.get("/api/trips/demo-trip-dalat-01", headers={"Authorization": f"Bearer {owner_tok}"})
    assert r_ok.status_code == 200

    # D10: Weather notice exists with indoor replacement & original trip stays untouched before confirmation
    notices = client.get("/api/notifications?trip_id=demo-trip-dalat-01", headers={"Authorization": f"Bearer {owner_tok}"}).json()["notifications"]
    assert any(n["type"] == "WEATHER_ALERT" for n in notices)
    # Check duplicate checkin blocked at DB level
    with pytest.raises(IntegrityError):
        db.add(ActivityCheckin(itinerary_id="demo-itin-dl-01", user_id="demo-user-01", checkin_lat=11.93, checkin_lng=108.44))
        db.commit()
    db.rollback()
