"""BE05.1 — Comprehensive Database Integration & Stabilization Regression Tests (T01 - T38).

Isolated temporary SQLite databases only (zero live Supabase or external API calls).
Covers:
  - A. Migration & Seed (T01 - T10)
  - B. Verification Lifecycle & Synchronization (T11 - T17)
  - C. Verified Data Preservation (T18 - T25)
  - D. Weekly Opening Schedule Parsing (T26 - T34)
  - E. Backend Integration & Migration Safety (T35 - T38)
"""
from __future__ import annotations

import json
import math
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import auth_routes, culture_routes, trip_routes
from app.core.security import create_access_token
from app.database import queries, seed
from app.database.connection import Base, get_db
from app.database.models import (
    ActivityCheckin,
    Itinerary,
    Place,
    Trip,
    TripMember,
    User,
    UserFavorite,
)

RAW_DATA_PATH = seed.RAW_DATA_PATH
MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "app" / "database" / "migrations"

BUSINESS_PLACE_COLUMNS = (
    "name",
    "city",
    "category",
    "address",
    "latitude",
    "longitude",
    "open_time",
    "close_time",
    "opening_hours_raw",
    "opening_schedule",
    "avg_duration_mins",
    "ticket_price",
    "price_metadata",
    "is_indoor",
    "weather_suitability",
    "cultural_note",
    "tags",
    "image_url",
    "cover_image_url",
    "images",
    "rating_score",
    "google_maps_url",
    "source_type",
    "verification_status",
    "verified_at",
)


def _enable_sqlite_fk(engine) -> None:
    @event.listens_for(engine, "connect")
    def _fk(conn, _):
        conn.execute("PRAGMA foreign_keys=ON")


def _make_fresh_engine(db_file: Path):
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    _enable_sqlite_fk(eng)
    Base.metadata.create_all(eng)
    return eng


def _legacy_extract_ticket_price(place_dict: dict[str, Any]) -> float | None:
    """Exact legacy price extractor from commit 2624dcf."""
    budget_tier = place_dict.get("budget_tier")
    if isinstance(budget_tier, dict):
        cost = budget_tier.get("estimated_cost_per_person_vnd")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
            return float(cost)
    return None


