"""End-to-end FastAPI + SQLite integration tests for BE-02 (S01-S28).

All tests run completely offline on in-memory SQLite with mock Gemini/Weather/Maps.
"""
from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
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
from app.database.connection import Base, get_db
from app.database.models import ActivityCheckin, Itinerary, Notification, Place, Trip, TripMember, User
from app.modules.planning import planning_service

TZ = ZoneInfo("Asia/Ho_Chi_Minh")
BASE = "/api/v1/trips"
_REAL_ASYNC_CLIENT = httpx.AsyncClient


class _FrozenDatetime(datetime):
    current = datetime(2027, 1, 12, 13, 30, tzinfo=TZ)

    @classmethod
    def now(cls, tz=None):
        dt = cls.current
        return dt.astimezone(tz) if tz else dt.replace(tzinfo=None)


def _headers(uid: str = "owner") -> dict[str, str]:
    return {"X-Test-User": uid}


def _gemini_ok(days: list[dict]) -> httpx.Response:
    payload = {"status": "draft", "plan": {"days": days}, "failure": None}
    return httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {"parts": [{"text": json.dumps(payload, ensure_ascii=False)}]},
                }
            ]
        },
    )


def _overnight_3day_payload() -> dict:
    """Realistic TP.HCM -> Da Lat 3-day trip: Day 1 overnight bus (transport-only), Day 2 & Day 3 sightseeing."""
    return {
        "origin_city": "TP.HCM",
        "destination": "Đà Lạt",
        "start_date": "2027-01-10",
        "end_date": "2027-01-12",
        "budget": 3000000,
        "num_people": 4,
        "travel_style": ["Văn hóa"],
        "preferences": ["Yên tĩnh"],
        "notes": "Đi xe đêm tối ngày 10",
        "transport_only_days": [1],
        "fixed_events": [
            {
                "event_id": "meeting-01",
                "event_type": "MEETING",
                "title": "Tập trung tại điểm đón",
                "start_at": "2027-01-10T21:00:00+07:00",
                "end_at": "2027-01-10T21:30:00+07:00",
            },
            {
                "event_id": "bus-01",
                "event_type": "OUTBOUND_TRANSPORT",
                "title": "Di chuyển đến Đà Lạt",
                "start_at": "2027-01-10T22:00:00+07:00",
                "end_at": "2027-01-11T06:00:00+07:00",
            },
            {
                "event_id": "checkin-01",
                "event_type": "HOTEL_CHECKIN",
                "title": "Nhận phòng khách sạn",
                "start_at": "2027-01-11T14:00:00+07:00",
                "end_at": "2027-01-11T15:00:00+07:00",
            },
            {
                "event_id": "return-01",
                "event_type": "RETURN_TRANSPORT",
                "title": "Trở về TP.HCM",
                "start_at": "2027-01-12T15:00:00+07:00",
                "end_at": "2027-01-12T22:00:00+07:00",
            },
        ],
    }


def _install_mock_gemini(monkeypatch, handler):
    monkeypatch.setattr(planning_service.settings, "GEMINI_API_KEY", "mock-be02-key")
    monkeypatch.setattr(
        planning_service.httpx,
        "AsyncClient",
        lambda **kwargs: _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kwargs),
    )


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
                address="Đà Lạt", latitude=11.940, longitude=108.440, open_time="06:00", close_time="22:00",
                avg_duration_mins=60, ticket_price=40000.0, is_indoor=True, verification_status="verified", rating_score=4.8,
            ),
            Place(
                id="p2", name="Vườn hoa Đà Lạt", city="Đà Lạt", category="Thiên nhiên",
                address="Đà Lạt", latitude=11.941, longitude=108.441, open_time="06:00", close_time="22:00",
                avg_duration_mins=60, ticket_price=50000.0, is_indoor=False, verification_status="verified", rating_score=4.7,
            ),
            Place(
                id="p3", name="Nhà triển lãm Nghệ thuật", city="Đà Lạt", category="Văn hóa bản địa",
                address="Đà Lạt", latitude=11.942, longitude=108.442, open_time="06:00", close_time="22:00",
                avg_duration_mins=60, ticket_price=30000.0, is_indoor=True, verification_status="verified", rating_score=4.9,
            ),
            Place(
                id="p4", name="Cà phê Sương Mai", city="Đà Lạt", category="Cà phê",
                address="Đà Lạt", latitude=11.943, longitude=108.443, open_time="06:00", close_time="22:00",
                avg_duration_mins=60, ticket_price=20000.0, is_indoor=True, verification_status="verified", rating_score=4.6,
            ),
            Place(
                id="p_evening_only", name="Phòng trà Đêm", city="Đà Lạt", category="Cà phê",
                address="Đà Lạt", latitude=11.944, longitude=108.444, open_time="17:00", close_time="22:00",
                avg_duration_mins=60, ticket_price=30000.0, is_indoor=True, verification_status="verified", rating_score=4.9,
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
        "rain": 15.0,
        "route_verified": True,
        "gemini_calls": 0,
    }

    async def fake_forecast(lat, lng, start, end):
        state["weather_calls"] += 1
        out = []
        cur = start
        while cur <= end:
            out.append({
                "date": cur.isoformat(),
                "available": True,
                "rain_probability_percent": state["rain"],
                "min_temperature_c": 15.0,
                "max_temperature_c": 23.0,
                "summary": "mưa rào" if state["rain"] >= 70 else "nắng nhẹ",
            })
            cur += timedelta(days=1)
        return out

    async def fake_route(origin, destination, mode="driving"):
        state["route_calls"] += 1
        return {
            "distance_km": 1.2,
            "duration_mins": 5,
            "source": "tomtom_routes" if state["route_verified"] else "haversine_estimate",
            "verified": state["route_verified"],
            "traffic_status": "NORMAL" if state["route_verified"] else "UNKNOWN",
            "traffic_delay_mins": 0 if state["route_verified"] else None,
        }

    _FrozenDatetime.current = datetime(2027, 1, 12, 13, 30, tzinfo=TZ)
    monkeypatch.setattr(trips, "datetime", _FrozenDatetime)
    monkeypatch.setattr(trips, "get_daily_forecast", fake_forecast)
    monkeypatch.setattr(trips, "get_route", fake_route)

    with TestClient(app) as client:
        yield client, Factory, state
    engine.dispose()


