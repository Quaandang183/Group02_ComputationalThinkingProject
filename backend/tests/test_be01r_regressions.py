"""BE-01-R Comprehensive Regression Tests (R01 - R10).

Isolated in-memory SQLite + mocked external providers (zero live network or Supabase calls).
Note: PostgreSQL MVCC row-level locking is not tested here because SQLite lacks row-level
SELECT ... FOR UPDATE contention; tests verify application-level OCC, transaction boundaries,
and rollback integrity.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import main as app_main
from app.api import auth_routes, culture_routes
from app.api import trip_routes as trips
from app.api.dependencies import get_current_user
from app.core.security import create_access_token
from app.database import queries as q
from app.database.connection import Base, get_db
from app.database.models import ActivityCheckin, Itinerary, Notification, Place, Trip, TripMember, User
from app.modules.planning.prompts import PlanDraft, PlanningResponse
from app.modules.tool_usage import maps_service, weather_service

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
DAY = date(2026, 12, 11)
BASE = "/api/v1/trips"


class FrozenClock(datetime):
    current = datetime(2026, 12, 11, 8, 55, tzinfo=VN_TZ)

    @classmethod
    def now(cls, tz=None):
        return cls.current.astimezone(tz) if tz else cls.current.replace(tzinfo=None)


@pytest.fixture
def env(monkeypatch):
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _fk(conn, _):
        conn.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    Factory = sessionmaker(bind=engine, autoflush=False)

    with Factory() as db:
        users = [
            User(id="owner", email="owner@example.com", full_name="Minh Quân", hashed_password="not-a-real-password"),
            User(id="member1", email="member1@example.com", full_name="Lan Anh", hashed_password="not-a-real-password"),
            User(id="member2", email="member2@example.com", full_name="Hoàng Nam", hashed_password="not-a-real-password"),
            User(id="outsider", email="outsider@example.com", full_name="Người Lạ", hashed_password="not-a-real-password"),
        ]
        places = [
            Place(id="p1", name="Quảng trường Lâm Viên", city="Đà Lạt", category="Văn hóa bản địa", address="Đà Lạt", latitude=11.940, longitude=108.440, open_time="08:00", close_time="20:30", ticket_price=0.0, is_indoor=True, verification_status="verified", rating_score=4.6),
            Place(id="p2", name="Vườn hoa Đà Lạt", city="Đà Lạt", category="Thiên nhiên", address="Đà Lạt", latitude=11.941, longitude=108.441, open_time="08:00", close_time="20:30", ticket_price=100000.0, is_indoor=False, verification_status="verified", rating_score=4.5),
            Place(id="p3", name="Bảo tàng Lâm Đồng", city="Đà Lạt", category="Văn hóa bản địa", address="Đà Lạt", latitude=11.942, longitude=108.442, open_time="08:00", close_time="20:30", ticket_price=50000.0, is_indoor=True, verification_status="verified", rating_score=4.8),
            Place(id="p4", name="Cà phê Sương Mai", city="Đà Lạt", category="Cà phê", address="Đà Lạt", latitude=11.943, longitude=108.443, open_time="08:00", close_time="20:30", ticket_price=None, is_indoor=True, verification_status="verified", rating_score=4.7),
        ]
        db.add_all(users + places)
        db.commit()

    test_app = FastAPI()
    test_app.add_exception_handler(HTTPException, app_main.structured_http_error)
    test_app.add_exception_handler(RequestValidationError, app_main.structured_validation_error)
    test_app.include_router(auth_routes.router, prefix="/api/v1/auth")
    test_app.include_router(trips.router, prefix=BASE)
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

    monkeypatch.setattr(maps_service.settings, "GOOGLE_MAPS_API_KEY", "")
    monkeypatch.setattr(maps_service.settings, "TOMTOM_API_KEY", "")
    monkeypatch.setattr(weather_service.settings, "OPENWEATHER_API_KEY", "")

    state = {
        "rain": 10.0,
        "route_verified": True,
        "route_calls": 0,
        "stops": [
            {"place_id": "p1", "start_time": "09:00", "end_time": "10:00", "ai_reason": "Điểm đầu tiên."},
            {"place_id": "p2", "start_time": "13:00", "end_time": "14:00", "ai_reason": "Điểm ngoài trời."},
        ],
    }

    async def fake_forecast(lat, lng, start, end):
        return [
            {
                "date": (start + timedelta(days=i)).isoformat(),
                "available": True,
                "rain_probability_percent": state["rain"],
                "min_temperature_c": 16.0,
                "max_temperature_c": 24.0,
                "summary": "mưa lớn" if state["rain"] >= 70 else "nắng nhẹ",
            }
            for i in range((end - start).days + 1)
        ]

    async def fake_route(origin, destination, mode="driving"):
        state["route_calls"] += 1
        if not state["route_verified"]:
            return {
                "distance_km": 1.5,
                "duration_mins": 6,
                "source": "haversine_estimate",
                "verified": False,
                "traffic_status": "UNKNOWN",
                "traffic_delay_mins": None,
            }
        return {
            "distance_km": 1.5,
            "duration_mins": 6,
            "source": "tomtom_routes",
            "verified": True,
            "traffic_status": "NORMAL",
            "traffic_delay_mins": 0,
        }

    async def fake_gemini(context, **kwargs):
        days = kwargs.get("expected_days", 1)
        plan = PlanDraft.model_validate({
            "days": [{"day_number": i + 1, "stops": state["stops"]} for i in range(days)]
        })
        return PlanningResponse(status="draft", plan=plan, failure=None)

    FrozenClock.current = datetime(2026, 12, 11, 8, 55, tzinfo=VN_TZ)
    monkeypatch.setattr(trips, "datetime", FrozenClock)
    monkeypatch.setattr(trips, "get_daily_forecast", fake_forecast)
    monkeypatch.setattr(trips, "get_route", fake_route)
    monkeypatch.setattr(trips, "generate_plan", fake_gemini)

    with TestClient(test_app) as client:
        yield client, Factory, state
    engine.dispose()


def _h(uid: str = "owner") -> dict[str, str]:
    return {"X-Test-User": uid}


def _make_trip(client, *, budget: int = 2000000, num_people: int = 1, active: bool = True) -> dict:
    r = client.post(
        f"{BASE}/generate",
        json={
            "destination": "Đà Lạt",
            "start_date": DAY.isoformat(),
            "end_date": DAY.isoformat(),
            "budget": budget,
            "num_people": num_people,
            "travel_style": ["Văn hóa"],
            "preferences": ["Yên tĩnh"],
            "notes": "Ghi chú gốc",
        },
        headers=_h("owner"),
    )
    assert r.status_code == 201, r.text
    trip = r.json()
    if active:
        a = client.post(f"{BASE}/{trip['trip_id']}/apply", json={}, headers=_h("owner"))
        assert a.status_code == 200, a.text
        trip = a.json()
    return trip


def _join(client, trip_id: str, uid: str) -> dict:
    inv = client.post(f"{BASE}/{trip_id}/invite", json={}, headers=_h("owner"))
    assert inv.status_code == 200, inv.text
    code = inv.json()["invite_code"]
    r = client.post(f"{BASE}/join/{code}", json={}, headers=_h(uid))
    assert r.status_code == 200, r.text
    return r.json()


# ==============================================================================
# R01: SMART NOTICE RECOVERY
# ==============================================================================
def test_r01_smart_notice_recovery_preserves_id_and_per_user_read(env, monkeypatch):
    client, _, state = env
    trip = _make_trip(client, active=True)
    tid = trip["trip_id"]
    _join(client, tid, "member1")

    # Track lock order: external calls must occur BEFORE lock_trip!
    events: list[str] = []
    real_lock = q.lock_trip
    orig_forecast = trips.get_daily_forecast

    def tracked_lock(db, trip_id):
        events.append("lock_trip")
        return real_lock(db, trip_id)

    async def tracked_forecast(lat, lng, start, end):
        events.append("weather")
        return await orig_forecast(lat, lng, start, end)

    monkeypatch.setattr(q, "lock_trip", tracked_lock)
    monkeypatch.setattr(trips, "get_daily_forecast", tracked_forecast)

    # 1. Rain 90% + Maps unavailable (verified=False) -> notice created with action_required=False
    state["rain"] = 90.0
    state["route_verified"] = False
    r1 = client.post(f"{BASE}/{tid}/notices/refresh", headers=_h("owner"))
    assert r1.status_code == 200, r1.text
    assert r1.json()["created"] == 2
    assert r1.json()["updated"] == 0
    assert events.index("weather") < events.index("lock_trip")

    owner_n1 = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_h("owner")).json()["notifications"]
    member_n1 = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_h("member1")).json()["notifications"]
    assert len(owner_n1) == 1 and len(member_n1) == 1
    assert owner_n1[0]["action_required"] is False
    assert owner_n1[0]["conflict_payload"]["verified"] is False
    owner_nid = owner_n1[0]["notification_id"]
    member_nid = member_n1[0]["notification_id"]

    # Owner marks as read, member1 keeps unread
    assert client.patch(f"/api/v1/notifications/{owner_nid}/read", headers=_h("owner")).status_code == 200

    # 2. Maps recovers (verified=True) -> refresh updates existing notifications IN-PLACE!
    state["route_verified"] = True
    r2 = client.post(f"{BASE}/{tid}/notices/refresh", headers=_h("owner"))
    assert r2.status_code == 200, r2.text
    assert r2.json()["created"] == 0
    assert r2.json()["updated"] == 2

    owner_n2 = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_h("owner")).json()["notifications"]
    member_n2 = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_h("member1")).json()["notifications"]
    # Zero duplicates, same notification_id, per-user is_read preserved!
    assert len(owner_n2) == 1 and len(member_n2) == 1
    assert owner_n2[0]["notification_id"] == owner_nid
    assert member_n2[0]["notification_id"] == member_nid
    assert owner_n2[0]["is_read"] is True
    assert member_n2[0]["is_read"] is False
    assert owner_n2[0]["action_required"] is True
    assert owner_n2[0]["conflict_payload"]["verified"] is True
    assert owner_n2[0]["conflict_payload"]["suggested_place"]["place_id"] == "p3"

    # 3. Multiple subsequent refreshes are idempotent (created=0, updated=0).
    r3 = client.post(f"{BASE}/{tid}/notices/refresh", headers=_h("owner"))
    assert r3.status_code == 200
    assert r3.json()["created"] == 0
    assert r3.json()["updated"] == 0


def test_r01_dismissed_and_resolved_notices_never_reactivated(env):
    client, _, state = env
    trip = _make_trip(client, active=True)
    tid = trip["trip_id"]
    _join(client, tid, "member1")

    # Create unverified notices while Maps is down.
    state["rain"] = 90.0
    state["route_verified"] = False
    assert client.post(f"{BASE}/{tid}/notices/refresh", headers=_h("owner")).json()["created"] == 2

    owner_n = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_h("owner")).json()["notifications"][0]
    # Owner dismisses their notice.
    dismiss = client.post(
        f"{BASE}/{tid}/resolve-conflict",
        json={"notification_id": int(owner_n["notification_id"]), "accept_alternative": False},
        headers=_h("owner"),
    )
    assert dismiss.status_code == 200, dismiss.text

    # Maps recovers -> owner's dismissed notice MUST NOT be reactivated, while member1's gets upgraded!
    state["route_verified"] = True
    rec = client.post(f"{BASE}/{tid}/notices/refresh", headers=_h("owner"))
    assert rec.status_code == 200
    assert rec.json()["created"] == 0
    assert rec.json()["updated"] == 1

    owner_after = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_h("owner")).json()["notifications"][0]
    member_after = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_h("member1")).json()["notifications"][0]
    assert owner_after["resolved"] is True
    assert owner_after["action_required"] is False
    assert member_after["action_required"] is True

    # Member1 accepts/resolves -> refreshing again does NOT reactivate or duplicate!
    res = client.post(
        f"{BASE}/{tid}/resolve-conflict",
        json={
            "notification_id": int(member_after["notification_id"]),
            "item_id": member_after["conflict_payload"]["item_id"],
            "accept_alternative": True,
        },
        headers=_h("member1"),
    )
    assert res.status_code == 200, res.text
    r_again = client.post(f"{BASE}/{tid}/notices/refresh", headers=_h("member1"))
    assert r_again.status_code == 200
    assert r_again.json()["created"] == 0
    assert r_again.json()["updated"] == 0


def test_r01_stale_itinerary_and_concurrent_refresh_do_not_corrupt_or_duplicate(env, monkeypatch):
    client, Factory, state = env
    trip = _make_trip(client, active=True)
    tid = trip["trip_id"]
    state["rain"] = 90.0
    state["route_verified"] = True

    # Case A: Itinerary changes while refresh is awaiting Weather -> zero stale notices written!
    orig_forecast = trips.get_daily_forecast

    async def edit_itinerary_during_refresh(lat, lng, start, end):
        with Factory() as db:
            t = db.get(Trip, tid)
            meta = dict(t.budget_breakdown or {})
            meta["_revision"] = int(meta.get("_revision", 1)) + 1
            t.budget_breakdown = meta
            db.commit()
        return await orig_forecast(lat, lng, start, end)

    monkeypatch.setattr(trips, "get_daily_forecast", edit_itinerary_during_refresh)
    r_stale = client.post(f"{BASE}/{tid}/notices/refresh", headers=_h("owner"))
    assert r_stale.status_code == 200
    assert r_stale.json()["created"] == 0
    assert client.get(f"/api/v1/notifications?trip_id={tid}", headers=_h("owner")).json()["notifications"] == []

    # Case B: Concurrent refresh inserts same notice while awaiting Weather -> zero duplicate rows!
    with Factory() as db:
        item_p2 = db.query(Itinerary).filter(Itinerary.trip_id == tid, Itinerary.place_id == "p2").first()
        item_p2_id = item_p2.id
        start_t, end_t = item_p2.start_time, item_p2.end_time

    async def concurrent_notice_insert(lat, lng, start, end):
        with Factory() as db:
            db.add(
                Notification(
                    trip_id=tid,
                    user_id="owner",
                    type="WEATHER",
                    title="Cảnh báo mưa",
                    message="Inserted concurrently",
                    action_payload={
                        "item_id": item_p2_id,
                        "affected_place_id": "p2",
                        "trigger": "rain",
                        "suggested_place_id": "p3",
                        "verified": True,
                        "resolved": False,
                        "start_time": start_t,
                        "end_time": end_t,
                    },
                    is_read=False,
                )
            )
            db.commit()
        return await orig_forecast(lat, lng, start, end)

    monkeypatch.setattr(trips, "get_daily_forecast", concurrent_notice_insert)
    r_conc = client.post(f"{BASE}/{tid}/notices/refresh", headers=_h("owner"))
    assert r_conc.status_code == 200
    assert r_conc.json()["created"] == 0
    with Factory() as db:
        assert db.query(Notification).filter(Notification.trip_id == tid, Notification.user_id == "owner").count() == 1


# ==============================================================================
# R02: APPLY CONCURRENCY
# ==============================================================================
def test_r02_apply_idempotent_and_concurrent_modifications_rejected(env, monkeypatch):
    client, Factory, _ = env
    draft = _make_trip(client, active=False)
    tid = draft["trip_id"]

    # 1. Apply succeeds & sequential repeat apply without change is idempotent HTTP 200.
    a1 = client.post(f"{BASE}/{tid}/apply", json={}, headers=_h("owner"))
    assert a1.status_code == 200, a1.text
    assert a1.json()["status"] == "ACTIVE"
    rev_after_apply = a1.json()["revision"]

    a2 = client.post(f"{BASE}/{tid}/apply", json={}, headers=_h("owner"))
    assert a2.status_code == 200, a2.text
    assert a2.json()["status"] == "ACTIVE"
    assert a2.json()["revision"] == rev_after_apply

    # 2. Simulate concurrent modification (itinerary + revision + status changed to ACTIVE while awaiting Weather).
    draft2 = _make_trip(client, active=False)
    tid2 = draft2["trip_id"]
    orig_forecast = trips.get_daily_forecast

    async def concurrent_modify_and_apply(lat, lng, start, end):
        with Factory() as db:
            t = db.get(Trip, tid2)
            rows = q.list_itinerary_rows(db, tid2)
            rows[1].place_id = "p3"
            t.status = "ACTIVE"
            meta = dict(t.budget_breakdown or {})
            meta["_revision"] = int(meta.get("_revision", 1)) + 1
            t.budget_breakdown = meta
            db.commit()
        return await orig_forecast(lat, lng, start, end)

    monkeypatch.setattr(trips, "get_daily_forecast", concurrent_modify_and_apply)
    conflict = client.post(f"{BASE}/{tid2}/apply", json={}, headers=_h("owner"))
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["error"]["code"] == "CONCURRENT_MODIFICATION"
    # Verify changed itinerary p3 was NOT overwritten!
    with Factory() as db:
        assert q.list_itinerary_rows(db, tid2)[1].place_id == "p3"

    # 3. Two concurrent apply requests (status transitions DRAFT -> ACTIVE while awaiting Weather).
    draft3 = _make_trip(client, active=False)
    tid3 = draft3["trip_id"]

    async def concurrent_apply_race(lat, lng, start, end):
        with Factory() as db:
            t = db.get(Trip, tid3)
            t.status = "ACTIVE"
            meta = dict(t.budget_breakdown or {})
            meta["_revision"] = int(meta.get("_revision", 1)) + 1
            t.budget_breakdown = meta
            db.commit()
        return await orig_forecast(lat, lng, start, end)

    monkeypatch.setattr(trips, "get_daily_forecast", concurrent_apply_race)
    race = client.post(f"{BASE}/{tid3}/apply", json={}, headers=_h("owner"))
    assert race.status_code == 409
    assert race.json()["error"]["code"] == "CONCURRENT_MODIFICATION"

    # 4. Rollback when commit fails preserves DRAFT status and itinerary.
    monkeypatch.setattr(trips, "get_daily_forecast", orig_forecast)
    draft4 = _make_trip(client, active=False)
    tid4 = draft4["trip_id"]

    def broken_commit(self):
        raise OperationalError("COMMIT", {}, Exception("simulated db error"))

    monkeypatch.setattr(Session, "commit", broken_commit)
    err = client.post(f"{BASE}/{tid4}/apply", json={}, headers=_h("owner"))
    assert err.status_code == 500
    with Factory() as db:
        assert db.get(Trip, tid4).status == "DRAFT"
        assert len(q.list_itinerary_rows(db, tid4)) == 2


# ==============================================================================
# R03: AI INTEGRATION COMPATIBILITY (route_provider setdefault + route_cache)
# ==============================================================================
def test_r03_route_provider_setdefault_preserves_route_cache(env, monkeypatch):
    client, _, state = env
    check_orig = trips.check_plan_feasibility

    async def ai_style_wrapper(*args, **kwargs):
        kwargs.setdefault("route_provider", trips.get_route)
        return await check_orig(*args, **kwargs)

    monkeypatch.setattr(trips, "check_plan_feasibility", ai_style_wrapper)
    state["route_calls"] = 0
    trip = _make_trip(client, active=False)
    assert trip["status"] == "DRAFT"
    # 1 leg (p1 -> p2) evaluated across feasibility AND precompute legs, cached -> called ONCE!
    assert state["route_calls"] == 1


# ==============================================================================
# R04: GROUP MEMBERSHIP & COST CONSISTENCY
# ==============================================================================
def test_r04_group_join_updates_revision_costs_warnings_and_blocks_stale_writes(env, monkeypatch):
    client, Factory, _ = env
    # Trip with 1 person, budget 150,000, p1=0, p2=100,000 -> total known=100,000 <= 150,000
    draft = _make_trip(client, budget=150000, num_people=1, active=False)
    tid = draft["trip_id"]
    rev1 = draft["revision"]

    # 1. Join member1 -> party=2 -> known ticket cost=200,000 > 150,000 -> revision increments, 1 group_budget warning.
    j1 = _join(client, tid, "member1")
    assert j1["trip_summary"]["num_people"] == 2
    assert j1["trip_summary"]["total_estimated"] == 200000.0
    assert j1["trip_summary"]["revision"] == rev1 + 1

    # Duplicate join fails (409) and MUST NOT bump revision!
    inv_code = client.post(f"{BASE}/{tid}/invite", json={}, headers=_h("owner")).json()["invite_code"]
    dup = client.post(f"{BASE}/join/{inv_code}", json={}, headers=_h("member1"))
    assert dup.status_code == 409
    assert client.get(f"{BASE}/{tid}", headers=_h("owner")).json()["revision"] == rev1 + 1

    # 2. Join member2 -> party=3 -> cost=300,000 -> still ONLY ONE group_budget warning (no duplicates!), metadata preserved!
    j2 = _join(client, tid, "member2")
    assert j2["trip_summary"]["num_people"] == 3
    assert j2["trip_summary"]["total_estimated"] == 300000.0
    assert j2["trip_summary"]["revision"] == rev1 + 2

    detail = client.get(f"{BASE}/{tid}", headers=_h("owner")).json()
    budget_warnings = [w for w in detail["feasibility_warnings"] if w.get("warning_id") == "group_budget"]
    assert len(budget_warnings) == 1
    assert detail["travel_style"] == ["Văn hóa"]
    assert detail["preferences"] == ["Yên tĩnh"]
    assert detail["notes"] == "Ghi chú gốc"
    assert len(detail["checklist"]) > 0

    # 3. Join during generate_trip_plan -> generate returns 409 CONCURRENT_MODIFICATION, never writes stale party_size!
    draft_g = _make_trip(client, budget=2000000, num_people=1, active=False)
    tid_g = draft_g["trip_id"]
    inv_g = client.post(f"{BASE}/{tid_g}/invite", json={}, headers=_h("owner")).json()["invite_code"]
    orig_gemini = trips.generate_plan

    async def join_during_gemini(context, **kwargs):
        with Factory() as db:
            trip_row = q.add_trip_member_by_invite_code(db, inv_g, "member1")
            meta = dict(trip_row.budget_breakdown or {})
            meta["_party_size"] = 2
            meta["_revision"] = int(meta.get("_revision", 1)) + 1
            trip_row.budget_breakdown = meta
            db.commit()
        return await orig_gemini(context, **kwargs)

    monkeypatch.setattr(trips, "generate_plan", join_during_gemini)
    regen = client.post(f"{BASE}/{tid_g}/generate", json={"notes": "new", "party_size": 1}, headers=_h("owner"))
    assert regen.status_code == 409
    assert regen.json()["error"]["code"] == "CONCURRENT_MODIFICATION"
    assert client.get(f"{BASE}/{tid_g}", headers=_h("owner")).json()["num_people"] == 2

    # 4. Join during apply_trip_plan -> apply returns 409 CONCURRENT_MODIFICATION!
    monkeypatch.setattr(trips, "generate_plan", orig_gemini)
    draft_a = _make_trip(client, budget=2000000, num_people=1, active=False)
    tid_a = draft_a["trip_id"]
    inv_a = client.post(f"{BASE}/{tid_a}/invite", json={}, headers=_h("owner")).json()["invite_code"]
    orig_forecast = trips.get_daily_forecast

    async def join_during_apply(lat, lng, start, end):
        with Factory() as db:
            trip_row = q.add_trip_member_by_invite_code(db, inv_a, "member1")
            meta = dict(trip_row.budget_breakdown or {})
            meta["_party_size"] = 2
            meta["_revision"] = int(meta.get("_revision", 1)) + 1
            trip_row.budget_breakdown = meta
            db.commit()
        return await orig_forecast(lat, lng, start, end)

    monkeypatch.setattr(trips, "get_daily_forecast", join_during_apply)
    apply_res = client.post(f"{BASE}/{tid_a}/apply", json={}, headers=_h("owner"))
    assert apply_res.status_code == 409
    assert apply_res.json()["error"]["code"] == "CONCURRENT_MODIFICATION"

    # 5. Rollback on DB failure during join -> member not persisted, revision unchanged.
    monkeypatch.setattr(trips, "get_daily_forecast", orig_forecast)
    rev_before = client.get(f"{BASE}/{tid_a}", headers=_h("owner")).json()["revision"]

    def fail_commit(self):
        raise OperationalError("COMMIT", {}, Exception("join fail"))

    monkeypatch.setattr(Session, "commit", fail_commit)
    err_join = client.post(f"{BASE}/join/{inv_a}", json={}, headers=_h("member2"))
    assert err_join.status_code == 500
    with Factory() as db:
        assert not q.is_user_in_trip(db, "member2", tid_a)
        assert trips._revision(db.get(Trip, tid_a)) == rev_before


# ==============================================================================
# R05: GROUP CHECK-IN NOTIFICATIONS
# ==============================================================================
def test_r05_group_checkin_notifications_ontime_late_sequential_and_isolation(env):
    client, Factory, _ = env
    trip = _make_trip(client, active=True)
    tid = trip["trip_id"]
    _join(client, tid, "member1")
    _join(client, tid, "member2")
    item_id = trip["days"][0]["items"][0]["item_id"]
    url = f"{BASE}/{tid}/items/{item_id}/checkin"
    valid_gps = {"latitude": 11.9401, "longitude": 108.4401, "accuracy_meters": 10}

    # 1. Failed check-ins (out of range, low accuracy, outsider) MUST NOT create notifications.
    assert client.post(url, json={"latitude": 12.0, "longitude": 108.5}, headers=_h("owner")).status_code == 400
    assert client.post(url, json={"latitude": 11.940, "longitude": 108.440, "accuracy_meters": 150}, headers=_h("owner")).status_code == 422
    assert client.post(url, json=valid_gps, headers=_h("outsider")).status_code == 404
    with Factory() as db:
        assert db.query(Notification).filter(Notification.trip_id == tid).count() == 0

    # 2. On-time check-in by owner (08:55 < 09:00) -> member1 & member2 receive GROUP_ACTIVITY; owner gets 0; NO GPS leaked!
    FrozenClock.current = datetime(2026, 12, 11, 8, 55, tzinfo=VN_TZ)
    c1 = client.post(url, json=valid_gps, headers=_h("owner"))
    assert c1.status_code == 200, c1.text
    assert c1.json()["time_status"] == "ON_TIME"

    owner_notifs = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_h("owner")).json()["notifications"]
    m1_notifs = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_h("member1")).json()["notifications"]
    m2_notifs = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_h("member2")).json()["notifications"]
    assert len(owner_notifs) == 0
    assert len(m1_notifs) == 1 and len(m2_notifs) == 1
    assert m1_notifs[0]["type"] == "GROUP_ACTIVITY"
    assert "Minh Quân đã check-in tại Quảng trường Lâm Viên" in m1_notifs[0]["message"]
    assert "1/3 thành viên có mặt" in m1_notifs[0]["message"]
    assert "11.9401" not in str(m1_notifs[0])
    assert "108.4401" not in str(m1_notifs[0])
    assert m1_notifs[0]["conflict_payload"] is None

    # Duplicate check-in -> 409, zero extra notifications!
    assert client.post(url, json=valid_gps, headers=_h("owner")).status_code == 409
    assert len(client.get(f"/api/v1/notifications?trip_id={tid}", headers=_h("member1")).json()["notifications"]) == 1

    # 3. Member1 and Member2 check-in sequentially until all 3/3 arrive!
    c2 = client.post(url, json=valid_gps, headers=_h("member1"))
    assert c2.status_code == 200
    assert c2.json()["checked_in_count"] == 2
    owner_after_2 = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_h("owner")).json()["notifications"]
    assert len(owner_after_2) == 1
    assert "Lan Anh đã check-in tại Quảng trường Lâm Viên" in owner_after_2[0]["message"]
    assert "2/3 thành viên có mặt" in owner_after_2[0]["message"]

    c3 = client.post(url, json=valid_gps, headers=_h("member2"))
    assert c3.status_code == 200
    assert c3.json()["checked_in_count"] == 3
    owner_after_3 = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_h("owner")).json()["notifications"]
    assert len(owner_after_3) == 2
    assert any("3/3 thành viên có mặt" in n["message"] for n in owner_after_3)

    # Outsider cannot view trip notifications!
    assert client.get(f"/api/v1/notifications?trip_id={tid}", headers=_h("outsider")).status_code == 404


def test_r05_late_checkin_distinguishes_member_notice_and_schedule_delay_and_rolls_back(env, monkeypatch):
    client, Factory, _ = env
    trip = _make_trip(client, active=True)
    tid = trip["trip_id"]
    _join(client, tid, "member1")
    item_id = trip["days"][0]["items"][0]["item_id"]
    url = f"{BASE}/{tid}/items/{item_id}/checkin"
    valid_gps = {"latitude": 11.940, "longitude": 108.440, "accuracy_meters": 10}

    # Late check-in (09:20 > 09:00): member1 gets GROUP_ACTIVITY + SCHEDULE_REMINDER; owner gets SCHEDULE_REMINDER only.
    FrozenClock.current = datetime(2026, 12, 11, 9, 20, tzinfo=VN_TZ)
    c1 = client.post(url, json=valid_gps, headers=_h("owner"))
    assert c1.status_code == 200, c1.text
    assert c1.json()["time_status"] == "DELAYED"
    assert c1.json()["schedule_adjusted"] is True

    owner_types = [n["type"] for n in client.get(f"/api/v1/notifications?trip_id={tid}", headers=_h("owner")).json()["notifications"]]
    m1_types = [n["type"] for n in client.get(f"/api/v1/notifications?trip_id={tid}", headers=_h("member1")).json()["notifications"]]
    assert owner_types == ["SCHEDULE_REMINDER"]
    assert sorted(m1_types) == ["GROUP_ACTIVITY", "SCHEDULE_REMINDER"]

    # Rollback on DB commit failure leaves ZERO orphan check-in or notifications!
    def fail_commit(self):
        raise OperationalError("COMMIT", {}, Exception("checkin db error"))

    monkeypatch.setattr(Session, "commit", fail_commit)
    err = client.post(url, json=valid_gps, headers=_h("member1"))
    assert err.status_code == 500
    with Factory() as db:
        assert db.query(ActivityCheckin).filter(ActivityCheckin.itinerary_id == item_id, ActivityCheckin.user_id == "member1").count() == 0
        # Owner still has only the 1 previous SCHEDULE_REMINDER notice (no orphan GROUP notice from failed member1 check-in).
        assert db.query(Notification).filter(Notification.trip_id == tid, Notification.user_id == "owner").count() == 1


def test_r05_near_concurrent_late_checkins_preserve_consistency(env, monkeypatch):
    client, Factory, _ = env
    trip = _make_trip(client, active=True)
    tid = trip["trip_id"]
    _join(client, tid, "member1")
    item_id = trip["days"][0]["items"][0]["item_id"]
    url = f"{BASE}/{tid}/items/{item_id}/checkin"
    valid_gps = {"latitude": 11.940, "longitude": 108.440, "accuracy_meters": 10}

    # Member1 arrives late while owner's late check-in is awaiting Weather/Maps feasibility check.
    FrozenClock.current = datetime(2026, 12, 11, 9, 20, tzinfo=VN_TZ)
    orig_forecast = trips.get_daily_forecast

    async def member1_checks_in_concurrently(lat, lng, start, end):
        with Factory() as db:
            q.record_activity_checkin(db, item_id, "member1", 11.940, 108.440, datetime(2026, 12, 11, 2, 20))
            db.commit()
        return await orig_forecast(lat, lng, start, end)

    monkeypatch.setattr(trips, "get_daily_forecast", member1_checks_in_concurrently)
    c_owner = client.post(url, json=valid_gps, headers=_h("owner"))
    assert c_owner.status_code == 200, c_owner.text
    assert c_owner.json()["checked_in_count"] == 2
    assert c_owner.json()["schedule_adjusted"] is False


# ==============================================================================
# R08: UNKNOWN COST (NULL) VS FREE (0.0) VS POSITIVE COST (ORM + FRESH SESSION)
# ==============================================================================
def test_r08_estimated_cost_null_vs_zero_vs_positive_persisted_in_db(env):
    client, Factory, state = env
    # p1=0.0 (free), p3=50000.0 (positive), p4=None (unknown)
    state["stops"] = [
        {"place_id": "p1", "start_time": "08:30", "end_time": "09:30", "ai_reason": "Miễn phí."},
        {"place_id": "p3", "start_time": "10:30", "end_time": "11:30", "ai_reason": "Có giá vé."},
        {"place_id": "p4", "start_time": "13:00", "end_time": "14:00", "ai_reason": "Chưa rõ giá."},
    ]
    trip = _make_trip(client, budget=2000000, num_people=3, active=False)
    tid = trip["trip_id"]

    # Open a brand-new DB session after commit to verify actual persisted SQL values!
    with Factory() as fresh_db:
        rows = q.list_itinerary_rows(fresh_db, tid)
        assert len(rows) == 3
        assert rows[0].place_id == "p1" and rows[0].estimated_cost == 0.0
        assert rows[1].place_id == "p3" and rows[1].estimated_cost == 150000.0
        assert rows[2].place_id == "p4" and rows[2].estimated_cost is None

    # Verify API budget_summary aggregates cleanly without TypeError.
    detail = client.get(f"{BASE}/{tid}", headers=_h("owner")).json()
    items = detail["days"][0]["items"]
    assert items[0]["estimated_cost"] == 0.0
    assert items[1]["estimated_cost"] == 150000.0
    assert items[2]["estimated_cost"] is None
    assert detail["budget_summary"]["total_estimated"] == 150000.0
    assert detail["budget_summary"]["known_ticket_total"] == 150000.0
    assert detail["budget_summary"]["has_unknown_costs"] is True
    assert detail["budget_summary"]["unknown_cost_items_count"] == 1


# ==============================================================================
# R09: DATABASE REVISION MIGRATION ARTIFACTS VERIFICATION
# ==============================================================================
def test_r09_migration_up_and_rollback_scripts_present_and_safe():
    mig_dir = Path(__file__).resolve().parents[1] / "app" / "database" / "migrations"
    up_sql = (mig_dir / "20261217_01_be01r_trip_revision_and_cost_default.sql").read_text(encoding="utf-8")
    down_sql = (mig_dir / "20261217_01_be01r_trip_revision_and_cost_default.rollback.sql").read_text(encoding="utf-8")
    readme = (mig_dir / "README.md").read_text(encoding="utf-8")

    assert "ALTER TABLE itineraries" in up_sql and "DROP DEFAULT" in up_sql
    assert "ADD COLUMN IF NOT EXISTS revision INTEGER NOT NULL DEFAULT 1" in up_sql
    assert "ADD COLUMN IF NOT EXISTS updated_at" in up_sql
    assert "budget_breakdown->>'_revision'" in up_sql
    assert "jsonb_build_object('_revision'" in down_sql
    assert "DROP COLUMN IF EXISTS revision" in down_sql
    assert "Expand" in readme


# ==============================================================================
# R10: API ERROR CONSISTENCY (401, 403, 404, 409, 422, 429, 500, 503)
# ==============================================================================
def test_r10_vietnamese_error_consistency_and_deleted_user_401(client, db_session):
    # 401: missing Bearer token
    r_unauth = client.get("/api/v1/auth/me")
    assert r_unauth.status_code == 401
    assert "đăng nhập" in r_unauth.json()["error"]["message"].lower()

    # 401: valid JWT for deleted user -> Vietnamese (NOT "User no longer exists"!)
    orphan_token = create_access_token({"sub": "deleted-user-id"})
    r_deleted = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {orphan_token}"})
    assert r_deleted.status_code == 401
    assert "User no longer exists" not in r_deleted.text
    assert "Tài khoản không còn tồn tại" in r_deleted.json()["error"]["message"]

    # 422: Pydantic RequestValidationError uses Frontend error envelope in Vietnamese
    r_val = client.post("/api/v1/auth/register", json={"email": "not-an-email", "password": "short"})
    assert r_val.status_code == 422
    assert r_val.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "Dữ liệu đầu vào không hợp lệ" in r_val.json()["error"]["message"]
    assert isinstance(r_val.json()["detail"], list)

    # Register two users via real auth endpoints for 403 / 404 / 422 expense check
    owner_res = client.post("/api/v1/auth/register", json={"email": "e1@example.com", "password": "Password123!", "full_name": "Owner"})
    member_res = client.post("/api/v1/auth/register", json={"email": "e2@example.com", "password": "Password123!", "full_name": "Member"})
    h_owner = {"Authorization": f"Bearer {owner_res.json()['access_token']}"}
    h_member = {"Authorization": f"Bearer {member_res.json()['access_token']}"}
    member_id = member_res.json()["user"]["user_id"]

    # Create trip & invite member
    trip_res = client.post(
        "/api/v1/trips",
        json={"destination": "Đà Lạt", "start_date": "2026-12-20", "end_date": "2026-12-20", "budget": 1000000},
        headers=h_owner,
    )
    assert trip_res.status_code == 201
    tid = trip_res.json()["trip_id"]
    inv = client.post(f"/api/v1/trips/{tid}/invite", json={}, headers=h_owner).json()["invite_code"]
    assert client.post(f"/api/v1/trips/join/{inv}", json={}, headers=h_member).status_code == 200

    # 403: member attempts owner-only apply
    r_403 = client.post(f"/api/v1/trips/{tid}/apply", json={}, headers=h_member)
    assert r_403.status_code == 403
    assert "Chỉ chủ chuyến đi" in r_403.json()["error"]["message"]

    # 404: nonexistent trip
    r_404 = client.get("/api/v1/trips/does-not-exist", headers=h_owner)
    assert r_404.status_code == 404
    assert "Không tìm thấy" in r_404.json()["error"]["message"]

    # 422: custom expense split mismatch returns Vietnamese (NOT English "Custom shares must equal total amount")
    r_exp = client.post(
        f"/api/v1/trips/{tid}/expenses",
        json={"title": "Cà phê", "amount": 100000, "split_type": "CUSTOM", "splits": [{"user_id": member_id, "amount": 50000}]},
        headers=h_owner,
    )
    assert r_exp.status_code == 422
    assert "Custom shares" not in r_exp.text
    assert "Tổng các phần chia" in r_exp.json()["error"]["message"]
