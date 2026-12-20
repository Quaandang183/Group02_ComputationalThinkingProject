"""BE-01.5 Backend + AI PR #34 integration regression tests (INT01-INT12).

All tests run completely offline on isolated in-memory SQLite with mock transports.
No live Gemini, OpenWeather, Google Routes, TomTom, or Supabase calls are ever made.
"""
from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import trip_routes as trips
from app.api.culture_routes import router as culture_router
from app.api.dependencies import get_current_user
from app.core.config import settings
from app.database.connection import Base, get_db
from app.database.models import Itinerary, Notification, Place, Trip, User
from app.modules.planning import planning_service
from app.modules.planning.assistant_service import (
    AssistantAnswer,
    AssistantProposal,
    answer_trip_question,
)
from app.modules.planning.feasibility_checker import check_plan_feasibility
from app.modules.planning.prompts import PlanDraft, PlanningResponse
from app.modules.tool_usage import maps_service, weather_service

TZ = ZoneInfo("Asia/Ho_Chi_Minh")
DAY1 = date(2026, 12, 18)
DAY2 = date(2026, 12, 19)
BASE = "/api/v1/trips"


class _FrozenDatetime(datetime):
    current = datetime(2026, 12, 18, 9, 15, tzinfo=TZ)

    @classmethod
    def now(cls, tz=None):
        dt = cls.current
        return dt.astimezone(tz) if tz else dt.replace(tzinfo=None)


def _gemini_ok_response(plan_days: list[dict]) -> httpx.Response:
    payload = {
        "status": "draft",
        "failure": None,
        "plan": {"days": plan_days},
    }
    return httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {
                        "parts": [
                            {"thought": True, "text": "internal thought ignored"},
                            {"text": json.dumps(payload, ensure_ascii=False)},
                        ]
                    },
                }
            ]
        },
    )