def test_s01_legacy_caller_without_fixed_events_works_unchanged(env, monkeypatch):
    """S01: Legacy caller omitting fixed_events/transport_only_days continues working as before."""
    client, _, _ = env
    _install_mock_gemini(
        monkeypatch,
        lambda req: _gemini_ok([
            {"day_number": 1, "stops": [{"place_id": "p1", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Điểm văn hóa."}]}
        ]),
    )
    res = client.post(
        BASE + "/generate",
        json={
            "destination": "Đà Lạt",
            "start_date": "2027-01-10",
            "end_date": "2027-01-10",
            "budget": 1500000,
            "num_people": 2,
        },
        headers=_headers(),
    )
    assert res.status_code == 201, res.text
    data = res.json()
    assert data["status"] == "DRAFT"
    assert data["transport_only_days"] == []
    assert data["fixed_events"] == []
    assert data["activity_windows"] is None
    assert len(data["days"]) == 1
    assert data["days"][0]["day_type"] == "SIGHTSEEING"
    assert data["days"][0]["items"][0]["place_id"] == "p1"


def test_s02_s16_s18_three_day_trip_day1_transport_only_persist_reopen_and_apply(env, monkeypatch):
    """S02 + S16 + S18: Generate 3-day trip with Day 1 transport-only, persist, reopen in new DB session, and apply."""
    client, Factory, state = env

    def gemini_handler(req: httpx.Request):
        state["gemini_calls"] += 1
        body = json.loads(req.content)
        user_ctx = json.loads(body["contents"][0]["parts"][0]["text"])
        assert user_ctx["transport_only_days"] == [1]
        assert user_ctx["origin_city"] == "TP.HCM"
        assert len(user_ctx["fixed_events"]) == 4
        return _gemini_ok([
            {"day_number": 1, "stops": []},
            {
                "day_number": 2,
                "stops": [
                    {"place_id": "p1", "start_time": "08:00", "end_time": "09:30", "ai_reason": "Khởi đầu sáng ngày 2."},
                    {"place_id": "p2", "start_time": "16:00", "end_time": "17:30", "ai_reason": "Tham quan chiều sau nhận phòng."},
                ],
            },
            {
                "day_number": 3,
                "stops": [
                    {"place_id": "p3", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Tham quan trước giờ về."},
                ],
            },
        ])

    _install_mock_gemini(monkeypatch, gemini_handler)
    res = client.post(BASE + "/generate", json=_overnight_3day_payload(), headers=_headers())
    assert res.status_code == 201, res.text
    created = res.json()
    tid = created["trip_id"]
    assert state["gemini_calls"] == 1
    assert created["origin_city"] == "TP.HCM"
    assert created["transport_only_days"] == [1]
    assert len(created["days"]) == 3
    assert created["days"][0]["day_number"] == 1
    assert created["days"][0]["day_type"] == "TRANSPORT_ONLY"
    assert created["days"][0]["items"] == []
    assert created["days"][0]["weather_forecast"] is None
    assert [e["event_id"] for e in created["days"][0]["fixed_events"]] == ["meeting-01", "bus-01"]
    assert created["days"][1]["day_number"] == 2 and created["days"][1]["day_type"] == "MIXED"
    assert len(created["days"][1]["items"]) == 2
    assert created["days"][2]["day_number"] == 3 and created["days"][2]["day_type"] == "MIXED"
    assert len(created["days"][2]["items"]) == 1

    # S16: Re-open from a brand-new DB session & GET endpoint -> all 3 days, events, windows intact; 0 fake DB rows for Day 1.
    with Factory() as fresh_db:
        rows = fresh_db.query(Itinerary).filter(Itinerary.trip_id == tid).all()
        assert len(rows) == 3
        assert all(r.day_number in {2, 3} for r in rows)
        stored_trip = fresh_db.get(Trip, tid)
        assert stored_trip is not None
        assert "_schedule" in stored_trip.budget_breakdown

    reopened = client.get(f"{BASE}/{tid}", headers=_headers())
    assert reopened.status_code == 200, reopened.text
    reopened_data = reopened.json()
    assert len(reopened_data["days"]) == 3
    assert reopened_data["origin_city"] == "TP.HCM"
    assert reopened_data["transport_only_days"] == [1]
    assert [e["event_id"] for e in reopened_data["fixed_events"]] == ["meeting-01", "bus-01", "checkin-01", "return-01"]
    assert reopened_data["days"][0]["items"] == []

    # S18: Apply persisted draft -> ACTIVE with all 3 days preserved.
    applied = client.post(f"{BASE}/{tid}/apply", json={}, headers=_headers())
    assert applied.status_code == 200, applied.text
    applied_data = applied.json()
    assert applied_data["status"] == "ACTIVE"
    assert len(applied_data["days"]) == 3
    assert applied_data["days"][0]["day_type"] == "TRANSPORT_ONLY"
    assert applied_data["days"][0]["items"] == []


def test_s03_last_day_transport_only(env, monkeypatch):
    """S03: Final day is transport-only; no sightseeing stops added on Day 3."""
    client, _, _ = env
    _install_mock_gemini(
        monkeypatch,
        lambda req: _gemini_ok([
            {"day_number": 1, "stops": [{"place_id": "p1", "start_time": "09:00", "end_time": "10:00", "ai_reason": "Ngày 1."}]},
            {"day_number": 2, "stops": [{"place_id": "p3", "start_time": "09:00", "end_time": "10:00", "ai_reason": "Ngày 2."}]},
            {"day_number": 3, "stops": []},
        ]),
    )
    payload = {
        "origin_city": "TP.HCM",
        "destination": "Đà Lạt",
        "start_date": "2027-01-10",
        "end_date": "2027-01-12",
        "budget": 2000000,
        "fixed_events": [
            {
                "event_id": "ret-all-day",
                "event_type": "RETURN_TRANSPORT",
                "title": "Xe về từ nửa đêm",
                "start_at": "2027-01-12T00:00:00+07:00",
                "end_at": "2027-01-12T09:00:00+07:00",
            }
        ],
    }
    res = client.post(BASE + "/generate", json=payload, headers=_headers())
    assert res.status_code == 201, res.text
    data = res.json()
    assert data["transport_only_days"] == [3]
    assert len(data["days"]) == 3
    assert data["days"][2]["day_type"] == "TRANSPORT_ONLY"
    assert data["days"][2]["items"] == []


def test_s04_middle_day_transport_only_preserves_later_day_numbers(env, monkeypatch):
    """S04: Middle day (Day 2) is transport-only; Day 3 keeps day_number=3."""
    client, _, _ = env
    _install_mock_gemini(
        monkeypatch,
        lambda req: _gemini_ok([
            {"day_number": 1, "stops": [{"place_id": "p1", "start_time": "09:00", "end_time": "10:00", "ai_reason": "Ngày 1."}]},
            {"day_number": 2, "stops": []},
            {"day_number": 3, "stops": [{"place_id": "p3", "start_time": "09:00", "end_time": "10:00", "ai_reason": "Ngày 3."}]},
        ]),
    )
    payload = {
        "origin_city": "TP.HCM",
        "destination": "Đà Lạt",
        "start_date": "2027-01-10",
        "end_date": "2027-01-12",
        "budget": 2000000,
        "transport_only_days": [2],
        "fixed_events": [
            {
                "event_id": "transfer-mid",
                "event_type": "TRANSFER",
                "title": "Di chuyển liên vùng cả ngày 2",
                "start_at": "2027-01-11T08:00:00+07:00",
                "end_at": "2027-01-11T17:00:00+07:00",
            }
        ],
    }
    res = client.post(BASE + "/generate", json=payload, headers=_headers())
    assert res.status_code == 201, res.text
    data = res.json()
    assert data["transport_only_days"] == [2]
    assert [d["day_number"] for d in data["days"]] == [1, 2, 3]
    assert data["days"][1]["day_type"] == "TRANSPORT_ONLY" and data["days"][1]["items"] == []
    assert data["days"][2]["day_number"] == 3 and data["days"][2]["items"][0]["place_id"] == "p3"


def test_s10_s11_s12_api_boundary_returns_422_without_calling_gemini(env, monkeypatch):
    """S10/S11/S12 at HTTP boundary: overlapping fixed_events, invalid transport_only_days, missing windows -> 422."""
    client, _, _ = env
    _install_mock_gemini(monkeypatch, lambda req: pytest.fail("Gemini must not be called on 422 input"))

    # S10: Overlapping fixed events -> 422
    bad_overlap = _overnight_3day_payload()
    bad_overlap["fixed_events"][1]["start_at"] = "2027-01-10T21:15:00+07:00"
    assert client.post(BASE + "/generate", json=bad_overlap, headers=_headers()).status_code == 422

    # S11: Duplicate & out-of-range transport_only_days -> 422
    bad_dup = _overnight_3day_payload()
    bad_dup["transport_only_days"] = [1, 1]
    assert client.post(BASE, json=bad_dup, headers=_headers()).status_code == 422
    bad_oor = _overnight_3day_payload()
    bad_oor["transport_only_days"] = [5]
    assert client.post(BASE, json=bad_oor, headers=_headers()).status_code == 422

    # S12: Missing active-day window -> 422 before Gemini
    bad_win = _overnight_3day_payload()
    bad_win["activity_windows"] = [{"day_number": 2, "start_time": "08:00", "end_time": "12:00"}]
    assert client.post(BASE + "/generate", json=bad_win, headers=_headers()).status_code == 422


def test_s17_manual_edit_violating_schedule_rejected_and_preserves_db(env, monkeypatch):
    """S17: Manual edit outside activity_windows / colliding with check-in / on transport-only day is rejected."""
    client, _, _ = env
    _install_mock_gemini(
        monkeypatch,
        lambda req: _gemini_ok([
            {"day_number": 1, "stops": []},
            {"day_number": 2, "stops": [{"place_id": "p1", "start_time": "08:00", "end_time": "09:30", "ai_reason": "Ngày 2."}]},
            {"day_number": 3, "stops": [{"place_id": "p3", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Ngày 3."}]},
        ]),
    )
    trip = client.post(BASE + "/generate", json=_overnight_3day_payload(), headers=_headers()).json()
    tid = trip["trip_id"]
    before = client.get(f"{BASE}/{tid}", headers=_headers()).json()["days"]

    # 1. Put stop during HOTEL_CHECKIN (14:00-15:00) on Day 2 -> HTTP 409
    bad_checkin = [
        {"day_number": 1, "items": []},
        {"day_number": 2, "items": [{"place_id": "p1", "start_time": "13:30", "end_time": "14:30"}]},
        {"day_number": 3, "items": [{"place_id": "p3", "start_time": "09:00", "end_time": "10:30"}]},
    ]
    r1 = client.put(f"{BASE}/{tid}/manual-edit", json={"days": bad_checkin}, headers=_headers())
    assert r1.status_code == 409, r1.text

    # 2. Put stop after RETURN_TRANSPORT (15:00) on Day 3 -> HTTP 409
    bad_return = [
        {"day_number": 1, "items": []},
        {"day_number": 2, "items": [{"place_id": "p1", "start_time": "08:00", "end_time": "09:30"}]},
        {"day_number": 3, "items": [{"place_id": "p3", "start_time": "14:30", "end_time": "16:00"}]},
    ]
    r2 = client.put(f"{BASE}/{tid}/manual-edit", json={"days": bad_return}, headers=_headers())
    assert r2.status_code == 409, r2.text

    # 3. Put stop on transport-only Day 1 -> HTTP 422
    bad_day1 = [
        {"day_number": 1, "items": [{"place_id": "p4", "start_time": "10:00", "end_time": "11:00"}]},
        {"day_number": 2, "items": [{"place_id": "p1", "start_time": "08:00", "end_time": "09:30"}]},
        {"day_number": 3, "items": [{"place_id": "p3", "start_time": "09:00", "end_time": "10:30"}]},
    ]
    r3 = client.put(f"{BASE}/{tid}/manual-edit", json={"days": bad_day1}, headers=_headers())
    assert r3.status_code == 422, r3.text

    assert client.get(f"{BASE}/{tid}", headers=_headers()).json()["days"] == before


def test_s19_replan_day2_preserves_day1_transport_only_and_day3_number(env, monkeypatch):
    """S19: Replanning Day 2 (both ReplanFeedbackRequest & FrontendFeedback) preserves Day 1 transport-only & Day 3."""
    client, _, _ = env
    _install_mock_gemini(
        monkeypatch,
        lambda req: _gemini_ok([
            {"day_number": 1, "stops": []},
            {"day_number": 2, "stops": [{"place_id": "p1", "start_time": "08:00", "end_time": "09:30", "ai_reason": "Cũ."}]},
            {"day_number": 3, "stops": [{"place_id": "p3", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Ngày 3."}]},
        ]),
    )
    trip = client.post(BASE + "/generate", json=_overnight_3day_payload(), headers=_headers()).json()
    tid = trip["trip_id"]
    day2_item_id = trip["days"][1]["items"][0]["item_id"]

    # 1. ReplanFeedbackRequest (single-stop replacement on Day 2)
    preview = client.post(
        f"{BASE}/{tid}/replan-feedback",
        json={
            "plan": {
                "days": [
                    {"day_number": 1, "stops": []},
                    {"day_number": 2, "stops": [{"place_id": "p1", "start_time": "08:00", "end_time": "09:30", "ai_reason": "Cũ."}]},
                    {"day_number": 3, "stops": [{"place_id": "p3", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Ngày 3."}]},
                ],
                "party_size": 4,
            },
            "day_number": 2,
            "stop_index": 0,
            "rejected_place_id": "p1",
            "feedback_reason": "Muốn đổi điểm khác",
        },
        headers=_headers(),
    )
    assert preview.status_code == 200, preview.text
    pdata = preview.json()
    assert pdata["status"] == "DRAFT"
    assert pdata["replacement_place_id"] in {"p2", "p4"}
    assert [d["day_number"] for d in pdata["plan"]["days"]] == [1, 2, 3]
    assert pdata["plan"]["days"][0]["stops"] == []
    assert pdata["plan"]["days"][1]["stops"][0]["place_id"] == pdata["replacement_place_id"]
    assert pdata["plan"]["days"][2]["stops"][0]["place_id"] == "p3"

    # 2. FrontendFeedback (regenerate DRAFT replacing rejected Day 2 item)
    _install_mock_gemini(
        monkeypatch,
        lambda req: _gemini_ok([
            {"day_number": 1, "stops": []},
            {"day_number": 2, "stops": [{"place_id": "p4", "start_time": "08:00", "end_time": "09:30", "ai_reason": "Mới."}]},
            {"day_number": 3, "stops": [{"place_id": "p3", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Giữ nguyên."}]},
        ]),
    )
    regen = client.post(
        f"{BASE}/{tid}/replan-feedback",
        json={"selected_reasons": ["Quá đông đúc"], "rejected_item_ids": [day2_item_id]},
        headers=_headers(),
    )
    assert regen.status_code == 200, regen.text
    rdata = regen.json()
    assert len(rdata["days"]) == 3
    assert rdata["days"][0]["day_type"] == "TRANSPORT_ONLY" and rdata["days"][0]["items"] == []
    assert rdata["days"][1]["items"][0]["place_id"] == "p4"
    assert rdata["days"][2]["day_number"] == 3 and rdata["days"][2]["items"][0]["place_id"] == "p3"
    assert len(rdata["fixed_events"]) == 4


def test_s20_late_checkin_cannot_shift_past_return_transport(env, monkeypatch):
    """S20: Late check-in on Day 3 does NOT shift stop past 15:00 RETURN_TRANSPORT; check-in still succeeds with warning."""
    client, _, _ = env
    _install_mock_gemini(
        monkeypatch,
        lambda req: _gemini_ok([
            {"day_number": 1, "stops": []},
            {"day_number": 2, "stops": [{"place_id": "p1", "start_time": "08:00", "end_time": "09:30", "ai_reason": "Ngày 2."}]},
            {"day_number": 3, "stops": [{"place_id": "p3", "start_time": "13:00", "end_time": "14:45", "ai_reason": "Trước giờ xe về."}]},
        ]),
    )
    trip = client.post(BASE + "/generate", json=_overnight_3day_payload(), headers=_headers()).json()
    tid = trip["trip_id"]
    applied = client.post(f"{BASE}/{tid}/apply", json={}, headers=_headers()).json()
    day3_item = applied["days"][2]["items"][0]

    # Frozen clock is 2027-01-12 13:30 (30 mins late -> would push 14:45 to 15:15, past 15:00 RETURN_TRANSPORT!).
    _FrozenDatetime.current = datetime(2027, 1, 12, 13, 30, tzinfo=TZ)
    res = client.post(
        f"{BASE}/{tid}/items/{day3_item['item_id']}/checkin",
        json={"latitude": 11.942, "longitude": 108.442, "accuracy_meters": 10},
        headers=_headers(),
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["checked_in"] is True
    assert body["time_status"] == "DELAYED"
    assert body["schedule_adjusted"] is False
    assert body["updated_items"] == []
    assert any("khung rảnh" in w or "giờ kết thúc" in w for w in body["warnings"])

    # Original Day 3 stop times preserved (not shifted past 15:00).
    latest = client.get(f"{BASE}/{tid}", headers=_headers()).json()
    assert latest["days"][2]["items"][0]["start_time"] == "13:00"
    assert latest["days"][2]["items"][0]["end_time"] == "14:45"


def test_s21_smart_notice_rejects_out_of_window_replacement(env, monkeypatch):
    """S21: Smart Notice never proposes or applies a replacement that violates activity_windows."""
    client, Factory, state = env
    # Trip on Day 3 has outdoor p2 at 11:00-12:00 and RETURN_TRANSPORT at 15:00.
    _install_mock_gemini(
        monkeypatch,
        lambda req: _gemini_ok([
            {"day_number": 1, "stops": []},
            {"day_number": 2, "stops": [{"place_id": "p1", "start_time": "08:00", "end_time": "09:30", "ai_reason": "Ngày 2."}]},
            {"day_number": 3, "stops": [{"place_id": "p2", "start_time": "11:00", "end_time": "12:00", "ai_reason": "Ngoài trời."}]},
        ]),
    )
    trip = client.post(BASE + "/generate", json=_overnight_3day_payload(), headers=_headers()).json()
    tid = trip["trip_id"]
    applied = client.post(f"{BASE}/{tid}/apply", json={}, headers=_headers()).json()
    day3_item_id = applied["days"][2]["items"][0]["item_id"]

    # Scenario A: Keep only evening-only indoor candidate (opens 17:00) -> refresh finds NO valid replacement for 11:00-12:00.
    with Factory() as db:
        db.query(Place).filter(Place.id.in_(["p3", "p4"])).update({Place.verification_status: "unverified"}, synchronize_session=False)
        db.commit()

    _FrozenDatetime.current = datetime(2027, 1, 12, 9, 0, tzinfo=TZ)
    state["rain"] = 90.0
    ref = client.post(f"{BASE}/{tid}/notices/refresh", headers=_headers())
    assert ref.status_code == 200, ref.text
    notifs = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_headers()).json()["notifications"]
    assert len(notifs) == 1
    assert notifs[0]["action_required"] is False
    assert notifs[0]["conflict_payload"]["suggested_place"] is None

    # Scenario B: Re-enable p3 -> valid notice created; then owner moves RETURN_TRANSPORT to 11:30 -> resolve-conflict MUST reject (409)!
    with Factory() as db:
        db.query(Place).filter(Place.id == "p3").update({Place.verification_status: "verified"}, synchronize_session=False)
        db.commit()
    ref2 = client.post(f"{BASE}/{tid}/notices/refresh", headers=_headers())
    assert ref2.status_code == 200 and ref2.json()["updated"] == 1
    notif = client.get(f"/api/v1/notifications?trip_id={tid}", headers=_headers()).json()["notifications"][0]
    assert notif["action_required"] is True

    # Owner moves return transport earlier to 11:30 (so 11:00-12:00 now violates activity_windows).
    upd_sched = client.put(
        f"{BASE}/{tid}/schedule",
        json={
            "origin_city": "TP.HCM",
            "transport_only_days": [1],
            "fixed_events": [
                *_overnight_3day_payload()["fixed_events"][:3],
                {
                    "event_id": "return-01",
                    "event_type": "RETURN_TRANSPORT",
                    "title": "Xe về sớm",
                    "start_at": "2027-01-12T11:30:00+07:00",
                    "end_at": "2027-01-12T18:30:00+07:00",
                },
            ],
        },
        headers=_headers(),
    )
    assert upd_sched.status_code == 200, upd_sched.text

    res = client.post(
        f"{BASE}/{tid}/resolve-conflict",
        json={"notification_id": notif["notification_id"], "item_id": day3_item_id, "accept_alternative": True},
        headers=_headers(),
    )
    assert res.status_code == 409, res.text
    # Item remains p2 (out-of-window replacement was NOT applied).
    assert client.get(f"{BASE}/{tid}", headers=_headers()).json()["days"][2]["items"][0]["place_id"] == "p2"


def test_s22_concurrent_schedule_change_during_ai_generate_returns_409(env, monkeypatch):
    """S22: Concurrent schedule modification while AI generate is awaiting Gemini returns 409 CONCURRENT_MODIFICATION."""
    client, Factory, _ = env
    created = client.post(BASE, json=_overnight_3day_payload(), headers=_headers())
    assert created.status_code == 201, created.text
    tid = created.json()["trip_id"]

    def mutating_gemini(req: httpx.Request):
        # Simulate another request modifying fixed_events & revision while Gemini is running.
        with Factory() as other_db:
            t = other_db.get(Trip, tid)
            meta = dict(t.budget_breakdown or {})
            sched = dict(meta["_schedule"])
            sched["origin_city"] = "Hà Nội"
            meta["_schedule"] = sched
            meta["_revision"] = int(meta.get("_revision", 1)) + 1
            t.budget_breakdown = meta
            other_db.commit()
        return _gemini_ok([
            {"day_number": 1, "stops": []},
            {"day_number": 2, "stops": [{"place_id": "p1", "start_time": "08:00", "end_time": "09:30", "ai_reason": "A."}]},
            {"day_number": 3, "stops": [{"place_id": "p3", "start_time": "09:00", "end_time": "10:30", "ai_reason": "B."}]},
        ])

    _install_mock_gemini(monkeypatch, mutating_gemini)
    res = client.post(f"{BASE}/{tid}/generate", json={"notes": "Tạo lịch"}, headers=_headers())
    assert res.status_code == 409, res.text
    assert res.json()["detail"]["code"] == "CONCURRENT_MODIFICATION"
    # Newer schedule change ("Hà Nội") was NOT overwritten.
    latest = client.get(f"{BASE}/{tid}", headers=_headers()).json()
    assert latest["origin_city"] == "Hà Nội"


def test_s23_gemini_timeout_preserves_existing_itinerary_and_schedule(env, monkeypatch):
    """S23: Gemini timeout returns 503 and preserves existing itinerary and schedule metadata."""
    monkeypatch.setattr(planning_service.settings, "PLANNING_FALLBACK_ENABLED", False)
    client, _, _ = env

    async def no_sleep(_s):
        return None

    monkeypatch.setattr(planning_service.asyncio, "sleep", no_sleep)
    _install_mock_gemini(
        monkeypatch,
        lambda req: _gemini_ok([
            {"day_number": 1, "stops": []},
            {"day_number": 2, "stops": [{"place_id": "p1", "start_time": "08:00", "end_time": "09:30", "ai_reason": "Giữ."}]},
            {"day_number": 3, "stops": [{"place_id": "p3", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Giữ."}]},
        ]),
    )
    trip = client.post(BASE + "/generate", json=_overnight_3day_payload(), headers=_headers()).json()
    tid = trip["trip_id"]

    def timeout(req: httpx.Request):
        raise httpx.ReadTimeout("timeout", request=req)

    _install_mock_gemini(monkeypatch, timeout)
    res = client.post(f"{BASE}/{tid}/generate", json={"notes": "Thử lại"}, headers=_headers())
    assert res.status_code == 503, res.text

    after = client.get(f"{BASE}/{tid}", headers=_headers()).json()
    assert len(after["days"]) == 3
    assert after["days"][1]["items"][0]["place_id"] == "p1"
    assert after["transport_only_days"] == [1]
    assert len(after["fixed_events"]) == 4


def test_s24_old_trip_without_schedule_metadata_reads_cleanly(env):
    """S24: Historical trip stored without _schedule metadata reads cleanly without mutating old data."""
    client, Factory, _ = env
    with Factory() as db:
        old_trip = Trip(
            id="legacy-trip-01",
            owner_id="owner",
            title="Chuyến cũ",
            destination_city="Đà Lạt",
            start_date=datetime(2026, 12, 10, 0, 0),
            end_date=datetime(2026, 12, 10, 0, 0),
            total_budget=1000000,
            budget_breakdown={"food": 250000.0, "_revision": 2},
            invite_code="TW-LEG0001",
            status="ACTIVE",
        )
        db.add(old_trip)
        db.flush()
        db.add(TripMember(trip_id=old_trip.id, user_id="owner", role="OWNER"))
        db.add(Itinerary(trip_id=old_trip.id, place_id="p1", day_number=1, order_index=0, start_time="09:00", end_time="10:30", status="PENDING"))
        db.commit()

    res = client.get(f"{BASE}/legacy-trip-01", headers=_headers())
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["trip_id"] == "legacy-trip-01"
    assert data["origin_city"] is None
    assert data["transport_only_days"] == []
    assert data["fixed_events"] == []
    assert data["activity_windows"] is None
    assert data["days"][0]["items"][0]["place_id"] == "p1"

    # Verify DB metadata was NOT silently mutated on read.
    with Factory() as db:
        t = db.get(Trip, "legacy-trip-01")
        assert "_schedule" not in t.budget_breakdown


def test_s25_cross_year_api_trip_generation(env, monkeypatch):
    """S25 (API): Cross-year trip (2026-12-31 -> 2027-01-02) calculates exact calendar dates."""
    client, _, _ = env
    _install_mock_gemini(
        monkeypatch,
        lambda req: _gemini_ok([
            {"day_number": 1, "stops": []},
            {"day_number": 2, "stops": [{"place_id": "p1", "start_time": "08:00", "end_time": "09:30", "ai_reason": "Năm mới."}]},
            {"day_number": 3, "stops": [{"place_id": "p3", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Ngày 2/1."}]},
        ]),
    )
    payload = {
        "origin_city": "TP.HCM",
        "destination": "Đà Lạt",
        "start_date": "2026-12-31",
        "end_date": "2027-01-02",
        "budget": 2000000,
        "fixed_events": [
            {
                "event_id": "nye-bus",
                "event_type": "OUTBOUND_TRANSPORT",
                "title": "Xe đêm giao thừa",
                "start_at": "2026-12-31T22:00:00+07:00",
                "end_at": "2027-01-01T06:00:00+07:00",
            }
        ],
    }
    res = client.post(BASE + "/generate", json=payload, headers=_headers())
    assert res.status_code == 201, res.text
    data = res.json()
    assert [d["date"] for d in data["days"]] == ["2026-12-31", "2027-01-01", "2027-01-02"]
    assert data["transport_only_days"] == [1]


def test_s26_all_transport_only_trip_api_no_gemini_no_fake_places(env, monkeypatch):
    """S26 (API): Trip with ALL days transport-only skips Gemini/Weather/Maps, creates 0 fake places, and applies cleanly."""
    client, Factory, state = env
    _install_mock_gemini(monkeypatch, lambda req: pytest.fail("Gemini must not be called for all-transport-only trip"))

    payload = {
        "origin_city": "TP.HCM",
        "destination": "Đà Lạt",
        "start_date": "2027-01-10",
        "end_date": "2027-01-11",
        "budget": 1000000,
        "transport_only_days": [1, 2],
        "fixed_events": [
            {
                "event_id": "transit-1",
                "event_type": "OUTBOUND_TRANSPORT",
                "title": "Di chuyển chặng dài",
                "start_at": "2027-01-10T08:00:00+07:00",
                "end_at": "2027-01-11T16:00:00+07:00",
            }
        ],
    }
    res = client.post(BASE + "/generate", json=payload, headers=_headers())
    assert res.status_code == 201, res.text
    data = res.json()
    tid = data["trip_id"]
    assert data["scheduling_status"] == "TRANSPORT_ONLY_TRIP"
    assert data["transport_only_days"] == [1, 2]
    assert len(data["days"]) == 2
    assert all(d["day_type"] == "TRANSPORT_ONLY" and d["items"] == [] and d["weather_forecast"] is None for d in data["days"])
    assert state["weather_calls"] == 0
    assert state["route_calls"] == 0
    with Factory() as db:
        assert db.query(Itinerary).filter(Itinerary.trip_id == tid).count() == 0

    applied = client.post(f"{BASE}/{tid}/apply", json={}, headers=_headers())
    assert applied.status_code == 200, applied.text
    assert applied.json()["status"] == "ACTIVE"
    assert len(applied.json()["days"]) == 2


def test_s27_s28_schedule_authorization_and_metadata_preservation(env, monkeypatch):
    """S27 + S28: Outsider cannot read/edit schedule (404), member cannot edit (403); updating schedule preserves revision/warnings/budget."""
    client, _, _ = env
    _install_mock_gemini(
        monkeypatch,
        lambda req: _gemini_ok([
            {"day_number": 1, "stops": []},
            {"day_number": 2, "stops": [{"place_id": "p1", "start_time": "08:00", "end_time": "09:30", "ai_reason": "Ngày 2."}]},
            {"day_number": 3, "stops": [{"place_id": "p3", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Ngày 3."}]},
        ]),
    )
    created = client.post(BASE + "/generate", json=_overnight_3day_payload(), headers=_headers()).json()
    tid = created["trip_id"]
    invite_code = client.post(f"{BASE}/{tid}/invite", json={}, headers=_headers()).json()["invite_code"]
    assert client.post(f"{BASE}/join/{invite_code}", json={}, headers=_headers("member")).status_code == 200

    before = client.get(f"{BASE}/{tid}", headers=_headers()).json()
    rev_before = before["revision"]
    warnings_before = before["feasibility_warnings"]
    budget_before = before["budget_summary"]

    new_sched_body = {
        "origin_city": "Cần Thơ",
        "transport_only_days": [1],
        "fixed_events": _overnight_3day_payload()["fixed_events"],
    }

    # S27: Outsider blocked from reading (404) and updating schedule (404); member blocked from updating (403).
    assert client.get(f"{BASE}/{tid}", headers=_headers("outsider")).status_code == 404
    assert client.put(f"{BASE}/{tid}/schedule", json=new_sched_body, headers=_headers("outsider")).status_code == 404
    assert client.put(f"{BASE}/{tid}/schedule", json=new_sched_body, headers=_headers("member")).status_code == 403

    # S28: Owner updates schedule -> revision increments, warnings & budget summary preserved intact!
    updated = client.put(f"{BASE}/{tid}/schedule", json=new_sched_body, headers=_headers())
    assert updated.status_code == 200, updated.text
    after = updated.json()
    assert after["origin_city"] == "Cần Thơ"
    assert after["revision"] == rev_before + 1
    assert after["feasibility_warnings"] == warnings_before
    assert after["budget_summary"] == budget_before
    assert len(after["days"]) == 3
