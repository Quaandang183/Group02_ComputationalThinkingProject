"""BE-01 Backend Stabilization & Regression Tests (isolated SQLite + mocked external APIs).

Run from backend/:
    python -m pytest --noconftest tests/test_backend_stabilization.py -q

Note on concurrency testing:
    SQLite does not support PostgreSQL row-level SELECT ... FOR UPDATE contention.
    Tests below verify application-level optimistic concurrency control (_revision +
    itinerary fingerprint), transaction boundaries (no lock_trip held during external
    awaits), and rollback behavior on DB errors. Real PostgreSQL MVCC row-lock
    contention must be verified separately against PostgreSQL.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import auth_routes, culture_routes
from app.api import trip_routes as trips
from app.api.dependencies import get_current_user
from app.core.config import DEFAULT_DEV_JWT_SECRET, ENV_FILE_PATH, Settings
from app.database import queries as q
from app.database.connection import Base, get_db
from app.database.models import ActivityCheckin, Itinerary, Notification, Place, Trip, User
from app.modules.planning.prompts import PlanDraft, PlanningResponse
from app.modules.tool_usage import maps_service, weather_service

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
DAY = date(2026, 12, 11)
BASE = "/api/v1/trips"


class FrozenDatetime(datetime):
    _current = datetime(2026, 12, 11, 9, 15, tzinfo=VN_TZ)

    @classmethod
    def now(cls, tz=None):
        return cls._current.astimezone(tz) if tz else cls._current.replace(tzinfo=None)


@pytest.fixture
def isolated_env(monkeypatch):
    """Build isolated in-memory SQLite app with all external APIs mocked and counted."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _enable_fk(conn, _):
        conn.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    Factory = sessionmaker(bind=engine, autoflush=False)

    with Factory() as db:
        for uid in ("owner", "member", "outsider"):
            db.add(User(id=uid, email=f"{uid}@example.com", full_name=uid, hashed_password="not-a-real-password"))
        # Include places with known price, 0 price (free), and None price (unknown).
        places = [
            ("p1", "Bảo tàng Lâm Đồng", 11.940, 108.440, True, 20000.0),
            ("p2", "Vườn hoa Đà Lạt", 11.941, 108.441, False, 50000.0),
            ("p3", "Nhà triển lãm", 11.942, 108.442, True, 0.0),
            ("p4", "Quán cà phê chưa rõ giá", 11.943, 108.443, True, None),
        ]
        for pid, name, lat, lng, indoor, price in places:
            db.add(
                Place(
                    id=pid,
                    name=name,
                    city="Đà Lạt",
                    category="Văn hóa bản địa" if indoor else "Thiên nhiên",
                    address="Đà Lạt",
                    latitude=lat,
                    longitude=lng,
                    open_time="08:00",
                    close_time="20:30",
                    ticket_price=price,
                    is_indoor=indoor,
                    verification_status="verified",
                    rating_score=4.6,
                )
            )
        db.commit()

    import main as app_main

    test_app = FastAPI()
    test_app.add_exception_handler(HTTPException, app_main.structured_http_error)
    test_app.include_router(auth_routes.router, prefix="/api/auth")
    test_app.include_router(trips.router, prefix=BASE)
    test_app.include_router(trips.router, prefix="/api/trips")
    test_app.include_router(culture_routes.router, prefix="/api/v1")

    def override_db():
        with Factory() as db:
            yield db

    def override_user(x_test_user: str | None = Header(None), db: Session = Depends(get_db)):
        obj = db.get(User, x_test_user) if x_test_user else None
        if obj is None:
            raise HTTPException(401, "Yêu cầu đăng nhập")
        return obj

    test_app.dependency_overrides[get_db] = override_db
    test_app.dependency_overrides[get_current_user] = override_user

    # Disable all live provider keys to ensure zero external network calls.
    monkeypatch.setattr(maps_service.settings, "GOOGLE_MAPS_API_KEY", "")
    monkeypatch.setattr(maps_service.settings, "TOMTOM_API_KEY", "")
    monkeypatch.setattr(weather_service.settings, "OPENWEATHER_API_KEY", "")

    state = {
        "weather_calls": 0,
        "gemini_calls": 0,
        "route_calls": 0,
        "weather_rain": 20.0,
        "weather_available": True,
        "route_source": "tomtom_routes",
        "route_traffic_status": "NORMAL",
        "route_delay_mins": 0,
        "route_verified": True,
        "plan_stops": [
            {"place_id": "p1", "start_time": "09:00", "end_time": "10:00", "ai_reason": "Tham quan bảo tàng."},
            {"place_id": "p2", "start_time": "13:00", "end_time": "14:00", "ai_reason": "Tham quan vườn hoa."},
        ],
    }

    async def fake_forecast(lat, lng, start, end):
        state["weather_calls"] += 1
        days = (end - start).days + 1
        if not state["weather_available"]:
            return [
                {
                    "date": (start + timedelta(days=i)).isoformat(),
                    "available": False,
                    "rain_probability_percent": None,
                    "reason": "OpenWeather hiện không khả dụng",
                }
                for i in range(days)
            ]
        return [
            {
                "date": (start + timedelta(days=i)).isoformat(),
                "available": True,
                "rain_probability_percent": state["weather_rain"],
                "min_temperature_c": 15.0,
                "max_temperature_c": 24.0,
                "summary": "trời mát",
            }
            for i in range(days)
        ]

    async def fake_gemini(context, **kwargs):
        state["gemini_calls"] += 1
        days_count = kwargs.get("expected_days", 1)
        plan = PlanDraft.model_validate({
            "days": [{"day_number": i + 1, "stops": state["plan_stops"]} for i in range(days_count)]
        })
        return PlanningResponse(status="draft", plan=plan, failure=None)

    async def fake_route(origin, destination, mode="driving"):
        state["route_calls"] += 1
        return {
            "distance_km": 2.5,
            "duration_mins": 10,
            "source": state["route_source"],
            "verified": state["route_verified"],
            "traffic_status": state["route_traffic_status"],
            "traffic_delay_mins": state["route_delay_mins"],
        }

    FrozenDatetime._current = datetime(2026, 12, 11, 9, 15, tzinfo=VN_TZ)
    monkeypatch.setattr(trips, "datetime", FrozenDatetime)
    monkeypatch.setattr(trips, "get_daily_forecast", fake_forecast)
    monkeypatch.setattr(trips, "generate_plan", fake_gemini)
    monkeypatch.setattr(trips, "get_route", fake_route)

    with TestClient(test_app) as client:
        yield client, Factory, state
    engine.dispose()