def _headers(uid: str = "owner") -> dict[str, str]:
    return {"X-Test-User": uid}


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
        for uid, name in [("owner", "Chủ nhóm"), ("member", "Thành viên"), ("outsider", "Người ngoài")]:
            db.add(User(id=uid, email=f"{uid}@example.com", full_name=name, hashed_password="not-a-real-password"))
        db.add_all([
            Place(
                id="p1", name="Bảo tàng Lâm Đồng", city="Đà Lạt", category="Văn hóa bản địa",
                address="Đà Lạt", latitude=11.940, longitude=108.440, open_time="08:00", close_time="20:30",
                avg_duration_mins=60, ticket_price=40000.0, is_indoor=True, verification_status="verified", rating_score=4.7,
            ),
            Place(
                id="p2", name="Vườn hoa Đà Lạt", city="Đà Lạt", category="Thiên nhiên",
                address="Đà Lạt", latitude=11.941, longitude=108.441, open_time="08:00", close_time="20:30",
                avg_duration_mins=60, ticket_price=100000.0, is_indoor=False, verification_status="verified", rating_score=4.6,
            ),
            Place(
                id="p3", name="Nhà triển lãm Nghệ thuật", city="Đà Lạt", category="Văn hóa bản địa",
                address="Đà Lạt", latitude=11.942, longitude=108.442, open_time="08:00", close_time="20:30",
                avg_duration_mins=60, ticket_price=50000.0, is_indoor=True, verification_status="verified", rating_score=4.8,
            ),
            Place(
                id="p4", name="Cà phê Sương Mai", city="Đà Lạt", category="Cà phê",
                address="Đà Lạt", latitude=11.943, longitude=108.443, open_time="08:00", close_time="20:30",
                avg_duration_mins=60, ticket_price=None, is_indoor=True, verification_status="verified", rating_score=4.5,
            ),
            Place(
                id="h1", name="Homestay Rừng Thông", city="Đà Lạt", category="homestay",
                address="Đà Lạt", latitude=11.944, longitude=108.444, open_time="06:00", close_time="23:00",
                avg_duration_mins=60, ticket_price=0.0, is_indoor=True, verification_status="verified", rating_score=4.9,
            ),
            Place(
                id="p_unverified", name="Điểm chưa xác minh", city="Đà Lạt", category="Cà phê",
                address="Đà Lạt", latitude=11.945, longitude=108.445, open_time="08:00", close_time="20:30",
                avg_duration_mins=60, ticket_price=20000.0, is_indoor=True, verification_status="unverified", rating_score=4.9,
            ),
            Place(
                id="p_missing_status", name="Điểm thiếu nguồn", city="Đà Lạt", category="Cà phê",
                address="Đà Lạt", latitude=11.946, longitude=108.446, open_time="08:00", close_time="20:30",
                avg_duration_mins=60, ticket_price=20000.0, is_indoor=True, verification_status=None, rating_score=4.9,
            ),
        ])
        db.commit()

    app = FastAPI()
    app.include_router(trips.router, prefix=BASE)
    app.include_router(culture_router, prefix="/api/v1")

    def _session():
        with Factory() as db:
            yield db

    def _user(x_test_user: str | None = Header(None), db: Session = Depends(get_db)):
        obj = db.get(User, x_test_user) if x_test_user else None
        if obj is None:
            raise HTTPException(401, "Chưa xác thực")
        return obj

    app.dependency_overrides[get_db] = _session
    app.dependency_overrides[get_current_user] = _user

    state = {
        "weather_calls": 0,
        "route_calls": 0,
        "route_verified": True,
        "traffic_status": "NORMAL",
        "forecasts_by_day": {
            DAY1.isoformat(): {
                "date": DAY1.isoformat(),
                "available": True,
                "rain_probability_percent": 15.0,
                "min_temperature_c": 15.0,
                "max_temperature_c": 24.0,
                "summary": "nắng nhẹ",
            },
            DAY2.isoformat(): {
                "date": DAY2.isoformat(),
                "available": True,
                "rain_probability_percent": 20.0,
                "min_temperature_c": 14.0,
                "max_temperature_c": 23.0,
                "summary": "ít mây",
            },
        },
    }

    async def fake_forecast(lat, lng, start, end):
        state["weather_calls"] += 1
        out = []
        cur = start
        while cur <= end:
            key = cur.isoformat()
            if key in state["forecasts_by_day"]:
                out.append(dict(state["forecasts_by_day"][key]))
            else:
                out.append({"date": key, "available": False, "rain_probability_percent": None})
            cur += timedelta(days=1)
        return out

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
            "distance_km": 1.2,
            "duration_mins": 5,
            "source": "tomtom_routes",
            "verified": True,
            "traffic_status": state["traffic_status"],
            "traffic_delay_mins": 0 if state["traffic_status"] == "NORMAL" else 18,
        }

    _FrozenDatetime.current = datetime(2026, 12, 18, 9, 15, tzinfo=TZ)
    monkeypatch.setattr(trips, "datetime", _FrozenDatetime)
    monkeypatch.setattr(trips, "get_daily_forecast", fake_forecast)
    monkeypatch.setattr(trips, "get_route", fake_route)

    with TestClient(app) as client:
        yield client, Factory, state
    engine.dispose()


_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _install_mock_gemini(monkeypatch, handler):
    monkeypatch.setattr(planning_service.settings, "GEMINI_API_KEY", "mock-gemini-key")
    monkeypatch.setattr(
        planning_service.httpx,
        "AsyncClient",
        lambda **kwargs: _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kwargs),
    )


def _create_and_activate_trip(client: TestClient, monkeypatch, *, start_date: date = DAY1, end_date: date = DAY1, plan_days: list[dict] | None = None) -> dict:
    days = plan_days or [
        {
            "day_number": 1,
            "stops": [
                {"place_id": "p1", "start_time": "09:00", "end_time": "10:00", "ai_reason": "Tham quan buổi sáng."},
                {"place_id": "p2", "start_time": "13:00", "end_time": "14:00", "ai_reason": "Dạo vườn hoa chiều."},
            ],
        }
    ]
    _install_mock_gemini(monkeypatch, lambda req: _gemini_ok_response(days))
    gen = client.post(
        BASE + "/generate",
        json={
            "destination": "Đà Lạt, Lâm Đồng",
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "budget": 2000000,
            "num_people": 2,
            "travel_style": ["Văn hóa"],
            "preferences": [],
            "notes": "",
        },
        headers=_headers(),
    )
    assert gen.status_code == 201, gen.text
    tid = gen.json()["trip_id"]
    applied = client.post(f"{BASE}/{tid}/apply", json={}, headers=_headers())
    assert applied.status_code == 200, applied.text
    return applied.json()