def _build_legacy_2624dcf_db(db_file: Path, *, with_relations: bool = False):
    """
    Reproduce an authentic pre-PR#38 legacy database (commit 2624dcf schema + legacy seed):
    - `places` lacks the 6 PR#38 metadata columns (`opening_hours_raw`, `opening_schedule`,
      `price_metadata`, `weather_suitability`, `source_type`, `verified_at`).
    - All 266 catalog places are initially stored with legacy `verification_status='verified'`,
      `is_indoor=0` (old column default=False), legacy `ticket_price` from `budget_tier` only,
      and `open_time`/`close_time`/`avg_duration_mins`/`google_maps_url` all NULL.
    - Optionally populates non-catalog place, User, Trip, TripMember, Itinerary, ActivityCheckin,
      and UserFavorite rows with foreign keys enabled.
    """
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    _enable_sqlite_fk(eng)

    raw_places = json.loads(RAW_DATA_PATH.read_text(encoding="utf-8"))

    with eng.begin() as conn:
        conn.execute(text("""
            CREATE TABLE users (
                id VARCHAR(36) PRIMARY KEY,
                email VARCHAR(255) UNIQUE NOT NULL,
                hashed_password VARCHAR(255) NOT NULL,
                full_name VARCHAR(100),
                avatar_url TEXT,
                created_at DATETIME
            )
        """))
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
            CREATE TABLE trips (
                id VARCHAR(36) PRIMARY KEY,
                owner_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                title VARCHAR(200) NOT NULL,
                destination_city VARCHAR(100) DEFAULT 'Đà Lạt',
                start_date DATETIME,
                end_date DATETIME,
                total_budget NUMERIC(12, 2) DEFAULT 0.0,
                status VARCHAR(20) NOT NULL DEFAULT 'DRAFT',
                budget_breakdown TEXT,
                checklist_items TEXT,
                invite_code VARCHAR(10) UNIQUE NOT NULL,
                created_at DATETIME
            )
        """))
        conn.execute(text("""
            CREATE TABLE itineraries (
                id VARCHAR(36) PRIMARY KEY,
                trip_id VARCHAR(36) NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
                place_id VARCHAR(64) REFERENCES places(id) ON DELETE SET NULL,
                day_number INTEGER NOT NULL DEFAULT 1,
                order_index INTEGER NOT NULL DEFAULT 0,
                start_time VARCHAR(10),
                end_time VARCHAR(10),
                travel_time_mins INTEGER DEFAULT 0,
                distance_km FLOAT DEFAULT 0.0,
                estimated_cost FLOAT,
                match_score INTEGER DEFAULT 0,
                ai_reason TEXT,
                status VARCHAR(20) DEFAULT 'PENDING'
            )
        """))
        conn.execute(text("""
            CREATE TABLE trip_members (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trip_id VARCHAR(36) NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
                user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                role VARCHAR(20) DEFAULT 'MEMBER',
                invite_code VARCHAR(10) UNIQUE NOT NULL,
                joined_at DATETIME,
                UNIQUE(trip_id, user_id)
            )
        """))
        conn.execute(text("""
            CREATE TABLE activity_checkins (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                itinerary_id VARCHAR(36) NOT NULL REFERENCES itineraries(id) ON DELETE CASCADE,
                user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                checkin_lat FLOAT,
                checkin_lng FLOAT,
                checked_in_at DATETIME,
                UNIQUE(itinerary_id, user_id)
            )
        """))
        conn.execute(text("""
            CREATE TABLE user_favorites (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id VARCHAR(36) NOT NULL,
                place_id VARCHAR(64) NOT NULL REFERENCES places(id) ON DELETE CASCADE,
                created_at DATETIME,
                UNIQUE(user_id, place_id)
            )
        """))

        # Insert all 266 catalog places as they existed in legacy 2624dcf (all 'verified')
        for p in raw_places:
            conn.execute(
                text("""
                    INSERT INTO places (
                        id, name, city, address, latitude, longitude, category,
                        ticket_price, is_indoor, tags, cultural_note, rating_score,
                        image_url, cover_image_url, images, verification_status, updated_at
                    ) VALUES (
                        :id, :name, 'Đà Lạt', :address, :lat, :lng, :category,
                        :ticket_price, 0, :tags, :cultural_note, :rating_score,
                        :cover_image_url, :cover_image_url, :images, 'verified', '2026-12-01 00:00:00'
                    )
                """),
                {
                    "id": p["place_id"],
                    "name": p.get("name", "Chưa đặt tên"),
                    "address": p.get("address"),
                    "lat": p.get("lat"),
                    "lng": p.get("lng"),
                    "category": p.get("category"),
                    "ticket_price": _legacy_extract_ticket_price(p),
                    "tags": json.dumps(p.get("travel_style_json") or p.get("travel_style") or [], ensure_ascii=False),
                    "cultural_note": p.get("must_try_signature"),
                    "rating_score": p.get("rating_score"),
                    "cover_image_url": p.get("cover_image_url"),
                    "images": json.dumps(p.get("images") or [], ensure_ascii=False),
                },
            )

        if with_relations:
            conn.execute(text("""
                INSERT INTO places (id, name, city, category, address, latitude, longitude, ticket_price, is_indoor, verification_status)
                VALUES ('custom_outside_catalog_01', 'Quán Cà Phê Ngoài Catalog', 'Đà Lạt', 'Café', '123 Đường Riêng', 11.945, 108.438, 45000.0, 1, 'verified')
            """))
            conn.execute(text("""
                INSERT INTO users (id, email, hashed_password, full_name)
                VALUES ('legacy-user-01', 'legacy@tripwise.vn', 'hashed-pw', 'Legacy Owner')
            """))
            conn.execute(text("""
                INSERT INTO trips (id, owner_id, title, destination_city, total_budget, status, budget_breakdown, checklist_items, invite_code)
                VALUES ('legacy-trip-01', 'legacy-user-01', 'Legacy Đà Lạt Trip', 'Đà Lạt', 5000000.0, 'ACTIVE', '{}', '[]', 'LEG2026A')
            """))
            conn.execute(text("""
                INSERT INTO trip_members (trip_id, user_id, role, invite_code)
                VALUES ('legacy-trip-01', 'legacy-user-01', 'OWNER', 'LEG2026M')
            """))
            conn.execute(text("""
                INSERT INTO itineraries (id, trip_id, place_id, day_number, order_index, start_time, end_time, estimated_cost, status)
                VALUES
                    ('legacy-itin-01', 'legacy-trip-01', 'dalat_1d3d9a49f5', 1, 1, '09:00', '10:30', 160000.0, 'COMPLETED'),
                    ('legacy-itin-02', 'legacy-trip-01', 'custom_outside_catalog_01', 1, 2, '14:00', '15:30', 45000.0, 'PENDING')
            """))
            conn.execute(text("""
                INSERT INTO activity_checkins (itinerary_id, user_id, checkin_lat, checkin_lng)
                VALUES ('legacy-itin-01', 'legacy-user-01', 11.9337, 108.4437)
            """))
            conn.execute(text("""
                INSERT INTO user_favorites (user_id, place_id)
                VALUES
                    ('legacy-user-01', 'dalat_1d3d9a49f5'),
                    ('legacy-user-01', 'custom_outside_catalog_01')
            """))

    return eng


@pytest.fixture
def temp_db(tmp_path):
    """Fresh file-backed SQLite engine + SessionFactory so every test can verify persisted DB state."""
    eng = _make_fresh_engine(tmp_path / "test.db")
    Factory = sessionmaker(bind=eng, autocommit=False, autoflush=False)
    try:
        yield Factory, eng
    finally:
        eng.dispose()


def _write_places(tmp_path: Path, filename: str, items: list[dict[str, Any]]) -> Path:
    path = tmp_path / filename
    path.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
    return path


# ==============================================================================
# A. MIGRATION VÀ SEED (T01 - T10)
# ==============================================================================

def test_t01_fresh_database_seed_266_places(temp_db):
    """T01: Fresh database seed 266 địa điểm và xác nhận dữ liệu đọc lại sau commit."""
    Factory, _ = temp_db
    with Factory() as db:
        inserted, updated = seed.seed_places_from_file(db, RAW_DATA_PATH)
        assert (inserted, updated) == (266, 0)

    with Factory() as verify_db:
        rows = verify_db.query(Place).all()
        assert len(rows) == 266
        counts = Counter(r.verification_status for r in rows)
        assert counts == {"verified": 265, "excluded_non_dalat": 1}


def test_t02_fresh_database_reseed_idempotent_no_duplicate_ids(temp_db):
    """T02: Fresh database seed lần hai không trùng ID và giữ nguyên trạng thái nghiệp vụ."""
    Factory, _ = temp_db
    with Factory() as db:
        assert seed.seed_places_from_file(db, RAW_DATA_PATH) == (266, 0)
        assert seed.seed_places_from_file(db, RAW_DATA_PATH) == (0, 266)

    with Factory() as verify_db:
        rows = verify_db.query(Place).all()
        assert len(rows) == 266
        assert len({r.id for r in rows}) == 266
        assert Counter(r.verification_status for r in rows) == {"verified": 265, "excluded_non_dalat": 1}


def test_t03_legacy_database_fixture_matches_2624dcf_schema(tmp_path):
    """T03: Mô phỏng chính xác legacy DB 2624dcf với 266 địa điểm verified và chưa có 6 cột metadata mới."""
    eng = _build_legacy_2624dcf_db(tmp_path / "legacy_t03.db")
    try:
        with eng.connect() as conn:
            cols = {row[1] for row in conn.execute(text("PRAGMA table_info(places)")).fetchall()}
            for new_col in ("opening_hours_raw", "opening_schedule", "price_metadata", "weather_suitability", "source_type", "verified_at"):
                assert new_col not in cols
            total = conn.execute(text("SELECT COUNT(*) FROM places")).scalar()
            verified = conn.execute(text("SELECT COUNT(*) FROM places WHERE verification_status = 'verified'")).scalar()
            assert total == 266
            assert verified == 266
    finally:
        eng.dispose()


def test_t04_t05_t10_legacy_migration_preserves_verified_and_applies_exclusion_first_run(tmp_path):
    """T04, T05, T10: Migration legacy không làm mất hàng loạt verified, áp dụng excluded_non_dalat ngay lần 1 và ổn định lần 2."""
    eng = _build_legacy_2624dcf_db(tmp_path / "legacy_t04.db")
    Factory = sessionmaker(bind=eng, autocommit=False, autoflush=False)
    try:
        added = seed.ensure_places_schema_columns(eng)
        assert set(added) == {
            "opening_hours_raw",
            "opening_schedule",
            "price_metadata",
            "weather_suitability",
            "source_type",
            "verified_at",
        }
        assert seed.ensure_places_schema_columns(eng) == []

        # Run 1
        with Factory() as db:
            ins1, upd1 = seed.seed_places_from_file(db, RAW_DATA_PATH)
            assert (ins1, upd1) == (0, 266)

        with Factory() as check1:
            rows1 = check1.query(Place).all()
            assert len(rows1) == 266
            counts1 = Counter(r.verification_status for r in rows1)
            assert counts1["verified"] == 265
            assert counts1.get("needs_review", 0) == 0
            assert counts1["excluded_non_dalat"] == 1
            # T10: dalat_1b3b5eff95 excluded immediately on run 1
            excl = check1.get(Place, "dalat_1b3b5eff95")
            assert excl is not None and excl.verification_status == "excluded_non_dalat"

        # Run 2 (T05)
        with Factory() as db:
            ins2, upd2 = seed.seed_places_from_file(db, RAW_DATA_PATH)
            assert (ins2, upd2) == (0, 266)

        with Factory() as check2:
            counts2 = Counter(r.verification_status for r in check2.query(Place).all())
            assert counts2 == {"verified": 265, "excluded_non_dalat": 1}
    finally:
        eng.dispose()


def test_t06_fresh_and_legacy_produce_equivalent_business_data(tmp_path):
    """T06: Fresh database và legacy upgraded database cho kết quả nghiệp vụ tương đương trên toàn bộ 266 địa điểm."""
    f_eng = _make_fresh_engine(tmp_path / "fresh_t06.db")
    l_eng = _build_legacy_2624dcf_db(tmp_path / "legacy_t06.db")
    try:
        FFactory = sessionmaker(bind=f_eng, autocommit=False, autoflush=False)
        with FFactory() as fdb:
            seed.seed_places_from_file(fdb, RAW_DATA_PATH)

        seed.ensure_places_schema_columns(l_eng)
        LFactory = sessionmaker(bind=l_eng, autocommit=False, autoflush=False)
        with LFactory() as ldb:
            seed.seed_places_from_file(ldb, RAW_DATA_PATH)

        with FFactory() as fcheck, LFactory() as lcheck:
            fresh_map = {p.id: p for p in fcheck.query(Place).all()}
            legacy_map = {p.id: p for p in lcheck.query(Place).all()}
            assert set(fresh_map) == set(legacy_map)
            mismatches = []
            for pid, fp in fresh_map.items():
                lp = legacy_map[pid]
                for col in BUSINESS_PLACE_COLUMNS:
                    if getattr(fp, col) != getattr(lp, col):
                        mismatches.append((pid, col, getattr(fp, col), getattr(lp, col)))
            assert mismatches == [], f"Unexpected differences between fresh and legacy: {mismatches[:5]}"
    finally:
        f_eng.dispose()
        l_eng.dispose()


def test_t07_t08_non_catalog_places_and_relations_preserved_after_legacy_migration(tmp_path):
    """T07 & T08: Bản ghi ngoài catalog cùng Trip, TripMember, Itinerary, ActivityCheckin và UserFavorite được bảo toàn."""
    eng = _build_legacy_2624dcf_db(tmp_path / "legacy_rel.db", with_relations=True)
    Factory = sessionmaker(bind=eng, autocommit=False, autoflush=False)
    try:
        seed.ensure_places_schema_columns(eng)
        with Factory() as db:
            seed.seed_places_from_file(db, RAW_DATA_PATH)
            seed.seed_places_from_file(db, RAW_DATA_PATH)

        with Factory() as verify_db:
            # T07: Non-catalog record intact
            ext = verify_db.get(Place, "custom_outside_catalog_01")
            assert ext is not None
            assert ext.name == "Quán Cà Phê Ngoài Catalog"
            assert ext.latitude == 11.945 and ext.longitude == 108.438
            assert ext.ticket_price == 45000.0
            assert ext.is_indoor is True
            assert ext.verification_status == "verified"

            # T08: All relations intact
            trip = verify_db.get(Trip, "legacy-trip-01")
            assert trip is not None and trip.owner_id == "legacy-user-01"
            assert verify_db.query(TripMember).filter(TripMember.trip_id == "legacy-trip-01").count() == 1
            itins = verify_db.query(Itinerary).filter(Itinerary.trip_id == "legacy-trip-01").order_by(Itinerary.order_index).all()
            assert [i.place_id for i in itins] == ["dalat_1d3d9a49f5", "custom_outside_catalog_01"]
            assert verify_db.query(ActivityCheckin).filter(ActivityCheckin.itinerary_id == "legacy-itin-01").count() == 1
            favs = {f.place_id for f in verify_db.query(UserFavorite).filter(UserFavorite.user_id == "legacy-user-01").all()}
            assert favs == {"dalat_1d3d9a49f5", "custom_outside_catalog_01"}
    finally:
        eng.dispose()


def test_t09_duplicate_id_rolls_back_without_partial_updates(temp_db, tmp_path):
    """T09: Duplicate place_id không làm cập nhật hoặc chèn dở dang vào DB."""
    Factory, _ = temp_db
    init_file = _write_places(tmp_path, "init.json", [
        {"place_id": "p_existing", "name": "Original Name", "category": "Café", "verification_status": "verified"},
    ])
    with Factory() as db:
        assert seed.seed_places_from_file(db, init_file) == (1, 0)

    bad_file = _write_places(tmp_path, "dup_batch.json", [
        {"place_id": "p_existing", "name": "Mutated Name", "category": "Café", "verification_status": "verified"},
        {"place_id": "p_new_before_dup", "name": "Should Not Persist", "category": "Café", "verification_status": "verified"},
        {"place_id": "p_dup", "name": "Dup 1", "category": "Café"},
        {"place_id": "p_dup", "name": "Dup 2", "category": "Café"},
    ])
    with Factory() as db:
        with pytest.raises(ValueError, match="p_dup"):
            seed.seed_places_from_file(db, bad_file)

    with Factory() as verify_db:
        assert verify_db.query(Place).count() == 1
        assert verify_db.get(Place, "p_existing").name == "Original Name"
        assert verify_db.get(Place, "p_new_before_dup") is None
        assert verify_db.get(Place, "p_dup") is None


# ==============================================================================
# B. VERIFICATION LIFECYCLE (T11 - T17)
# ==============================================================================

def test_t11_verified_at_never_generated_from_seed_time(temp_db, tmp_path):
    """T11: verified_at không tự sinh từ thời điểm chạy seed; updated_at tách biệt với verified_at."""
    Factory, _ = temp_db
    t1 = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    src = _write_places(tmp_path, "t11.json", [
        {"place_id": "p_no_ts", "name": "No Timestamp", "category": "Café", "verification_status": "verified"},
        {
            "place_id": "p_with_ts",
            "name": "With Timestamp",
            "category": "Café",
            "verification_status": "verified",
            "verified_at": "2026-12-10T08:30:00+07:00",
        },
    ])

    with Factory() as db:
        seed.seed_places_from_file(db, src, now_utc=t1)
    with Factory() as db:
        seed.seed_places_from_file(db, src, now_utc=t2)

    with Factory() as verify_db:
        p_no = verify_db.get(Place, "p_no_ts")
        p_yes = verify_db.get(Place, "p_with_ts")
        assert p_no.verified_at is None
        assert seed._normalize_utc(p_no.updated_at) == t2
        # 08:30+07:00 == 01:30 UTC
        assert seed._normalize_utc(p_yes.verified_at) == datetime(2026, 12, 10, 1, 30, tzinfo=timezone.utc)
        assert seed._normalize_utc(p_yes.updated_at) == t2


def test_t12_verified_data_unchanged_preserves_status_and_timestamp(temp_db, tmp_path):
    """T12: Dữ liệu verified không đổi khi chạy lại giữ nguyên verification_status và verified_at."""
    Factory, _ = temp_db
    v1 = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 18, 8, 0, tzinfo=timezone.utc)
    src = _write_places(tmp_path, "t12.json", [
        {
            "place_id": "p_unchanged",
            "name": "Stable Cafe",
            "address": "10 Trần Phú",
            "lat": 11.94,
            "lng": 108.44,
            "category": "Café",
            "verification_status": "verified",
            "verified_at": v1.isoformat(),
        }
    ])
    with Factory() as db:
        seed.seed_places_from_file(db, src, now_utc=t1)
    with Factory() as db:
        seed.seed_places_from_file(db, src, now_utc=t2)

    with Factory() as verify_db:
        row = verify_db.get(Place, "p_unchanged")
        assert row.verification_status == "verified"
        assert seed._normalize_utc(row.verified_at) == v1


def test_t13_verified_data_changed_without_new_verification_becomes_needs_review(temp_db, tmp_path):
    """T13: Dữ liệu verified thay đổi thực sự mà thiếu verified_at mới chuyển sang needs_review."""
    Factory, _ = temp_db
    v1 = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)
    src = _write_places(tmp_path, "t13.json", [
        {
            "place_id": "p_change",
            "name": "Cafe Gốc",
            "address": "10 Trần Phú",
            "lat": 11.94,
            "lng": 108.44,
            "verification_status": "verified",
            "verified_at": v1.isoformat(),
        }
    ])
    with Factory() as db:
        seed.seed_places_from_file(db, src, now_utc=t1)

    # Change address while keeping same old verified_at (or omitting verified_at)
    src_changed = _write_places(tmp_path, "t13_changed.json", [
        {
            "place_id": "p_change",
            "name": "Cafe Gốc",
            "address": "99 Nguyễn Văn Cừ",
            "lat": 11.94,
            "lng": 108.44,
            "verification_status": "verified",
            "verified_at": v1.isoformat(),
        }
    ])
    with Factory() as db:
        seed.seed_places_from_file(db, src_changed, now_utc=t1 + timedelta(hours=1))

    with Factory() as verify_db:
        row = verify_db.get(Place, "p_change")
        assert row.address == "99 Nguyễn Văn Cừ"
        assert row.verification_status == "needs_review"
        assert seed._normalize_utc(row.verified_at) == v1


def test_t14_valid_reverification_restores_verified_status_and_updates_verified_at(temp_db, tmp_path):
    """T14: Sau khi needs_review, nguồn cung cấp bằng chứng xác minh mới hợp lệ phục hồi cả verified_at lẫn verified."""
    Factory, _ = temp_db
    v1 = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)
    v2 = datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc)
    t_run = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)

    s1 = _write_places(tmp_path, "t14_1.json", [
        {"place_id": "p_reverify", "name": "Quán A", "address": "Số 1", "verification_status": "verified", "verified_at": v1.isoformat()}
    ])
    s2 = _write_places(tmp_path, "t14_2.json", [
        {"place_id": "p_reverify", "name": "Quán A Mới", "address": "Số 1", "verification_status": "verified"}
    ])
    s3 = _write_places(tmp_path, "t14_3.json", [
        {"place_id": "p_reverify", "name": "Quán A Mới", "address": "Số 1", "verification_status": "verified", "verified_at": v2.isoformat()}
    ])

    with Factory() as db:
        seed.seed_places_from_file(db, s1, now_utc=t_run)
        assert db.get(Place, "p_reverify").verification_status == "verified"

    with Factory() as db:
        seed.seed_places_from_file(db, s2, now_utc=t_run)
        assert db.get(Place, "p_reverify").verification_status == "needs_review"

    with Factory() as db:
        seed.seed_places_from_file(db, s3, now_utc=t_run)

    with Factory() as verify_db:
        row = verify_db.get(Place, "p_reverify")
        assert row.verification_status == "verified"
        assert seed._normalize_utc(row.verified_at) == v2


def test_t15_older_verification_timestamp_cannot_override_newer_decision(temp_db, tmp_path):
    """T15: Dữ liệu xác minh có verified_at cũ hơn không được ghi đè quyết định xác minh mới hơn."""
    Factory, _ = temp_db
    v_old = datetime(2026, 12, 5, 8, 0, tzinfo=timezone.utc)
    v_new = datetime(2026, 12, 15, 8, 0, tzinfo=timezone.utc)
    t_run = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)

    # Case 1: verified at v_new -> older snapshot (v_old) with different name/status cannot clobber
    # Case 2: needs_review with v_new -> older snapshot (v_old) saying verified cannot restore
    s1 = _write_places(tmp_path, "t15_1.json", [
        {"place_id": "p_stale_1", "name": "Newer Name", "verification_status": "verified", "verified_at": v_new.isoformat()},
        {"place_id": "p_stale_2", "name": "Initial", "verification_status": "verified", "verified_at": v_new.isoformat()},
    ])
    with Factory() as db:
        seed.seed_places_from_file(db, s1, now_utc=t_run)

    s2 = _write_places(tmp_path, "t15_2.json", [
        {"place_id": "p_stale_2", "name": "Changed Without Proof", "verification_status": "verified"},
    ])
    with Factory() as db:
        seed.seed_places_from_file(db, s2, now_utc=t_run)
        assert db.get(Place, "p_stale_2").verification_status == "needs_review"

    s_stale = _write_places(tmp_path, "t15_stale.json", [
        {"place_id": "p_stale_1", "name": "Old Stale Name", "verification_status": "unverified", "verified_at": v_old.isoformat()},
        {"place_id": "p_stale_2", "name": "Old Stale Name", "verification_status": "verified", "verified_at": v_old.isoformat()},
    ])
    with Factory() as db:
        seed.seed_places_from_file(db, s_stale, now_utc=t_run)

    with Factory() as verify_db:
        r1 = verify_db.get(Place, "p_stale_1")
        r2 = verify_db.get(Place, "p_stale_2")
        assert r1.name == "Newer Name"
        assert r1.verification_status == "verified"
        assert seed._normalize_utc(r1.verified_at) == v_new
        assert r2.name == "Changed Without Proof"
        assert r2.verification_status == "needs_review"
        assert seed._normalize_utc(r2.verified_at) == v_new


@pytest.mark.parametrize(
    "bad_verified_at",
    ["not-a-date", "2099-01-01T00:00:00Z", 123456, "2026-12-19T00:00:00Z"],
)
def test_t16_invalid_future_and_missing_verified_at_and_status(temp_db, tmp_path, bad_verified_at):
    """T16: Xử lý an toàn invalid/future/missing verified_at, missing verification_status và explicit unverified."""
    Factory, _ = temp_db
    v1 = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)
    t_run = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)

    # 1. Insert edge cases: missing status -> unverified; invalid/future verified_at -> verified_at=None & needs_review
    s1 = _write_places(tmp_path, "t16_init.json", [
        {"place_id": "p_missing_status", "name": "Missing Status"},
        {"place_id": "p_bad_insert", "name": "Bad Insert", "verification_status": "verified", "verified_at": bad_verified_at},
        {"place_id": "p_review_target", "name": "Target", "verification_status": "verified", "verified_at": v1.isoformat()},
        {"place_id": "p_explicit_unv", "name": "Explicit Unv", "verification_status": "verified", "verified_at": v1.isoformat()},
    ])
    with Factory() as db:
        seed.seed_places_from_file(db, s1, now_utc=t_run)

    # Transition p_review_target to needs_review first
    s_mod = _write_places(tmp_path, "t16_mod.json", [
        {"place_id": "p_review_target", "name": "Target Changed", "verification_status": "verified"},
        {"place_id": "p_explicit_unv", "name": "Explicit Unv", "verification_status": "unverified"},
    ])
    with Factory() as db:
        seed.seed_places_from_file(db, s_mod, now_utc=t_run)

    # Try re-verifying with invalid/future verified_at -> must NOT promote to verified or corrupt verified_at
    s_bad_reverify = _write_places(tmp_path, "t16_bad_reverify.json", [
        {"place_id": "p_review_target", "name": "Target Changed", "verification_status": "verified", "verified_at": bad_verified_at},
        {"place_id": "p_missing_status", "name": "Missing Status", "verification_status": "verified"},
    ])
    with Factory() as db:
        seed.seed_places_from_file(db, s_bad_reverify, now_utc=t_run)

    with Factory() as verify_db:
        assert verify_db.get(Place, "p_missing_status").verification_status == "unverified"
        p_bad = verify_db.get(Place, "p_bad_insert")
        assert p_bad.verified_at is None
        assert p_bad.verification_status == "needs_review"
        p_rev = verify_db.get(Place, "p_review_target")
        assert p_rev.verification_status == "needs_review"
        assert seed._normalize_utc(p_rev.verified_at) == v1
        assert verify_db.get(Place, "p_explicit_unv").verification_status == "unverified"


def test_t17_explicit_exclusion_not_wrongly_restored_by_normal_seed(temp_db, tmp_path):
    """T17: Địa điểm bị loại trừ không bị tự động phục hồi thành verified bởi lần seed thông thường."""
    Factory, _ = temp_db
    t_run = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)

    s1 = _write_places(tmp_path, "t17_1.json", [
        {"place_id": "p_excl", "name": "Non-Dalat Shop", "verification_status": "excluded_non_dalat"},
    ])
    s2 = _write_places(tmp_path, "t17_2.json", [
        {
            "place_id": "p_excl",
            "name": "Non-Dalat Shop",
            "verification_status": "verified",
            "verified_at": "2026-12-18T09:00:00Z",
        },
    ])
    with Factory() as db:
        seed.seed_places_from_file(db, s1, now_utc=t_run)
    with Factory() as db:
        seed.seed_places_from_file(db, s2, now_utc=t_run)

    with Factory() as verify_db:
        row = verify_db.get(Place, "p_excl")
        assert row.verification_status == "excluded_non_dalat"


# ==============================================================================
# C. DATA PRESERVATION (T18 - T25)
# ==============================================================================

def test_t18_missing_gps_in_source_preserves_verified_gps_and_supports_explicit_clear(temp_db, tmp_path):
    """T18: GPS cũ hợp lệ được bảo toàn khi nguồn mới thiếu/null GPS; hỗ trợ xóa chủ động qua clear_fields."""
    Factory, _ = temp_db
    s1 = _write_places(tmp_path, "t18_1.json", [
        {
            "place_id": "p_gps",
            "name": "Hồ Xuân Hương",
            "address": "Phường 1, Đà Lạt",
            "lat": 11.9404,
            "lng": 108.4425,
            "google_maps_url": "https://maps.google.com/?q=11.9404,108.4425",
            "images": ["https://example.com/1.webp"],
            "verification_status": "verified",
        }
    ])
    s2_missing = _write_places(tmp_path, "t18_2.json", [
        {
            "place_id": "p_gps",
            "name": "Hồ Xuân Hương",
            "address": "",
            "lat": None,
            "lng": None,
            "google_maps_url": None,
            "images": [],
            "verification_status": "verified",
        }
    ])
    with Factory() as db:
        seed.seed_places_from_file(db, s1)
    with Factory() as db:
        seed.seed_places_from_file(db, s2_missing)

    with Factory() as verify_db:
        row = verify_db.get(Place, "p_gps")
        assert row.latitude == pytest.approx(11.9404)
        assert row.longitude == pytest.approx(108.4425)
        assert row.address == "Phường 1, Đà Lạt"
        assert row.google_maps_url == "https://maps.google.com/?q=11.9404,108.4425"
        assert row.images == ["https://example.com/1.webp"]
        assert row.verification_status == "verified"

    # Explicit clear revokes GPS pair together
    s3_clear = _write_places(tmp_path, "t18_3.json", [
        {"place_id": "p_gps", "name": "Hồ Xuân Hương", "clear_fields": ["gps"], "verification_status": "verified"}
    ])
    with Factory() as db:
        seed.seed_places_from_file(db, s3_clear)
    with Factory() as verify_db:
        row = verify_db.get(Place, "p_gps")
        assert row.latitude is None and row.longitude is None
        assert row.verification_status == "needs_review"


@pytest.mark.parametrize(
    "partial_payload",
    [
        {"lat": 11.955, "lng": None},
        {"lat": None, "lng": 108.455},
        {"lat": 11.955},
        {"lng": 108.455},
    ],
)
def test_t19_single_coordinate_never_mixes_new_and_old_gps(temp_db, tmp_path, partial_payload):
    """T19: Chỉ có một tọa độ không bao giờ ghép lat mới với lng cũ (hoặc ngược lại)."""
    Factory, _ = temp_db
    s1 = _write_places(tmp_path, "t19_1.json", [
        {"place_id": "p_pair", "name": "Place GPS", "lat": 11.940, "lng": 108.440, "verification_status": "verified"},
    ])
    s2 = _write_places(tmp_path, "t19_2.json", [
        {"place_id": "p_pair", "name": "Place GPS", "verification_status": "verified", **partial_payload},
        {"place_id": "p_pair_new", "name": "New Partial", "verification_status": "verified", **partial_payload},
    ])
    with Factory() as db:
        seed.seed_places_from_file(db, s1)
    with Factory() as db:
        seed.seed_places_from_file(db, s2)

    with Factory() as verify_db:
        existing = verify_db.get(Place, "p_pair")
        assert existing.latitude == pytest.approx(11.940)
        assert existing.longitude == pytest.approx(108.440)
        inserted = verify_db.get(Place, "p_pair_new")
        assert inserted.latitude is None and inserted.longitude is None


@pytest.mark.parametrize(
    "invalid_gps",
    [
        {"lat": 48.8566, "lng": 2.3522},
        {"lat": -11.94, "lng": 108.44},
        {"lat": True, "lng": False},
        {"lat": "11.94", "lng": "108.44"},
    ],
)
def test_t20_invalid_new_gps_preserves_existing_valid_gps(temp_db, tmp_path, invalid_gps):
    """T20: GPS mới ngoài biên/sai kiểu không ghi đè GPS hợp lệ hiện có."""
    Factory, _ = temp_db
    s1 = _write_places(tmp_path, "t20_1.json", [
        {"place_id": "p_valid_gps", "name": "Dalat Spot", "lat": 11.941, "lng": 108.441, "verification_status": "verified"},
    ])
    s2 = _write_places(tmp_path, "t20_2.json", [
        {"place_id": "p_valid_gps", "name": "Dalat Spot", "verification_status": "verified", **invalid_gps},
    ])
    with Factory() as db:
        seed.seed_places_from_file(db, s1)
    with Factory() as db:
        seed.seed_places_from_file(db, s2)

    with Factory() as verify_db:
        row = verify_db.get(Place, "p_valid_gps")
        assert row.latitude == pytest.approx(11.941)
        assert row.longitude == pytest.approx(108.441)
        assert row.verification_status == "verified"


def test_t21_free_price_zero_vs_unknown_price_none_preserved(temp_db, tmp_path):
    """T21: Phân biệt rạch ròi giá miễn phí (0.0) và giá chưa biết (None), không coi 0.0 là dữ liệu thiếu."""
    Factory, _ = temp_db
    s1 = _write_places(tmp_path, "t21_1.json", [
        {"place_id": "p_free", "name": "Quảng trường", "extra_data": {"price_range_vnd": "Miễn phí"}, "verification_status": "verified"},
        {"place_id": "p_unknown", "name": "Chưa rõ giá", "extra_data": {}, "verification_status": "verified"},
    ])
    # Re-seed p_free with missing price -> 0.0 MUST be preserved!
    s2 = _write_places(tmp_path, "t21_2.json", [
        {"place_id": "p_free", "name": "Quảng trường", "extra_data": {}, "verification_status": "verified"},
        {"place_id": "p_unknown", "name": "Chưa rõ giá", "extra_data": {}, "verification_status": "verified"},
    ])
    with Factory() as db:
        seed.seed_places_from_file(db, s1)
    with Factory() as db:
        seed.seed_places_from_file(db, s2)

    with Factory() as verify_db:
        free_row = verify_db.get(Place, "p_free")
        unk_row = verify_db.get(Place, "p_unknown")
        assert free_row.ticket_price == 0.0
        assert free_row.price_metadata["price_type"] == "ticket"
        assert unk_row.ticket_price is None
        assert unk_row.price_metadata["unit"] == "unknown"


def test_t22_t23_t24_room_whole_unit_and_lower_bound_never_become_ticket_price_and_fix_legacy(temp_db, tmp_path):
    """T22, T23, T24: Giá phòng, nguyên căn và cận dưới > 1.000.000 không thành ticket_price và sửa được giá sai cũ."""
    Factory, _ = temp_db
    # Seed initial rows with WRONG legacy numeric ticket_price (simulating old schema bug)
    with Factory() as db:
        db.add_all([
            Place(id="p_room", name="Hotel A", ticket_price=500000.0, verification_status="verified"),
            Place(id="p_unit", name="Villa B", ticket_price=700000.0, verification_status="verified"),
            Place(id="p_lb", name="Luxury C", ticket_price=1000000.0, verification_status="verified"),
        ])
        db.commit()

    src = _write_places(tmp_path, "t22_24.json", [
        {"place_id": "p_room", "name": "Hotel A", "extra_data": {"price_range_vnd": "500.000 - 800.000đ/đêm"}, "verification_status": "verified"},
        {"place_id": "p_unit", "name": "Villa B", "extra_data": {"price_range_vnd": "700.000 - 1.600.000 VNĐ / đêm (Cho thuê nguyên căn)"}, "verification_status": "verified"},
        {"place_id": "p_lb", "name": "Luxury C", "extra_data": {"price_range_vnd": "> 1,000,000 VND"}, "verification_status": "verified"},
    ])
    with Factory() as db:
        seed.seed_places_from_file(db, src)

    with Factory() as verify_db:
        room = verify_db.get(Place, "p_room")
        assert room.ticket_price is None
        assert room.price_metadata["unit"] == "per_room_per_night"
        assert room.price_metadata["price_min"] == 500000.0 and room.price_metadata["price_max"] == 800000.0

        unit = verify_db.get(Place, "p_unit")
        assert unit.ticket_price is None
        assert unit.price_metadata["unit"] == "per_whole_unit_per_night"
        assert unit.price_metadata["price_min"] == 700000.0 and unit.price_metadata["price_max"] == 1600000.0

        lb = verify_db.get(Place, "p_lb")
        assert lb.ticket_price is None
        assert lb.price_metadata["operator"] == ">"
        assert lb.price_metadata["price_type"] == "lower_bound"
        assert lb.price_metadata["price_min"] == 1000000.0 and lb.price_metadata["price_max"] is None


def test_t25_is_indoor_false_vs_none_distinguished_and_preserved(temp_db, tmp_path):
    """T25: False (Ngoài trời) và None (chưa rõ) của is_indoor được phân biệt và bảo toàn khi nguồn mới thiếu."""
    Factory, _ = temp_db
    s1 = _write_places(tmp_path, "t25_1.json", [
        {"place_id": "p_outdoor", "name": "Đồi Chè", "extra_data": {"weather_suitability": "Ngoài trời"}, "verification_status": "verified"},
        {"place_id": "p_indoor", "name": "Bảo tàng", "extra_data": {"weather_suitability": "Trong nhà"}, "verification_status": "verified"},
        {"place_id": "p_both", "name": "Quán Sân Vườn", "extra_data": {"weather_suitability": "Cả hai"}, "verification_status": "verified"},
        {"place_id": "p_unknown", "name": "Chưa rõ", "extra_data": {}, "verification_status": "verified"},
    ])
    # Re-seed without weather_suitability -> existing verified False/True MUST NOT be wiped to None!
    s2 = _write_places(tmp_path, "t25_2.json", [
        {"place_id": "p_outdoor", "name": "Đồi Chè", "extra_data": {}, "verification_status": "verified"},
        {"place_id": "p_indoor", "name": "Bảo tàng", "extra_data": {}, "verification_status": "verified"},
        {"place_id": "p_both", "name": "Quán Sân Vườn", "extra_data": {}, "verification_status": "verified"},
        {"place_id": "p_unknown", "name": "Chưa rõ", "extra_data": {}, "verification_status": "verified"},
    ])
    with Factory() as db:
        seed.seed_places_from_file(db, s1)
    with Factory() as db:
        seed.seed_places_from_file(db, s2)

    with Factory() as verify_db:
        assert verify_db.get(Place, "p_outdoor").is_indoor is False
        assert verify_db.get(Place, "p_outdoor").weather_suitability == "Ngoài trời"
        assert verify_db.get(Place, "p_indoor").is_indoor is True
        assert verify_db.get(Place, "p_both").is_indoor is True
        assert verify_db.get(Place, "p_unknown").is_indoor is None
        assert verify_db.get(Place, "p_unknown").weather_suitability is None


# ==============================================================================
# D. OPENING SCHEDULE (T26 - T34)
# ==============================================================================

def test_t26_one_day_24h_and_other_days_with_shifts():
    """T26: Một ngày mở cửa cả ngày, các ngày khác hoạt động theo ca (không gán 24h cho cả tuần)."""
    raw = (
        "Thứ Hai: 05:15–06:15 và 17:15–18:15 | Thứ Ba: 05:15–06:15 và 17:15–18:15 | "
        "Thứ Tư: 05:15–06:15 và 17:15–18:15 | Thứ Năm: 05:15–06:15 và 17:15–18:15 | "
        "Thứ Sáu: 05:15–06:15 và 17:15–18:15 | Thứ Bảy: 05:15–06:15 và 17:15–18:15 | "
        "Chủ Nhật: Mở cửa cả ngày"
    )
    o, c, sched = seed.parse_opening_schedule(raw)
    assert (o, c) == (None, None)
    assert sched["status"] == "weekly_variable"
    assert sched["raw"] == raw
    assert sched["days"]["sun"]["state"] == "OPEN"
    assert sched["days"]["sun"]["open_24h"] is True
    assert sched["days"]["sun"]["shifts"] == [{"open": "00:00", "close": "23:59", "overnight": False}]
    for day in ("mon", "tue", "wed", "thu", "fri", "sat"):
        assert sched["days"][day]["state"] == "OPEN"
        assert sched["days"][day].get("open_24h") is not True
        assert sched["days"][day]["shifts"] == [
            {"open": "05:15", "close": "06:15", "overnight": False},
            {"open": "17:15", "close": "18:15", "overnight": False},
        ]


def test_t27_closed_open_and_unknown_day_states():
    """T27: Phân biệt rõ ngày CLOSED, OPEN và UNKNOWN."""
    raw = "Thứ Hai: 08:00–17:00 | Thứ Ba: Đóng cửa | Thứ Tư: Đang cập nhật"
    o, c, sched = seed.parse_opening_schedule(raw)
    assert (o, c) == (None, None)
    assert sched["days"]["mon"]["state"] == "OPEN" and sched["days"]["mon"]["closed"] is False
    assert sched["days"]["tue"]["state"] == "CLOSED" and sched["days"]["tue"]["closed"] is True
    assert sched["days"]["tue"]["shifts"] == []
    assert sched["days"]["wed"]["state"] == "UNKNOWN" and sched["days"]["wed"]["closed"] is None


def test_t28_multiple_shifts_including_adjacent_ranges():
    """T28: Hỗ trợ nhiều ca trong ngày kể cả khoảng giờ viết liền nhau."""
    o1, c1, s1 = seed.parse_opening_schedule("05:15–06:1517:15–18:15")
    assert (o1, c1) == (None, None)
    assert s1["status"] == "daily_multi_shift"
    assert s1["shifts"] == [
        {"open": "05:15", "close": "06:15", "overnight": False},
        {"open": "17:15", "close": "18:15", "overnight": False},
    ]

    o2, c2, s2 = seed.parse_opening_schedule("Thứ Hai07:30–11:3013:30–17:00 | Thứ Ba07:30–11:3013:30–17:00")
    assert (o2, c2) == (None, None)
    assert len(s2["days"]["mon"]["shifts"]) == 2
    assert s2["days"]["mon"]["shifts"][1] == {"open": "13:30", "close": "17:00", "overnight": False}


def test_t29_overnight_hours_single_and_weekly():
    """T29: Hỗ trợ giờ qua đêm cho cả chuỗi đơn và lịch tuần."""
    o1, c1, s1 = seed.parse_opening_schedule("18:00–02:00")
    assert (o1, c1) == ("18:00", "02:00")
    assert s1["shifts"][0]["overnight"] is True

    raw_w = "Thứ Sáu: 19:00–01:30 | Thứ Bảy: 19:00–02:00"
    o2, c2, s2 = seed.parse_opening_schedule(raw_w)
    assert (o2, c2) == (None, None)
    assert s2["days"]["fri"]["shifts"][0]["overnight"] is True
    assert s2["days"]["sat"]["shifts"][0]["overnight"] is True


def test_t30_missing_days_never_fabricated():
    """T30: Không tự điền lịch cho những ngày thiếu dữ liệu."""
    raw = "Thứ Hai: 08:00–17:00 | Thứ Sáu: 08:00–17:00"
    o, c, sched = seed.parse_opening_schedule(raw)
    assert (o, c) == (None, None)
    assert set(sched["days"].keys()) == {"mon", "fri"}


def test_t31_uniform_weekly_and_all_week_24h_and_standalone_24h():
    """T31: Lịch đồng nhất cả 7 ngày, dải Thứ Hai - Chủ Nhật, cả tuần 24h, và chuỗi 24/24 không có thứ."""
    uniform_7 = " | ".join(f"{d}08:00–21:00" for d in ("Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật"))
    o1, c1, s1 = seed.parse_opening_schedule(uniform_7)
    assert (o1, c1) == ("08:00", "21:00") and s1["status"] == "weekly_uniform"

    o2, c2, s2 = seed.parse_opening_schedule("Thứ Hai - Chủ Nhật: 07:00–17:00")
    assert (o2, c2) == ("07:00", "17:00") and s2["status"] == "weekly_uniform" and len(s2["days"]) == 7

    all_24h = " | ".join(f"{d}Mở cửa cả ngày" for d in ("Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật"))
    o3, c3, s3 = seed.parse_opening_schedule(all_24h)
    assert (o3, c3) == ("00:00", "23:59") and s3["status"] == "open_24h" and len(s3["days"]) == 7

    o4, c4, s4 = seed.parse_opening_schedule("24/24")
    assert (o4, c4) == ("00:00", "23:59") and s4["status"] == "open_24h"
    assert seed.parse_opening_hours("Mở cả ngày·Xem thêm giờ") == ("00:00", "23:59")


@pytest.mark.parametrize(
    "raw_text,expected_status",
    [
        ("Check-in 14:00 / Check-out 12:00", "checkin_checkout_only"),
        ("Nhận phòng 14:00 - Trả phòng 12:00", "checkin_checkout_only"),
        ("Đang mở cửa", "temporary_status_only"),
        ("Đang mở cửa · Đóng cửa vào 20:45·Xem thêm giờ", "temporary_status_only"),
        ("Đã đóng cửa · Mở cửa lúc 8:00 CN·Doanh nghiệp này xác nhận 11 tuần trước·Xem thêm giờ", "temporary_status_only"),
        ("Đóng cửa hôm nay", "temporary_status_only"),
        ("Đóng cửa sau 10 phút nữa", "temporary_status_only"),
    ],
)
def test_t32_checkin_checkout_and_temporary_status_not_treated_as_visiting_hours(raw_text, expected_status):
    """T32: Giờ nhận/trả phòng và trạng thái tạm thời không trở thành giờ tham quan."""
    o, c, sched = seed.parse_opening_schedule(raw_text)
    assert (o, c) == (None, None)
    assert sched["status"] == expected_status
    assert sched["raw"] == raw_text
    assert seed.parse_opening_hours(raw_text) == (None, None)


def test_t33_real_data_dalat_cathedral_858c64b109_persisted_in_db(temp_db):
    """T33: Dữ liệu thật dalat_858c64b109 (Nhà Thờ Chánh Tòa) đọc lại từ DB đúng lịch từng ngày."""
    Factory, _ = temp_db
    with Factory() as db:
        seed.seed_places_from_file(db, RAW_DATA_PATH)

    with Factory() as verify_db:
        cathedral = verify_db.get(Place, "dalat_858c64b109")
        assert cathedral is not None
        assert "Nhà Thờ Chánh Tòa" in cathedral.name
        assert cathedral.open_time is None and cathedral.close_time is None
        assert cathedral.opening_hours_raw and "Chủ NhậtMở cửa cả ngày" in cathedral.opening_hours_raw
        assert cathedral.opening_schedule["status"] == "weekly_variable"
        assert cathedral.opening_schedule["days"]["sun"]["state"] == "OPEN"
        assert cathedral.opening_schedule["days"]["sun"]["open_24h"] is True
        for day in ("mon", "tue", "wed", "thu", "fri", "sat"):
            assert cathedral.opening_schedule["days"][day]["state"] == "OPEN"
            assert cathedral.opening_schedule["days"][day]["shifts"] == [
                {"open": "05:15", "close": "06:15", "overnight": False},
                {"open": "17:15", "close": "18:15", "overnight": False},
            ]


def test_t34_real_data_annas_coffee_ffb6d08e1b_persisted_in_db(temp_db):
    """T34: Dữ liệu thật dalat_ffb6d08e1b (Anna's Coffee House) đọc lại từ DB đúng ngày đóng cửa Thứ Ba."""
    Factory, _ = temp_db
    with Factory() as db:
        seed.seed_places_from_file(db, RAW_DATA_PATH)

    with Factory() as verify_db:
        anna = verify_db.get(Place, "dalat_ffb6d08e1b")
        assert anna is not None
        assert anna.open_time is None and anna.close_time is None
        assert anna.opening_hours_raw and "Thứ BaĐóng cửa" in anna.opening_hours_raw
        assert anna.opening_schedule["status"] == "weekly_variable"
        assert anna.opening_schedule["days"]["tue"]["state"] == "CLOSED"
        assert anna.opening_schedule["days"]["tue"]["closed"] is True
        for day in ("mon", "wed", "thu", "fri", "sat", "sun"):
            assert anna.opening_schedule["days"][day]["state"] == "OPEN"
            assert anna.opening_schedule["days"][day]["shifts"] == [
                {"open": "07:30", "close": "17:00", "overnight": False},
            ]


# ==============================================================================
# E. INTEGRATION & MIGRATION SAFETY (T35 - T38)
# ==============================================================================

def test_t35_t36_t37_demo_places_planning_pool_and_smart_notice_indoor_after_legacy_migration(tmp_path):
    """T35, T36, T37: Sau legacy migration, demo Đà Lạt, verified candidate pool và Smart Notice indoor hoạt động đầy đủ."""
    eng = _build_legacy_2624dcf_db(tmp_path / "legacy_int.db")
    Factory = sessionmaker(bind=eng, autocommit=False, autoflush=False)
    try:
        seed.ensure_places_schema_columns(eng)
        with Factory() as db:
            seed.seed_places_from_file(db, RAW_DATA_PATH)

        with Factory() as verify_db:
            # T35: All demo Đà Lạt places are verified & queryable with valid GPS
            demo_ids = ("dalat_1d3d9a49f5", "dalat_74ea7429ca", "dalat_c8a3c13243", "dalat_8adcd7cbb9")
            for pid in demo_ids:
                p = verify_db.get(Place, pid)
                assert p is not None, f"Missing demo place {pid}"
                assert p.verification_status == "verified", f"Demo place {pid} lost verified status"
                assert p.latitude is not None and p.longitude is not None

            # T36: Planning candidate pool has 265 verified Đà Lạt places and excludes dalat_1b3b5eff95
            verified_pool = queries.get_verified_places(verify_db, city="Đà Lạt", limit=500)
            assert len(verified_pool) == 265
            assert all(p.id != "dalat_1b3b5eff95" for p in verified_pool)

            # T37: Smart Notice indoor candidates queryable and strictly excludes outdoor/unknown
            indoor_pool = queries.get_verified_places(verify_db, city="Đà Lạt", is_indoor=True, limit=500)
            assert len(indoor_pool) >= 50
            assert all(p.is_indoor is True and p.weather_suitability in ("Trong nhà", "Cả hai") for p in indoor_pool)

            nearby_indoor = queries.get_nearby_places_haversine(
                verify_db, user_lat=11.9404, user_lng=108.4425, radius_km=10.0, is_indoor=True, max_results=20
            )
            assert len(nearby_indoor) > 0
            assert all(item["is_indoor"] is True for item in nearby_indoor)
    finally:
        eng.dispose()


def test_t38_be01_to_be04_helpers_api_and_static_migration_review(tmp_path):
    """T38: Bảo toàn helper Backend (BE01-BE04), _place_category PR#38 trên cả Place và _PlaceSnapshot, và static SQL review."""
    eng = _make_fresh_engine(tmp_path / "t38.db")
    Factory = sessionmaker(bind=eng, autocommit=False, autoflush=False)
    try:
        with Factory() as db:
            seed.seed_places_from_file(db, RAW_DATA_PATH)
            seed.seed_demo_data(db)

            # Verify _place_category supports PR#38 categories on BOTH Place and _PlaceSnapshot
            cases = [
                ("Stay / Lakeside Valley Cabin", "accommodation"),
                ("Villa nghỉ dưỡng", "accommodation"),
                ("Bungalow đồi thông", "accommodation"),
                ("Resort Đà Lạt", "accommodation"),
                ("Café", "shopping_cafe"),
                ("Cà phê view đẹp", "shopping_cafe"),
                ("Quán nướng", "food"),
                ("Quán ăn", "food"),
                ("Lẩu gà lá é", "food"),
                ("Quán chay", "food"),
                ("Văn hóa bản địa", "culture"),
                ("Thiên nhiên", "nature"),
                ("Điểm tham quan khác", "tickets"),
            ]
            for raw_cat, expected in cases:
                p = Place(id=f"cat_{expected}_{raw_cat[:4]}", name="Test", category=raw_cat)
                snap = trip_routes._PlaceSnapshot.from_orm(p)
                assert trip_routes._place_category(p) == expected
                assert trip_routes._place_category(snap) == expected

            # Verify preserved Backend helpers
            assert trip_routes._city("Đà Lạt, Lâm Đồng") == "Đà Lạt"
            assert trip_routes._routing_provider_label("tomtom_routes") == "TomTom Routing"
            assert trip_routes._routing_provider_label("google_routes") == "Google Routes"
            assert trip_routes._iso(datetime(2026, 12, 18, 0, 0)) == "2026-12-18T00:00:00+00:00"

            # Verify FastAPI demo trip read works cleanly on migrated/seeded DB
            app = FastAPI()
            app.include_router(auth_routes.router, prefix="/api/v1/auth")
            app.include_router(trip_routes.router, prefix="/api/v1/trips")
            app.include_router(culture_routes.router, prefix="/api/v1")
            app.dependency_overrides[get_db] = lambda: (yield db)

            client = TestClient(app)
            tok = create_access_token({"sub": "demo-user-01"})
            res = client.get("/api/v1/trips/demo-trip-dalat-01", headers={"Authorization": f"Bearer {tok}"})
            assert res.status_code == 200, res.text
            body = res.json()
            assert body["trip_id"] == "demo-trip-dalat-01"
            assert len(body["days"]) >= 2

        # Static review assertions for PR#38 SQL migration & rollback
        up_sql = (MIGRATIONS_DIR / "20261217_03_places_metadata.sql").read_text(encoding="utf-8")
        down_sql = (MIGRATIONS_DIR / "20261217_03_places_metadata_rollback.sql").read_text(encoding="utf-8")
        readme = (MIGRATIONS_DIR / "README.md").read_text(encoding="utf-8")

        assert "DROP TABLE" not in up_sql.upper()
        assert "TRUNCATE" not in up_sql.upper()
        assert "DELETE FROM" not in up_sql.upper()
        for col in ("price_metadata", "weather_suitability", "source_type", "verified_at", "opening_hours_raw", "opening_schedule"):
            assert f"ADD COLUMN IF NOT EXISTS {col}" in up_sql
            assert f"column_name = '{col}'" in up_sql
        assert "ALTER COLUMN is_indoor DROP DEFAULT" in up_sql
        assert "ALTER COLUMN is_indoor DROP NOT NULL" in up_sql
        # Rollback must keep DROP COLUMN commented out by default
        active_down_lines = [ln.strip() for ln in down_sql.splitlines() if ln.strip() and not ln.strip().startswith("--")]
        assert all("DROP COLUMN" not in ln.upper() for ln in active_down_lines)
        assert "Expand" in readme and "20261217_03_places_metadata.sql" in readme
    finally:
        eng.dispose()