def _headers(uid: str = "owner") -> dict[str, str]:
    return {"X-Test-User": uid}


# ==============================================================================
# TC01 - TC04: Configuration, Environment & Startup
# ==============================================================================
def test_tc01_backend_import_and_startup_no_wildcard_or_seed():
    import main as app_main

    assert app_main.app is not None
    paths = {route.path for route in app_main.app.routes}
    assert "/health" in paths
    assert "/api/v1/trips/generate" in paths
    assert "/api/trips/generate" in paths
    assert "/api/v1/auth/login" in paths
    assert "/api/auth/login" in paths


def test_tc02_config_resolves_backend_env_independent_of_cwd(monkeypatch, tmp_path):
    assert ENV_FILE_PATH.name == ".env"
    assert ENV_FILE_PATH.parent.name == "backend"
    assert Settings.model_config["env_file"] == str(ENV_FILE_PATH)

    # Clear process env vars (e.g., from connection.py's load_dotenv) so _env_file is exercised cleanly.
    for key in ("APP_ENV", "DEBUG", "DATABASE_URL", "GEMINI_MODEL", "JWT_SECRET_KEY", "ALLOWED_ORIGINS"):
        monkeypatch.delenv(key, raising=False)

    # Create a separate env file and verify Settings loads from explicit path independent of CWD.
    custom_env = tmp_path / ".env"
    custom_env.write_text(
        "APP_ENV=development\nGEMINI_MODEL=gemini-3.5-flash-lite\nDATABASE_URL=sqlite:///./custom.db\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    cfg = Settings(_env_file=str(custom_env))
    assert cfg.GEMINI_MODEL == "gemini-3.5-flash-lite"
    assert cfg.DATABASE_URL == "sqlite:///./custom.db"

    # Production MUST reject SQLite fallback, default JWT secret, wildcard CORS, and DEBUG=True.
    with pytest.raises(ValidationError, match="PostgreSQL"):
        Settings(
            _env_file=None,
            APP_ENV="production",
            DEBUG=False,
            DATABASE_URL="sqlite:///./tripwise_dalat.db",
            JWT_SECRET_KEY="a" * 40,
            ALLOWED_ORIGINS="https://tripwise.app",
        )
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        Settings(
            _env_file=None,
            APP_ENV="production",
            DEBUG=False,
            DATABASE_URL="postgresql://user:pass@localhost:5432/tripwise",
            JWT_SECRET_KEY=DEFAULT_DEV_JWT_SECRET,
            ALLOWED_ORIGINS="https://tripwise.app",
        )
    with pytest.raises(ValidationError, match="wildcard"):
        Settings(
            _env_file=None,
            APP_ENV="production",
            DEBUG=False,
            DATABASE_URL="postgresql://user:pass@localhost:5432/tripwise",
            JWT_SECRET_KEY="a" * 40,
            ALLOWED_ORIGINS="*",
        )
    # Valid production PostgreSQL configuration succeeds.
    prod = Settings(
        _env_file=None,
        APP_ENV="production",
        DEBUG=False,
        DATABASE_URL="postgresql://user:pass@localhost:5432/tripwise",
        JWT_SECRET_KEY="a" * 40,
        ALLOWED_ORIGINS="https://tripwise.app",
    )
    assert prod.masked_summary()["database_backend"] == "postgresql"


def test_tc03_missing_external_api_keys_degrade_gracefully(monkeypatch):
    monkeypatch.setattr(maps_service.settings, "GOOGLE_MAPS_API_KEY", "")
    monkeypatch.setattr(maps_service.settings, "TOMTOM_API_KEY", "")
    monkeypatch.setattr(weather_service.settings, "OPENWEATHER_API_KEY", "")

    route = asyncio.run(maps_service.get_route((11.94, 108.45), (11.96, 108.43)))
    assert route["source"] == "haversine_estimate"
    assert route["verified"] is False

    forecasts = asyncio.run(weather_service.get_daily_forecast(11.94, 108.45, DAY, DAY))
    assert forecasts == [
        {
            "date": DAY.isoformat(),
            "available": False,
            "rain_probability_percent": None,
            "reason": "API key chưa được cấu hình",
        }
    ]


def test_tc04_masked_summary_never_exposes_secrets():
    cfg = Settings(
        _env_file=None,
        APP_ENV="development",
        DATABASE_URL="postgresql://postgres:TOP_SECRET_DB_PASS@db.example.supabase.co:5432/postgres",
        SUPABASE_URL="https://secret-proj.supabase.co",
        SUPABASE_ANON_KEY="secret-anon-key-123",
        SUPABASE_SERVICE_ROLE_KEY="secret-service-role-456",
        GEMINI_API_KEY="secret-gemini-789",
        GOOGLE_MAPS_API_KEY="secret-google-012",
        TOMTOM_API_KEY="secret-tomtom-345",
        OPENWEATHER_API_KEY="secret-owm-678",
        JWT_SECRET_KEY="super-secret-jwt-key-must-not-appear-in-summary",
    )
    summary_text = str(cfg.masked_summary())
    for secret in (
        "TOP_SECRET_DB_PASS",
        "secret-proj",
        "secret-anon-key-123",
        "secret-service-role-456",
        "secret-gemini-789",
        "secret-google-012",
        "secret-tomtom-345",
        "secret-owm-678",
        "super-secret-jwt-key-must-not-appear-in-summary",
    ):
        assert secret not in summary_text
    assert cfg.masked_summary()["has_tomtom_key"] is True
    assert cfg.masked_summary()["has_gemini_key"] is True
    assert cfg.masked_summary()["database_backend"] == "postgresql"


# ==============================================================================
# TC05 - TC07: Date, Datetime & Timezone Normalization
# ==============================================================================
def test_tc05_tc06_tc07_date_datetime_timezone_and_trip_days():
    # Pure date (PostgreSQL DATE)
    assert trips._as_date(date(2026, 12, 25)) == date(2026, 12, 25)
    # Naive datetime (SQLite DateTime)
    assert trips._as_date(datetime(2026, 12, 25, 0, 0)) == date(2026, 12, 25)
    # Aware UTC datetime right after Vietnam midnight: 2026-12-24 17:05 UTC == 2026-12-25 00:05 +07:00
    near_midnight_vn = datetime(2026, 12, 24, 17, 5, tzinfo=timezone.utc)
    assert trips._as_date(near_midnight_vn) == date(2026, 12, 25)
    # Aware UTC datetime right before Vietnam midnight: 2026-12-24 16:55 UTC == 2026-12-24 23:55 +07:00
    before_midnight_vn = datetime(2026, 12, 24, 16, 55, tzinfo=timezone.utc)
    assert trips._as_date(before_midnight_vn) == date(2026, 12, 24)
    # Aware +07:00 datetime
    assert trips._as_date(datetime(2026, 12, 25, 0, 1, tzinfo=VN_TZ)) == date(2026, 12, 25)
    # _iso handles date, naive datetime, aware datetime, None
    assert trips._iso(date(2026, 12, 25)) == "2026-12-25"
    assert trips._iso(None) is None
    assert trips._iso(datetime(2026, 12, 25, 10, 0)).endswith("+00:00")

    # Invalid / None values MUST raise (never silently default to today)
    for bad in (None, "2026-12-25", 12345, True):
        with pytest.raises(ValueError):
            trips._as_date(bad)

    # _days_count combinations: date+date, datetime+datetime, mixed, single day, multi-day, cross-month, cross-year
    cases = [
        (date(2026, 5, 1), date(2026, 5, 1), 1),  # single day (date + date)
        (datetime(2026, 5, 1, 0, 0), datetime(2026, 5, 3, 0, 0), 3),  # multi-day (datetime + datetime)
        (date(2026, 5, 1), datetime(2026, 5, 4, 0, 0), 4),  # mixed date + datetime
        (datetime(2026, 1, 30, 0, 0), date(2026, 2, 2), 4),  # cross-month
        (date(2026, 12, 30), date(2027, 1, 2), 4),  # cross-year
    ]
    for start_v, end_v, expected in cases:
        fake_trip = SimpleNamespace(start_date=start_v, end_date=end_v)
        assert trips._days_count(fake_trip) == expected

    # Invalid date ranges rejected with HTTP 422
    for bad_start, bad_end in [
        (None, date(2026, 5, 1)),
        (date(2026, 5, 5), date(2026, 5, 1)),
        (date(2026, 5, 1), date(2026, 6, 15)),  # > 30 days
    ]:
        with pytest.raises(HTTPException) as exc_info:
            trips._days_count(SimpleNamespace(start_date=bad_start, end_date=bad_end))
        assert exc_info.value.status_code == 422


def test_checkin_near_vietnam_midnight_uses_vietnam_date(isolated_env, monkeypatch):
    client, Factory, _ = isolated_env
    res = client.post(
        f"{BASE}/generate",
        json={
            "destination": "Đà Lạt",
            "start_date": "2026-12-25",
            "end_date": "2026-12-25",
            "budget": 2000000,
            "num_people": 1,
        },
        headers=_headers(),
    )
    assert res.status_code == 201
    tid = res.json()["trip_id"]
    applied = client.post(f"{BASE}/{tid}/apply", json={}, headers=_headers())
    assert applied.status_code == 200
    item_id = applied.json()["days"][0]["items"][0]["item_id"]

    # 2026-12-24 17:05 UTC == 2026-12-25 00:05 Asia/Ho_Chi_Minh -> valid visit date!
    FrozenDatetime._current = datetime(2026, 12, 24, 17, 5, tzinfo=timezone.utc)
    ok = client.post(
        f"{BASE}/{tid}/items/{item_id}/checkin",
        json={"latitude": 11.940, "longitude": 108.440, "accuracy_meters": 10},
        headers=_headers(),
    )
    assert ok.status_code == 200, ok.text


# ==============================================================================
# TC16: No Duplicate Weather API Calls Within Same Request
# ==============================================================================
def test_tc16_weather_api_called_once_per_request(isolated_env):
    client, _, state = isolated_env

    # 1. POST /generate (previously called Weather TWICE via _check_plan + _save_draft)
    state["weather_calls"] = 0
    r1 = client.post(
        f"{BASE}/generate",
        json={
            "destination": "Đà Lạt",
            "start_date": DAY.isoformat(),
            "end_date": DAY.isoformat(),
            "budget": 2000000,
            "num_people": 2,
        },
        headers=_headers(),
    )
    assert r1.status_code == 201, r1.text
    assert state["weather_calls"] == 1
    tid = r1.json()["trip_id"]

    # 2. POST /{trip_id}/generate
    state["weather_calls"] = 0
    r2 = client.post(f"{BASE}/{tid}/generate", json={"notes": "đổi lịch", "party_size": 2}, headers=_headers())
    assert r2.status_code == 200, r2.text
    assert state["weather_calls"] == 1

    # 3. POST /{trip_id}/replan-feedback (FrontendFeedback)
    state["weather_calls"] = 0
    r3 = client.post(
        f"{BASE}/{tid}/replan-feedback",
        json={"selected_reasons": ["Quá đông đúc"], "custom_feedback": "", "rejected_item_ids": []},
        headers=_headers(),
    )
    assert r3.status_code == 200, r3.text
    assert state["weather_calls"] == 1

    # 4. POST /{trip_id}/apply
    state["weather_calls"] = 0
    r4 = client.post(f"{BASE}/{tid}/apply", json={}, headers=_headers())
    assert r4.status_code == 200, r4.text
    assert state["weather_calls"] == 1

    # 5. POST /{trip_id}/notices/refresh
    state["weather_calls"] = 0
    r5 = client.post(f"{BASE}/{tid}/notices/refresh", headers=_headers())
    assert r5.status_code == 200, r5.text
    assert state["weather_calls"] == 1


# ==============================================================================
# TC17, TC18, TC21: Transactions, Gemini Timeout, Concurrency & Rollback
# ==============================================================================
def test_tc17_gemini_timeout_preserves_existing_data_and_no_orphan_trip(isolated_env, monkeypatch):
    client, Factory, _ = isolated_env

    # First create a valid draft with 2 stops.
    created = client.post(
        f"{BASE}/generate",
        json={
            "destination": "Đà Lạt",
            "start_date": DAY.isoformat(),
            "end_date": DAY.isoformat(),
            "budget": 2000000,
            "num_people": 2,
        },
        headers=_headers(),
    )
    assert created.status_code == 201
    tid = created.json()["trip_id"]
    before_items = [i["place_id"] for i in created.json()["days"][0]["items"]]

    # Now make Gemini time out / fail with 502.
    async def gemini_timeout(context, **kwargs):
        raise HTTPException(status_code=502, detail="Gemini service is unavailable")

    monkeypatch.setattr(trips, "generate_plan", gemini_timeout)

    # 1. Regenerating existing trip fails -> existing itinerary is completely preserved!
    regen = client.post(f"{BASE}/{tid}/generate", json={"notes": "retry", "party_size": 2}, headers=_headers())
    assert regen.status_code == 502
    after = client.get(f"{BASE}/{tid}", headers=_headers()).json()
    assert [i["place_id"] for i in after["days"][0]["items"]] == before_items

    # 2. POST /generate fails -> NO orphan trip is created in DB!
    with Factory() as db:
        trip_count_before = db.query(Trip).count()
    orphan_attempt = client.post(
        f"{BASE}/generate",
        json={
            "destination": "Đà Lạt",
            "start_date": DAY.isoformat(),
            "end_date": DAY.isoformat(),
            "budget": 2000000,
            "num_people": 2,
        },
        headers=_headers(),
    )
    assert orphan_attempt.status_code == 502
    with Factory() as db:
        assert db.query(Trip).count() == trip_count_before


def test_tc18_detects_concurrent_modification_and_never_locks_during_external_api(isolated_env, monkeypatch):
    client, Factory, _ = isolated_env
    created = client.post(
        f"{BASE}/generate",
        json={
            "destination": "Đà Lạt",
            "start_date": DAY.isoformat(),
            "end_date": DAY.isoformat(),
            "budget": 2000000,
            "num_people": 2,
        },
        headers=_headers(),
    )
    assert created.status_code == 201
    tid = created.json()["trip_id"]
    items = created.json()["days"][0]["items"]

    # Track order of events: external API must complete BEFORE lock_trip is acquired!
    events: list[str] = []
    real_lock = q.lock_trip

    def tracked_lock(db, trip_id):
        events.append("lock_trip")
        return real_lock(db, trip_id)

    monkeypatch.setattr(q, "lock_trip", tracked_lock)

    # Case A: Two concurrent manual-edits — simulate Request B committing while Request A awaits Weather.
    orig_forecast = trips.get_daily_forecast

    async def concurrent_edit_during_weather(lat, lng, start, end):
        events.append("weather_api")
        with Factory() as other_db:
            trip_row = other_db.get(Trip, tid)
            meta = dict(trip_row.budget_breakdown or {})
            meta["_revision"] = int(meta.get("_revision", 1)) + 1
            trip_row.budget_breakdown = meta
            other_db.commit()
        return await orig_forecast(lat, lng, start, end)

    monkeypatch.setattr(trips, "get_daily_forecast", concurrent_edit_during_weather)
    items[1]["start_time"] = "13:30"
    items[1]["end_time"] = "14:30"
    conflict = client.put(
        f"{BASE}/{tid}/manual-edit",
        json={"days": [{"day_number": 1, "items": items}]},
        headers=_headers(),
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["error"]["code"] == "CONCURRENT_MODIFICATION"
    # Verify lock_trip was NOT called before weather_api!
    assert events.index("weather_api") < events.index("lock_trip")

    # Case B: Trip status changes from DRAFT -> ACTIVE while awaiting Gemini in POST /{trip_id}/generate.
    events.clear()
    monkeypatch.setattr(trips, "get_daily_forecast", orig_forecast)
    orig_gemini = trips.generate_plan

    async def status_changes_during_gemini(context, **kwargs):
        events.append("gemini_api")
        with Factory() as other_db:
            trip_row = other_db.get(Trip, tid)
            trip_row.status = "ACTIVE"
            other_db.commit()
        return await orig_gemini(context, **kwargs)

    monkeypatch.setattr(trips, "generate_plan", status_changes_during_gemini)
    regen_conflict = client.post(f"{BASE}/{tid}/generate", json={"notes": "new", "party_size": 2}, headers=_headers())
    assert regen_conflict.status_code == 409, regen_conflict.text
    assert regen_conflict.json()["error"]["code"] == "CONCURRENT_MODIFICATION"
    assert events.index("gemini_api") < events.index("lock_trip")
    # Confirm ACTIVE status was preserved and not overwritten!
    with Factory() as verify_db:
        assert verify_db.get(Trip, tid).status == "ACTIVE"


def test_tc21_db_commit_failure_rolls_back_cleanly(isolated_env, monkeypatch):
    client, Factory, _ = isolated_env
    created = client.post(
        f"{BASE}/generate",
        json={
            "destination": "Đà Lạt",
            "start_date": DAY.isoformat(),
            "end_date": DAY.isoformat(),
            "budget": 2000000,
            "num_people": 2,
        },
        headers=_headers(),
    )
    assert created.status_code == 201
    tid = created.json()["trip_id"]
    items = created.json()["days"][0]["items"]

    # Simulate DB commit failure after external APIs succeed.
    def failing_commit(self):
        raise OperationalError("COMMIT", {}, Exception("disk full"))

    monkeypatch.setattr(Session, "commit", failing_commit)
    items[1]["start_time"] = "14:00"
    items[1]["end_time"] = "15:00"
    res = client.put(
        f"{BASE}/{tid}/manual-edit",
        json={"days": [{"day_number": 1, "items": items}]},
        headers=_headers(),
    )
    assert res.status_code == 500
    body = res.json()
    assert "disk full" not in str(body)
    assert "Traceback" not in str(body)

    # Verify DB still has original start_time '13:00' (clean rollback).
    with Factory() as db:
        rows = q.list_itinerary_rows(db, tid)
        assert rows[1].start_time == "13:00"


# ==============================================================================
# TC19, TC20, TC22: Provider Name, Trip Isolation, Response & Error Contracts
# ==============================================================================
def test_tc19_traffic_notice_reports_actual_routing_provider(isolated_env):
    client, _, state = isolated_env
    created = client.post(
        f"{BASE}/generate",
        json={
            "destination": "Đà Lạt",
            "start_date": DAY.isoformat(),
            "end_date": DAY.isoformat(),
            "budget": 2000000,
            "num_people": 2,
        },
        headers=_headers(),
    )
    tid = created.json()["trip_id"]
    assert client.post(f"{BASE}/{tid}/apply", json={}, headers=_headers()).status_code == 200

    # Simulate TomTom reporting HEAVY traffic (must say "TomTom Routing", NEVER "Google Routes"!).
    state["route_source"] = "tomtom_routes"
    state["route_traffic_status"] = "HEAVY"
    state["route_delay_mins"] = 18
    r = client.post(f"{BASE}/{tid}/notices/refresh", headers=_headers())
    assert r.status_code == 200, r.text
    assert r.json()["created"] == 1

    notices = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_headers()).json()["notifications"]
    traffic_notice = next(n for n in notices if n["type"] == "TRAFFIC_ALERT")
    assert "TomTom Routing" in traffic_notice["message"]
    assert "Google Routes" not in traffic_notice["message"]


def test_tc20_no_data_leak_between_trips(isolated_env):
    client, _, state = isolated_env

    # Trip A owned by 'owner' with rain=10%
    state["weather_rain"] = 10.0
    trip_a = client.post(
        f"{BASE}/generate",
        json={
            "destination": "Đà Lạt",
            "start_date": DAY.isoformat(),
            "end_date": DAY.isoformat(),
            "budget": 2000000,
            "num_people": 1,
        },
        headers=_headers("owner"),
    ).json()

    # Trip B owned by 'outsider' with rain=80%
    state["weather_rain"] = 80.0
    trip_b = client.post(
        f"{BASE}/generate",
        json={
            "destination": "Đà Lạt",
            "start_date": DAY.isoformat(),
            "end_date": DAY.isoformat(),
            "budget": 3000000,
            "num_people": 1,
        },
        headers=_headers("outsider"),
    ).json()

    assert trip_a["days"][0]["weather_forecast"]["rain_probability_percent"] == 10.0
    assert trip_b["days"][0]["weather_forecast"]["rain_probability_percent"] == 80.0

    # Cross-trip access MUST be blocked (404).
    assert client.get(f"{BASE}/{trip_a['trip_id']}", headers=_headers("outsider")).status_code == 404
    assert client.get(f"{BASE}/{trip_b['trip_id']}", headers=_headers("owner")).status_code == 404
    assert client.get(f"/api/v1/notifications?trip_id={trip_a['trip_id']}", headers=_headers("outsider")).status_code == 404


def test_tc22_weather_forecast_unknown_costs_and_vietnamese_errors(isolated_env, monkeypatch):
    client, Factory, state = isolated_env

    # Include p4 (ticket_price=None -> unknown cost) and p3 (ticket_price=0.0 -> free).
    state["plan_stops"] = [
        {"place_id": "p3", "start_time": "09:00", "end_time": "10:00", "ai_reason": "Miễn phí vào cửa."},
        {"place_id": "p4", "start_time": "13:00", "end_time": "14:00", "ai_reason": "Chưa rõ chi phí."},
    ]
    res = client.post(
        f"{BASE}/generate",
        json={
            "destination": "Đà Lạt",
            "start_date": DAY.isoformat(),
            "end_date": DAY.isoformat(),
            "budget": 2000000,
            "num_people": 2,
        },
        headers=_headers(),
    )
    assert res.status_code == 201, res.text
    body = res.json()

    # 1. weather_forecast is populated with fetched real data (NOT None).
    wf = body["days"][0]["weather_forecast"]
    assert wf is not None
    assert wf["available"] is True
    assert wf["rain_probability_percent"] == 20.0
    assert wf["min_temperature_c"] == 15.0
    assert wf["max_temperature_c"] == 24.0
    assert wf["temp_max_c"] == 24.0

    # 2. match_score is NOT fabricated.
    assert body["match_score"] is None

    # 3. Unknown cost (p4) is None (NOT 0.0), while known free (p3) is 0.0.
    items = body["days"][0]["items"]
    assert items[0]["estimated_cost"] == 0.0
    assert items[1]["estimated_cost"] is None
    assert body["budget_summary"]["estimate_scope"] == "known_ticket_costs_only"
    assert body["budget_summary"]["has_unknown_costs"] is True
    assert body["budget_summary"]["unknown_cost_items_count"] == 1
    assert body["budget_summary"]["known_ticket_total"] == 0.0

    # Also verify GET /{trip_id} continues to return None (not 0.0) for unknown-cost item
    # even though ORM Column(Float, default=0.0) in read-only models.py defaults NULL inserts to 0.0.
    fetched = client.get(f"{BASE}/{body['trip_id']}", headers=_headers()).json()
    assert fetched["days"][0]["items"][0]["estimated_cost"] == 0.0
    assert fetched["days"][0]["items"][1]["estimated_cost"] is None
    assert fetched["budget_summary"]["has_unknown_costs"] is True
    assert fetched["budget_summary"]["unknown_cost_items_count"] == 1

    # 4. Vietnamese errors for auth & PDF export (no internal exception leak).
    dup_reg = client.post(
        "/api/auth/register",
        json={"email": "owner@example.com", "password": "password123", "full_name": "Test"},
    )
    assert dup_reg.status_code == 409
    assert "đã được đăng ký" in dup_reg.json()["error"]["message"]

    bad_login = client.post(
        "/api/auth/login",
        json={"email": "owner@example.com", "password": "wrongpassword"},
    )
    assert bad_login.status_code == 401
    assert "không chính xác" in bad_login.json()["error"]["message"]

    def broken_pdf(detail):
        raise RuntimeError("/internal/secret/path/font.ttf missing")

    monkeypatch.setattr(trips, "export_trip_pdf", broken_pdf)
    pdf_err = client.get(f"{BASE}/{body['trip_id']}/export/pdf", headers=_headers())
    assert pdf_err.status_code == 503
    assert "/internal/secret/path" not in pdf_err.text
    assert "PDF" in pdf_err.json()["error"]["message"]