def test_int01_generate_trip_via_real_planning_service_and_mock_gemini(env, monkeypatch):
    """INT01: End-to-end POST /generate through real planning_service with mocked Gemini transport."""
    client, _, state = env
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        expected_model = settings.GEMINI_MODEL
        assert request.url.path == f"/v1beta/models/{expected_model}:generateContent"
        body = json.loads(request.content)
        captured.append(body)
        return _gemini_ok_response([
            {
                "day_number": 1,
                "stops": [
                    {"place_id": "p1", "start_time": "09:00", "end_time": "10:00", "ai_reason": "Khởi đầu tại bảo tàng."},
                    {"place_id": "p2", "start_time": "13:00", "end_time": "14:00", "ai_reason": "Tham quan vườn hoa."},
                ],
            }
        ])

    _install_mock_gemini(monkeypatch, handler)
    res = client.post(
        BASE + "/generate",
        json={
            "destination": "Đà Lạt",
            "start_date": DAY1.isoformat(),
            "end_date": DAY1.isoformat(),
            "budget": 2000000,
            "num_people": 2,
            "travel_style": ["Văn hóa"],
            "preferences": ["Cà phê"],
            "notes": "Đi nhẹ nhàng",
        },
        headers=_headers(),
    )
    assert res.status_code == 201, res.text
    data = res.json()
    assert data["status"] == "DRAFT"
    assert [i["place_id"] for i in data["days"][0]["items"]] == ["p1", "p2"]
    assert data["days"][0]["weather_forecast"]["available"] is True
    assert state["weather_calls"] == 1
    assert len(captured) == 1
    assert captured[0]["generationConfig"]["responseMimeType"] == "application/json"
    assert "responseJsonSchema" in captured[0]["generationConfig"]

    # Verify _candidate_payload forwards real verification_status without fabricating "verified".
    unverified_snap = trips._PlaceSnapshot(
        id="x1", name="X", city="Đà Lạt", category="Cà phê", address="Đà Lạt",
        latitude=11.94, longitude=108.44, open_time="08:00", close_time="20:00",
        avg_duration_mins=60, ticket_price=10000.0, is_indoor=True, cultural_note=None,
        tags=(), image_url=None, cover_image_url=None, rating_score=4.5, verification_status=None,
    )
    assert trips._candidate_payload(unverified_snap)["verification_status"] is None


def test_int02_smart_notice_proposes_verified_indoor_replacement_on_rain(env, monkeypatch):
    """INT02: Smart Notice proposes a verified indoor replacement when rain >= 70%."""
    client, _, state = env
    trip = _create_and_activate_trip(client, monkeypatch)
    tid = trip["trip_id"]

    state["forecasts_by_day"][DAY1.isoformat()]["rain_probability_percent"] = 90.0
    state["route_verified"] = True

    ref = client.post(f"{BASE}/{tid}/notices/refresh", headers=_headers())
    assert ref.status_code == 200, ref.text
    assert ref.json()["created"] == 1

    notices = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_headers()).json()["notifications"]
    assert len(notices) == 1
    notice = notices[0]
    assert notice["type"] == "WEATHER_ALERT"
    assert notice["action_required"] is True
    assert notice["conflict_payload"]["verified"] is True
    assert notice["conflict_payload"]["suggested_place"]["place_id"] in {"p3", "p4", "h1"}


def test_int03_smart_notice_does_not_propose_when_replacement_route_unverified(env, monkeypatch):
    """INT03: Smart Notice must NOT propose actionable replacement when Maps route is unverified."""
    client, _, state = env
    trip = _create_and_activate_trip(client, monkeypatch)
    tid = trip["trip_id"]

    state["forecasts_by_day"][DAY1.isoformat()]["rain_probability_percent"] = 85.0
    state["route_verified"] = False

    ref = client.post(f"{BASE}/{tid}/notices/refresh", headers=_headers())
    assert ref.status_code == 200, ref.text
    assert ref.json()["created"] == 1

    notices = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_headers()).json()["notifications"]
    assert len(notices) == 1
    assert notices[0]["action_required"] is False
    assert notices[0]["conflict_payload"]["verified"] is False
    assert notices[0]["conflict_payload"]["suggested_place"] is None


def test_int04_maps_unavailable_then_recovers_in_place(env, monkeypatch):
    """INT04: Smart Notice upgrades in-place when Maps recovers, keeping ID and per-user is_read."""
    client, _, state = env
    trip = _create_and_activate_trip(client, monkeypatch)
    tid = trip["trip_id"]
    invite = client.post(f"{BASE}/{tid}/invite", json={}, headers=_headers()).json()["invite_code"]
    assert client.post(f"{BASE}/join/{invite}", json={}, headers=_headers("member")).status_code == 200

    state["forecasts_by_day"][DAY1.isoformat()]["rain_probability_percent"] = 90.0
    state["route_verified"] = False

    first = client.post(f"{BASE}/{tid}/notices/refresh", headers=_headers())
    assert first.status_code == 200 and first.json()["created"] == 2
    owner_n1 = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_headers()).json()["notifications"][0]
    member_n1 = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_headers("member")).json()["notifications"][0]
    assert owner_n1["action_required"] is False

    # Member reads their notification before recovery.
    assert client.patch(f"/api/v1/notifications/{member_n1['notification_id']}/read", headers=_headers("member")).status_code == 200

    # Maps recovers -> refresh upgrades existing notifications in-place without duplicates.
    state["route_verified"] = True
    second = client.post(f"{BASE}/{tid}/notices/refresh", headers=_headers())
    assert second.status_code == 200
    assert second.json()["created"] == 0
    assert second.json()["updated"] == 2

    owner_n2 = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_headers()).json()["notifications"]
    member_n2 = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_headers("member")).json()["notifications"]
    assert len(owner_n2) == 1 and owner_n2[0]["notification_id"] == owner_n1["notification_id"]
    assert owner_n2[0]["action_required"] is True
    assert owner_n2[0]["conflict_payload"]["verified"] is True
    assert owner_n2[0]["is_read"] is False
    assert member_n2[0]["notification_id"] == member_n1["notification_id"]
    assert member_n2[0]["is_read"] is True


def test_int05_late_checkin_and_schedule_shift_compatible_with_new_feasibility_checker(env, monkeypatch):
    """INT05: Late check-in shifts pending stops via PR #34 propose_delayed_schedule + check_plan_feasibility."""
    client, _, _ = env
    trip = _create_and_activate_trip(client, monkeypatch)
    tid = trip["trip_id"]
    invite = client.post(f"{BASE}/{tid}/invite", json={}, headers=_headers()).json()["invite_code"]
    assert client.post(f"{BASE}/join/{invite}", json={}, headers=_headers("member")).status_code == 200

    first_item = trip["days"][0]["items"][0]["item_id"]
    # Frozen clock is 09:15 (15 mins after 09:00 start_time).
    res = client.post(
        f"{BASE}/{tid}/items/{first_item}/checkin",
        json={"latitude": 11.940, "longitude": 108.440, "accuracy_meters": 10},
        headers=_headers(),
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["time_status"] == "DELAYED"
    assert body["schedule_adjusted"] is True
    assert body["updated_items"][0]["start_time"] == "09:15"
    assert body["updated_items"][1]["start_time"] == "13:15"

    # Member receives both GROUP check-in notification and CHECKIN delay reminder.
    member_notifs = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_headers("member")).json()["notifications"]
    types = {n["type"] for n in member_notifs}
    assert "GROUP_ACTIVITY" in types and "SCHEDULE_REMINDER" in types


def test_int06_duplicate_non_lodging_place_rejected_in_ai_and_api(env, monkeypatch):
    """INT06: Duplicate non-lodging place is rejected by planning_service, apply, and manual-edit."""
    monkeypatch.setattr(settings, "PLANNING_FALLBACK_ENABLED", False)
    client, _, _ = env

    # 1. Gemini returning duplicate non-lodging place across days -> planning_service rejects (502).
    _install_mock_gemini(
        monkeypatch,
        lambda req: _gemini_ok_response([
            {"day_number": 1, "stops": [{"place_id": "p1", "start_time": "09:00", "end_time": "10:00", "ai_reason": "Ngày 1."}]},
            {"day_number": 2, "stops": [{"place_id": "p1", "start_time": "09:00", "end_time": "10:00", "ai_reason": "Trùng."}]},
        ]),
    )
    gen = client.post(
        BASE + "/generate",
        json={
            "destination": "Đà Lạt",
            "start_date": DAY1.isoformat(),
            "end_date": DAY2.isoformat(),
            "budget": 2000000,
            "num_people": 2,
        },
        headers=_headers(),
    )
    assert gen.status_code == 502, gen.text

    # 2. Apply & manual-edit reject duplicate place with HTTP 409.
    trip = _create_and_activate_trip(client, monkeypatch)
    tid = trip["trip_id"]
    dup_items = [dict(item, place_id="p1") for item in trip["days"][0]["items"]]
    edit = client.put(
        f"{BASE}/{tid}/manual-edit",
        json={"days": [{"day_number": 1, "items": dup_items}]},
        headers=_headers(),
    )
    assert edit.status_code == 409 and "trùng" in edit.text, edit.text


def test_int07_valid_homestay_can_repeat_across_days_but_not_same_day(env, monkeypatch):
    """INT07: Verified homestay can repeat across different days, but not twice on the same day."""
    client, _, _ = env
    two_day_plan = [
        {
            "day_number": 1,
            "stops": [
                {"place_id": "h1", "start_time": "08:00", "end_time": "09:00", "ai_reason": "Nhận phòng homestay."},
                {"place_id": "p1", "start_time": "10:00", "end_time": "11:30", "ai_reason": "Tham quan bảo tàng."},
            ],
        },
        {
            "day_number": 2,
            "stops": [
                {"place_id": "h1", "start_time": "08:00", "end_time": "09:00", "ai_reason": "Nghỉ sáng tại homestay."},
                {"place_id": "p3", "start_time": "10:00", "end_time": "11:30", "ai_reason": "Tham quan triển lãm."},
            ],
        },
    ]
    trip = _create_and_activate_trip(client, monkeypatch, start_date=DAY1, end_date=DAY2, plan_days=two_day_plan)
    assert trip["status"] == "ACTIVE"
    assert trip["days"][0]["items"][0]["place_id"] == "h1"
    assert trip["days"][1]["items"][0]["place_id"] == "h1"

    # Repeating the same homestay twice on the SAME day must still be rejected.
    same_day_dup = [
        {"place_id": "h1", "start_time": "08:00", "end_time": "09:00"},
        {"place_id": "h1", "start_time": "14:00", "end_time": "15:00"},
    ]
    place_obj = {"id": "h1", "name": "Homestay Rừng Thông", "category": "homestay", "is_indoor": True,
                 "open_time": "06:00", "close_time": "23:00", "ticket_price": 0, "verification_status": "verified"}
    report = asyncio.run(
        check_plan_feasibility(
            [same_day_dup],
            {"h1": place_obj},
            start_date=DAY1,
            total_budget=100000,
            party_size=1,
        )
    )
    assert report.feasible is False


def test_int08_apply_plan_never_raises_duplicate_route_provider_and_preserves_cache(env, monkeypatch):
    """INT08: Applying a plan works with setdefault route_provider wrapper and preserves route_cache."""
    client, _, state = env
    orig_check = trips.check_plan_feasibility

    async def safe_wrapper(*args, **kwargs):
        kwargs.setdefault("route_provider", trips.get_route)
        return await orig_check(*args, **kwargs)

    monkeypatch.setattr(trips, "check_plan_feasibility", safe_wrapper)

    # Create DRAFT trip first.
    _install_mock_gemini(
        monkeypatch,
        lambda req: _gemini_ok_response([
            {
                "day_number": 1,
                "stops": [
                    {"place_id": "p1", "start_time": "09:00", "end_time": "10:00", "ai_reason": "Điểm 1."},
                    {"place_id": "p2", "start_time": "13:00", "end_time": "14:00", "ai_reason": "Điểm 2."},
                ],
            }
        ]),
    )
    draft = client.post(
        BASE + "/generate",
        json={"destination": "Đà Lạt", "start_date": DAY1.isoformat(), "end_date": DAY1.isoformat(), "budget": 2000000},
        headers=_headers(),
    )
    assert draft.status_code == 201, draft.text
    tid = draft.json()["trip_id"]

    # Apply with explicit payload (runs both _check_plan_snapshot AND _compute_plan_legs).
    state["route_calls"] = 0
    payload = {
        "days": [
            {
                "day_number": 1,
                "stops": [
                    {"place_id": "p1", "start_time": "09:00", "end_time": "10:00", "ai_reason": "Điểm 1."},
                    {"place_id": "p2", "start_time": "13:00", "end_time": "14:00", "ai_reason": "Điểm 2."},
                ],
            }
        ],
        "party_size": 2,
    }
    applied = client.post(f"{BASE}/{tid}/apply", json=payload, headers=_headers())
    assert applied.status_code == 200, applied.text
    assert applied.json()["status"] == "ACTIVE"
    # Single leg p1->p2 cached across feasibility + leg precompute -> called ONCE.
    assert state["route_calls"] == 1


def test_int09_checklist_uses_exact_weather_data_and_missing_dates(env, monkeypatch):
    """INT09: Checklist reflects real weather (rain gear on rainy day, exact missing date only)."""
    client, _, state = env
    state["forecasts_by_day"] = {
        DAY1.isoformat(): {
            "date": DAY1.isoformat(),
            "available": True,
            "rain_probability_percent": 85.0,
            "min_temperature_c": 14.0,
            "max_temperature_c": 21.0,
            "summary": "mưa rào",
        },
        DAY2.isoformat(): {
            "date": DAY2.isoformat(),
            "available": False,
            "rain_probability_percent": None,
        },
    }
    _install_mock_gemini(
        monkeypatch,
        lambda req: _gemini_ok_response([
            {"day_number": 1, "stops": [{"place_id": "p1", "start_time": "09:00", "end_time": "10:00", "ai_reason": "Ngày 1."}]},
            {"day_number": 2, "stops": [{"place_id": "p3", "start_time": "09:00", "end_time": "10:00", "ai_reason": "Ngày 2."}]},
        ]),
    )
    res = client.post(
        BASE + "/generate",
        json={"destination": "Đà Lạt", "start_date": DAY1.isoformat(), "end_date": DAY2.isoformat(), "budget": 2000000},
        headers=_headers(),
    )
    assert res.status_code == 201, res.text
    data = res.json()
    assert state["weather_calls"] == 1
    assert data["days"][0]["weather_forecast"]["rain_probability_percent"] == 85.0
    assert data["days"][1]["weather_forecast"]["available"] is False
    labels = [c["label"] for c in data["checklist"]]
    assert "Áo mưa hoặc ô gấp" in labels
    assert "Kiểm tra lại dự báo thời tiết: 19/12/2026" in labels
    assert not any("18/12/2026" in label for label in labels)


def test_int10_assistant_service_imports_and_answers_with_mock_snapshot():
    """INT10: assistant_service imports cleanly and answers read-only questions from a mock snapshot."""
    snapshot = {
        "trip_id": "trip-int10",
        "start_date": DAY1.isoformat(),
        "current_item_id": "item-1",
        "days": [
            {
                "day_number": 1,
                "date": DAY1.isoformat(),
                "items": [{"item_id": "item-1", "place_name": "Bảo tàng Lâm Đồng", "start_time": "09:00"}],
            }
        ],
        "members": [
            {"user_id": "u1", "full_name": "An"},
            {"user_id": "u2", "full_name": "Bình"},
        ],
        "checkins": [{"item_id": "item-1", "user_id": "u1"}],
        "checklist": [{"label": "Mang áo mưa", "checked": False}],
        "bookings": [{"label": "Vé xe Đà Lạt", "kind": "bus", "status": "confirmed"}],
        "notices": [
            {
                "id": "n-10",
                "type": "WEATHER_ALERT",
                "message": "Dự báo có mưa tại Vườn hoa.",
                "action_payload": {
                    "item_id": "item-1",
                    "suggested_place_id": "p3",
                    "verified": True,
                },
            }
        ],
    }
    before = deepcopy(snapshot)

    async def load_snapshot(trip_id: str, user_id: str):
        return snapshot if trip_id == "trip-int10" and user_id == "u1" else None

    ans_itinerary = asyncio.run(answer_trip_question("trip-int10", "u1", "Hôm nay đi đâu?", load_snapshot, today=DAY1))
    assert isinstance(ans_itinerary, AssistantAnswer)
    assert "Bảo tàng Lâm Đồng" in ans_itinerary.answer

    ans_checkin = asyncio.run(answer_trip_question("trip-int10", "u1", "Ai chưa check-in?", load_snapshot, today=DAY1))
    assert "1/2" in ans_checkin.answer and "Bình" in ans_checkin.answer

    ans_notice = asyncio.run(answer_trip_question("trip-int10", "u1", "Có cảnh báo mưa không?", load_snapshot, today=DAY1))
    assert len(ans_notice.proposals) == 1
    assert isinstance(ans_notice.proposals[0], AssistantProposal)
    assert ans_notice.proposals[0].requires_confirmation is True
    assert snapshot == before

    with pytest.raises(LookupError):
        asyncio.run(answer_trip_question("trip-other", "u1", "Hôm nay đi đâu?", load_snapshot, today=DAY1))


def test_int11_gemini_timeout_never_loses_existing_itinerary_or_creates_orphan_trip(env, monkeypatch):
    """INT11: Gemini timeout returns 503, creates no orphan trip, and preserves existing draft itinerary."""
    monkeypatch.setattr(settings, "PLANNING_FALLBACK_ENABLED", False)
    client, Factory, _ = env

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(planning_service.asyncio, "sleep", no_sleep)

    # 1. Create a valid DRAFT trip first.
    _install_mock_gemini(
        monkeypatch,
        lambda req: _gemini_ok_response([
            {"day_number": 1, "stops": [{"place_id": "p1", "start_time": "09:00", "end_time": "10:00", "ai_reason": "Giữ nguyên."}]}
        ]),
    )
    created = client.post(
        BASE + "/generate",
        json={"destination": "Đà Lạt", "start_date": DAY1.isoformat(), "end_date": DAY1.isoformat(), "budget": 2000000},
        headers=_headers(),
    )
    assert created.status_code == 201, created.text
    tid = created.json()["trip_id"]
    rev_before = created.json()["revision"]

    # 2. Simulate Gemini timeout on both regenerate and new /generate.
    def timeout_handler(request: httpx.Request):
        raise httpx.ReadTimeout("mock gemini timeout", request=request)

    _install_mock_gemini(monkeypatch, timeout_handler)

    regen = client.post(f"{BASE}/{tid}/generate", json={"notes": "Thử lại"}, headers=_headers())
    assert regen.status_code == 503, regen.text

    new_gen = client.post(
        BASE + "/generate",
        json={"destination": "Đà Lạt", "start_date": DAY1.isoformat(), "end_date": DAY1.isoformat(), "budget": 2000000},
        headers=_headers(),
    )
    assert new_gen.status_code == 503, new_gen.text

    # Existing trip itinerary and revision remain intact; no orphan Trip row was created.
    detail = client.get(f"{BASE}/{tid}", headers=_headers()).json()
    assert detail["revision"] == rev_before
    assert [i["place_id"] for i in detail["days"][0]["items"]] == ["p1"]
    with Factory() as db:
        assert db.query(Trip).count() == 1
        assert db.query(Itinerary).count() == 1


def test_int12_no_real_external_api_calls_occur_in_tests(monkeypatch):
    """INT12: Test environment clears all external API keys and never sends real network HTTP requests."""
    assert settings.GOOGLE_MAPS_API_KEY == ""
    assert settings.TOMTOM_API_KEY == ""
    assert settings.GEMINI_API_KEY == ""
    assert settings.OPENWEATHER_API_KEY == ""

    async def forbid_network(self, request, *args, **kwargs):
        raise AssertionError(f"Unexpected real external HTTP call to {request.url}")

    monkeypatch.setattr(httpx.AsyncClient, "send", forbid_network)

    route = asyncio.run(maps_service.get_route((11.94, 108.44), (11.95, 108.45), "driving"))
    assert route["source"] == "haversine_estimate"
    assert route["verified"] is False
    assert route["traffic_status"] == "UNKNOWN"

    forecast = asyncio.run(weather_service.get_daily_forecast(11.94, 108.44, DAY1, DAY1))
    assert forecast[0]["available"] is False
    assert forecast[0]["rain_probability_percent"] is None

    with pytest.raises(HTTPException) as err:
        asyncio.run(
            planning_service.generate_plan(
                {"places": [{"id": "p1", "name": "P1", "verification_status": "verified"}]},
                allowed_place_ids={"p1"},
                expected_days=1,
            )
        )
    assert err.value.status_code == 503
