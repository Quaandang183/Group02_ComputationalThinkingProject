"""End-to-end FastAPI + SQLite integration tests for BE-03 (L01-L40 API coverage).

Completely offline on in-memory SQLite with mocked Gemini/Weather/Maps.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import trip_routes as trips
from app.api.culture_routes import router as culture_router
from app.api.dependencies import get_current_user
from app.database.connection import Base, get_db
from app.database.models import Itinerary, Place, Trip, TripMember, User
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
    return httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {
                        "parts": [
                            {"text": json.dumps({"status": "draft", "plan": {"days": days}, "failure": None}, ensure_ascii=False)}
                        ]
                    },
                }
            ]
        },
    )


def _install_mock_gemini(monkeypatch, handler):
    monkeypatch.setattr(planning_service.settings, "GEMINI_API_KEY", "mock-be03-key")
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
                avg_duration_mins=60, ticket_price=120000.0, is_indoor=True, verification_status="verified", rating_score=4.8,
            ),
            Place(
                id="p2", name="Vườn hoa Đà Lạt", city="Đà Lạt", category="Thiên nhiên",
                address="Đà Lạt", latitude=11.941, longitude=108.441, open_time="06:00", close_time="22:00",
                avg_duration_mins=60, ticket_price=50000.0, is_indoor=False, verification_status="verified", rating_score=4.7,
            ),
            Place(
                id="h_dl_1", name="Nhà Gió Homestay", city="Đà Lạt", category="Stay / Wooden Cabin Homestay",
                address="Phường 11, Đà Lạt", latitude=11.954, longitude=108.489, open_time="06:00", close_time="23:00",
                avg_duration_mins=60, ticket_price=None, is_indoor=True, verification_status="verified", rating_score=4.9,
            ),
            Place(
                id="h_dl_2", name="The Kupid Hill Homestay", city="Đà Lạt", category="Stay / Boutique Glass Homestay",
                address="Phường 3, Đà Lạt", latitude=11.928, longitude=108.441, open_time="06:00", close_time="23:00",
                avg_duration_mins=60, ticket_price=None, is_indoor=True, verification_status="verified", rating_score=4.8,
            ),
            Place(
                id="h_dl_3", name="Eco Mountain Resort", city="Đà Lạt", category="Stay / Eco Mountain Resort & Bungalow",
                address="Đà Lạt", latitude=11.930, longitude=108.445, open_time="06:00", close_time="23:00",
                avg_duration_mins=60, ticket_price=None, is_indoor=True, verification_status="verified", rating_score=4.7,
            ),
            Place(
                id="h_dl_4", name="Homestay Xa Trung Tâm", city="Đà Lạt", category="Homestay",
                address="Đà Lạt", latitude=12.010, longitude=108.520, open_time="06:00", close_time="23:00",
                avg_duration_mins=60, ticket_price=None, is_indoor=True, verification_status="verified", rating_score=4.5,
            ),
            Place(
                id="h_hn_1", name="Khách sạn Hoàn Kiếm", city="Hà Nội", category="hotel",
                address="Hà Nội", latitude=21.028, longitude=105.852, open_time="06:00", close_time="23:00",
                avg_duration_mins=60, ticket_price=None, is_indoor=True, verification_status="verified", rating_score=5.0,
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

    async def fake_forecast(lat, lng, start, end):
        out = []
        cur = start
        while cur <= end:
            out.append({
                "date": cur.isoformat(),
                "available": True,
                "rain_probability_percent": 15.0,
                "min_temperature_c": 15.0,
                "max_temperature_c": 23.0,
                "summary": "nắng nhẹ",
            })
            cur += timedelta(days=1)
        return out

    async def fake_route(origin, destination, mode="driving"):
        return {
            "distance_km": 2.4,
            "duration_mins": 8,
            "source": "haversine_estimate",
            "verified": False,
            "traffic_status": "UNKNOWN",
            "traffic_delay_mins": None,
        }

    _FrozenDatetime.current = datetime(2027, 1, 12, 13, 30, tzinfo=TZ)
    monkeypatch.setattr(trips, "datetime", _FrozenDatetime)
    monkeypatch.setattr(trips, "get_daily_forecast", fake_forecast)
    monkeypatch.setattr(trips, "get_route", fake_route)

    with TestClient(app) as client:
        yield client, Factory
    engine.dispose()


def _mixed_mode_logistics_payload(expected_revision: int | None = None) -> dict:
    """Outbound bus (overnight) + Return flight + 2-night homestay (2 rooms, 4 guests)."""
    body = {
        "origin_city": "TP.HCM",
        "accommodation_required": True,
        "transportation": [
            {
                "transport_id": "out-bus-1",
                "direction": "OUTBOUND",
                "transport_mode": "BUS",
                "provider_name": "Nhà xe người dùng tự nhập",
                "departure_location": "Bến xe Miền Đông",
                "arrival_location": "Bến xe Liên tỉnh Đà Lạt",
                "arrival_latitude": 11.925,
                "arrival_longitude": 108.445,
                "meeting_location": "Cổng 2 Bến xe Miền Đông",
                "meeting_at": "2027-01-10T21:00:00+07:00",
                "departure_at": "2027-01-10T22:00:00+07:00",
                "arrival_at": "2027-01-11T06:00:00+07:00",
                "passenger_count": 4,
                "price_per_person": 300000,
                "booking_status": "CONFIRMED",
            },
            {
                "transport_id": "ret-flight-1",
                "direction": "RETURN",
                "transport_mode": "FLIGHT",
                "departure_location": "Sân bay Liên Khương",
                "arrival_location": "Sân bay Tân Sơn Nhất",
                "departure_at": "2027-01-12T15:00:00+07:00",
                "arrival_at": "2027-01-12T16:10:00+07:00",
                "passenger_count": 4,
                "price_per_person": 300000,
                "booking_status": "NOT_BOOKED",
            },
        ],
        "accommodations": [
            {
                "accommodation_id": "stay-dl-1",
                "place_id": "h_dl_1",
                "accommodation_type": "HOMESTAY",
                "name": "Nhà Gió Homestay",
                "checkin_at": "2027-01-11T14:00:00+07:00",
                "checkout_at": "2027-01-12T12:00:00+07:00",
                "room_count": 2,
                "guest_count": 4,
                "price_per_room_per_night": 500000,
                "booking_status": "PENDING",
            }
        ],
    }
    if expected_revision is not None:
        body["expected_revision"] = expected_revision
    return body


def test_l01_legacy_trip_without_logistics_reads_cleanly(env):
    """L01: Old trip without _logistics metadata reads cleanly via detail and /logistics."""
    client, Factory = env
    with Factory() as db:
        t = Trip(
            id="old-trip-be03",
            owner_id="owner",
            title="Chuyến cũ",
            destination_city="Đà Lạt",
            start_date=datetime(2027, 1, 10, 0, 0),
            end_date=datetime(2027, 1, 10, 0, 0),
            total_budget=1000000,
            budget_breakdown={"_revision": 1},
            invite_code="TW-OLD0003",
            status="DRAFT",
        )
        db.add(t)
        db.flush()
        db.add(TripMember(trip_id=t.id, user_id="owner", role="OWNER"))
        db.commit()

    detail = client.get(f"{BASE}/old-trip-be03", headers=_headers())
    assert detail.status_code == 200
    assert detail.json()["logistics"]["transportation"] == []
    assert detail.json()["logistics"]["accommodations"] == []
    assert detail.json()["budget_summary"]["estimate_scope"] == "known_ticket_costs_only"

    logi = client.get(f"{BASE}/old-trip-be03/logistics", headers=_headers())
    assert logi.status_code == 200
    assert logi.json()["bookings"] == []
    assert len(logi.json()["accommodation_suggestions"]) == 3


def test_l02_day_trip_without_accommodation_required(env):
    """L02: Day trip with accommodation_required=False and empty accommodations creates no lodging booking tasks."""
    client, _ = env
    res = client.post(
        BASE,
        json={
            "origin_city": "Bảo Lộc",
            "destination": "Đà Lạt",
            "start_date": "2027-01-10",
            "end_date": "2027-01-10",
            "budget": 1000000,
            "num_people": 2,
            "accommodation_required": False,
            "transportation": [
                {
                    "transport_id": "moto-out",
                    "direction": "OUTBOUND",
                    "transport_mode": "MOTORBIKE",
                    "departure_at": "2027-01-10T06:00:00+07:00",
                    "arrival_at": "2027-01-10T08:30:00+07:00",
                    "booking_status": "NOT_REQUIRED",
                    "price_per_person": 0,
                }
            ],
            "accommodations": [],
        },
        headers=_headers(),
    )
    assert res.status_code == 201, res.text
    data = res.json()
    assert data["logistics"]["accommodation_required"] is False
    assert data["logistics"]["accommodations"] == []
    assert not any("Đặt phòng" in c["label"] for c in data["checklist"])
    assert data["budget_summary"]["known_transport_total"] == 0.0
    assert data["budget_summary"]["has_unknown_costs"] is False


def test_l03_l16_l17_l29_l30_l37_mixed_bus_flight_sync_no_dup_reopen_and_preserve_be02(env):
    """L03/L16/L17/L29/L30/L37: Outbound bus + return flight, sync fixed_events without duplicates, reopen fresh DB session, preserve BE-02 manual events & warnings."""
    client, Factory = env
    # Create trip with a manual BE-02 PERSONAL_BLOCK and pre-existing warning.
    created = client.post(
        BASE,
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-01-10",
            "end_date": "2027-01-12",
            "budget": 5000000,
            "num_people": 4,
            "fixed_events": [
                {
                    "event_id": "manual-lunch-block",
                    "event_type": "PERSONAL_BLOCK",
                    "title": "Ăn trưa cùng người thân",
                    "start_at": "2027-01-11T11:30:00+07:00",
                    "end_at": "2027-01-11T12:30:00+07:00",
                }
            ],
        },
        headers=_headers(),
    )
    assert created.status_code == 201, created.text
    tid = created.json()["trip_id"]

    # Seed an existing warning in metadata to verify L37 preservation.
    with Factory() as db:
        t = db.get(Trip, tid)
        meta = dict(t.budget_breakdown or {})
        meta["_warnings"] = [{"warning_id": "w_keep", "type": "FEASIBILITY", "severity": "MEDIUM", "title": "Giữ nguyên", "message": "Cảnh báo cũ", "suggestion": "Xem lại"}]
        t.budget_breakdown = meta
        db.commit()

    # First PUT /logistics (L03 + L16)
    first = client.put(f"{BASE}/{tid}/logistics", json=_mixed_mode_logistics_payload(expected_revision=1), headers=_headers())
    assert first.status_code == 200, first.text
    d1 = first.json()
    assert d1["revision"] == 2
    assert d1["transport_only_days"] == [1]
    event_ids_1 = [e["event_id"] for e in d1["fixed_events"]]
    # L30: manual BE-02 event preserved alongside deterministic logi:* events.
    assert "manual-lunch-block" in event_ids_1
    assert "logi:meeting:out-bus-1" in event_ids_1
    assert "logi:transport:out-bus-1" in event_ids_1
    assert "logi:transport:ret-flight-1" in event_ids_1
    assert "logi:checkin:stay-dl-1" in event_ids_1
    assert "logi:checkout:stay-dl-1" in event_ids_1
    # L03: Flight triggers ID/luggage checklist item.
    assert any(c["checklist_id"] == "logi_docs_flight" for c in d1["checklist"])
    # L37: Old feasibility warning preserved.
    assert any(w["warning_id"] == "w_keep" for w in d1["feasibility_warnings"])

    # L16 + L17: Update bus time and save AGAIN -> updates fixed_events in-place with ZERO duplicates!
    updated_payload = _mixed_mode_logistics_payload(expected_revision=2)
    updated_payload["transportation"][0]["arrival_at"] = "2027-01-11T07:00:00+07:00"
    second = client.put(f"{BASE}/{tid}/logistics", json=updated_payload, headers=_headers())
    assert second.status_code == 200, second.text
    d2 = second.json()
    event_ids_2 = [e["event_id"] for e in d2["fixed_events"]]
    assert len(event_ids_2) == len(set(event_ids_2))
    assert set(event_ids_2) == set(event_ids_1)
    assert d2["days"][1]["activity_windows"][0]["start_time"] == "07:00"

    # L29: Re-open from a brand-new DB session & GET /logistics.
    with Factory() as fresh_db:
        stored = fresh_db.get(Trip, tid)
        assert "_logistics" in stored.budget_breakdown
        assert "_schedule" in stored.budget_breakdown
    logi_get = client.get(f"{BASE}/{tid}/logistics", headers=_headers())
    assert logi_get.status_code == 200
    lg = logi_get.json()
    assert len(lg["transportation"]) == 2
    assert lg["transportation"][0]["transport_mode"] == "BUS"
    assert lg["transportation"][1]["transport_mode"] == "FLIGHT"
    assert lg["accommodations"][0]["place_id"] == "h_dl_1"
    # Transfer check reports unverified warning (never fabricates verified routing).
    assert any(c["leg"] == "arrival_to_accommodation" and c["verified"] is False and c["warning"] for c in lg["transfer_checks"])


def test_l14_external_user_provided_stay_never_mutates_places_table(env):
    """L14 (API): User-provided accommodation is saved with USER_PROVIDED source and never inserts into places table."""
    client, Factory = env
    with Factory() as db:
        places_before = db.query(Place).count()

    created = client.post(
        BASE,
        json={"destination": "Phú Quốc", "start_date": "2027-01-10", "end_date": "2027-01-12", "budget": 4000000},
        headers=_headers(),
    )
    assert created.status_code == 201
    tid = created.json()["trip_id"]

    # City with no lodging data returns empty suggestions + clear note.
    empty_logi = client.get(f"{BASE}/{tid}/logistics", headers=_headers()).json()
    assert empty_logi["accommodation_suggestions"] == []
    assert empty_logi["accommodation_suggestions_note"] is not None

    # Save user-provided stay -> succeeds without mutating shared places table.
    put_res = client.put(
        f"{BASE}/{tid}/logistics",
        json={
            "accommodations": [
                {
                    "accommodation_id": "custom-stay",
                    "accommodation_type": "HOMESTAY",
                    "name": "Homestay Nhà Người Quen",
                    "address": "Dương Đông, Phú Quốc",
                    "room_count": 1,
                    "nights": 2,
                    "price_per_room_per_night": None,
                    "booking_status": "NOT_BOOKED",
                }
            ]
        },
        headers=_headers(),
    )
    assert put_res.status_code == 200, put_res.text
    stay = put_res.json()["logistics"]["accommodations"][0]
    assert stay["data_source"] == "USER_PROVIDED"
    assert stay["place_id"] is None
    with Factory() as db:
        assert db.query(Place).count() == places_before


def test_l18_l19_transport_time_change_conflict_and_late_checkin_boundary(env, monkeypatch):
    """L18/L19: Changing return transport to collide with itinerary rejects with 409 (preserving itinerary); late check-in never shifts past return transport."""
    client, _ = env
    _install_mock_gemini(
        monkeypatch,
        lambda req: _gemini_ok([
            {"day_number": 1, "stops": []},
            {"day_number": 2, "stops": [{"place_id": "p1", "start_time": "08:00", "end_time": "09:30", "ai_reason": "Sáng ngày 2."}]},
            {"day_number": 3, "stops": [{"place_id": "p2", "start_time": "13:00", "end_time": "14:40", "ai_reason": "Trước giờ bay."}]},
        ]),
    )
    created = client.post(
        BASE + "/generate",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-01-10",
            "end_date": "2027-01-12",
            "budget": 5000000,
            "num_people": 4,
            "transportation": _mixed_mode_logistics_payload()["transportation"],
            "accommodations": _mixed_mode_logistics_payload()["accommodations"],
        },
        headers=_headers(),
    )
    assert created.status_code == 201, created.text
    tid = created.json()["trip_id"]
    applied = client.post(f"{BASE}/{tid}/apply", json={}, headers=_headers())
    assert applied.status_code == 200, applied.text
    day3_item = applied.json()["days"][2]["items"][0]

    # L18: Move return flight earlier to 13:30 (collides with 13:00-14:40 p2) -> HTTP 409, itinerary NOT deleted!
    bad_logi = _mixed_mode_logistics_payload()
    bad_logi["transportation"][1]["departure_at"] = "2027-01-12T13:30:00+07:00"
    bad_logi["transportation"][1]["arrival_at"] = "2027-01-12T14:40:00+07:00"
    conflict = client.put(f"{BASE}/{tid}/logistics", json=bad_logi, headers=_headers())
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["detail"]["code"] == "LOGISTICS_SCHEDULE_CONFLICT"
    assert len(conflict.json()["detail"]["affected_items"]) == 1
    assert client.get(f"{BASE}/{tid}", headers=_headers()).json()["days"][2]["items"][0]["place_id"] == "p2"

    # L19: Late check-in at 13:30 (30m late -> would push 14:40 to 15:10 past 15:00 flight) -> does NOT shift!
    _FrozenDatetime.current = datetime(2027, 1, 12, 13, 30, tzinfo=TZ)
    ci = client.post(
        f"{BASE}/{tid}/items/{day3_item['item_id']}/checkin",
        json={"latitude": 11.941, "longitude": 108.441, "accuracy_meters": 10},
        headers=_headers(),
    )
    assert ci.status_code == 200, ci.text
    assert ci.json()["checked_in"] is True
    assert ci.json()["schedule_adjusted"] is False
    assert client.get(f"{BASE}/{tid}", headers=_headers()).json()["days"][2]["items"][0]["end_time"] == "14:40"


def test_l20_l21_l22_l23_booking_patch_and_checklist_preserved_across_regenerate(env, monkeypatch):
    """L20/L21/L22/L23: Booking PATCH updates checklist; user items and checked state survive regenerate."""
    client, Factory = env
    _install_mock_gemini(
        monkeypatch,
        lambda req: _gemini_ok([
            {"day_number": 1, "stops": []},
            {"day_number": 2, "stops": [{"place_id": "p1", "start_time": "08:00", "end_time": "09:30", "ai_reason": "Ngày 2."}]},
            {"day_number": 3, "stops": [{"place_id": "p2", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Ngày 3."}]},
        ]),
    )
    created = client.post(
        BASE + "/generate",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-01-10",
            "end_date": "2027-01-12",
            "budget": 5000000,
            "num_people": 4,
            "transportation": _mixed_mode_logistics_payload()["transportation"],
            "accommodations": _mixed_mode_logistics_payload()["accommodations"],
        },
        headers=_headers(),
    )
    assert created.status_code == 201, created.text
    tid = created.json()["trip_id"]

    # Add a personal checklist item and mark a system item checked in DB.
    with Factory() as db:
        t = db.get(Trip, tid)
        items = list(t.checklist_items or [])
        items[0] = {**items[0], "checked": True}
        items.append({"checklist_id": "personal_meds", "label": "Mang thuốc cá nhân", "category": "Cá nhân", "checked": True, "source": "USER"})
        t.checklist_items = items
        db.commit()

    # PATCH return flight to CONFIRMED -> removes booking task for ret-flight-1.
    p1 = client.patch(
        f"{BASE}/{tid}/bookings/ret-flight-1",
        json={"booking_status": "CONFIRMED", "expected_revision": 1},
        headers=_headers(),
    )
    assert p1.status_code == 200, p1.text
    assert p1.json()["booking"]["booking_status"] == "CONFIRMED"
    assert p1.json()["booking"]["booking_status_source"] == "USER_CONFIRMED"
    assert not any(c["checklist_id"] == "logi_book_transport_ret-flight-1" for c in p1.json()["checklist"])

    # PATCH stay to CANCELLED -> reopens stay booking task unchecked.
    p2 = client.patch(
        f"{BASE}/{tid}/bookings/stay-dl-1",
        json={"booking_status": "CANCELLED", "expected_revision": 2},
        headers=_headers(),
    )
    assert p2.status_code == 200, p2.text
    rebook_stay = next(c for c in p2.json()["checklist"] if c["checklist_id"] == "logi_book_stay_stay-dl-1")
    assert "đã hủy" in rebook_stay["label"] and rebook_stay["checked"] is False

    # L22 + L23: Regenerate DRAFT plan -> preserves personal item, checked state, and logistics tasks!
    regen = client.post(f"{BASE}/{tid}/generate", json={"notes": "Tạo lại"}, headers=_headers())
    assert regen.status_code == 200, regen.text
    cl = regen.json()["checklist"]
    assert any(c["checklist_id"] == "personal_meds" and c["checked"] is True for c in cl)
    assert any(c["label"] == "Giấy tờ tùy thân" and c["checked"] is True for c in cl)
    assert any(c["checklist_id"] == "logi_book_stay_stay-dl-1" for c in cl)


def test_l24_l25_l26_l27_l28_l38_permissions_concurrency_stale_revision_and_rollback(env, monkeypatch):
    """L24/L25/L26/L27/L28/L38: Owner allowed, member 403 on write / 200 on read, outsider 404, stale revision 409, DB error rollback."""
    client, _ = env
    created = client.post(
        BASE,
        json={"origin_city": "TP.HCM", "destination": "Đà Lạt", "start_date": "2027-01-10", "end_date": "2027-01-12", "budget": 5000000, "num_people": 4},
        headers=_headers(),
    )
    assert created.status_code == 201
    tid = created.json()["trip_id"]
    invite = client.post(f"{BASE}/{tid}/invite", json={}, headers=_headers()).json()["invite_code"]
    assert client.post(f"{BASE}/join/{invite}", json={}, headers=_headers("member")).status_code == 200

    # L24: Owner updates logistics cleanly.
    rev = client.get(f"{BASE}/{tid}", headers=_headers()).json()["revision"]
    r_owner = client.put(f"{BASE}/{tid}/logistics", json=_mixed_mode_logistics_payload(expected_revision=rev), headers=_headers())
    assert r_owner.status_code == 200, r_owner.text

    # L25: Member can read GET /logistics (200), forbidden from PUT /logistics (403) and PATCH /bookings (403).
    assert client.get(f"{BASE}/{tid}/logistics", headers=_headers("member")).status_code == 200
    assert client.put(f"{BASE}/{tid}/logistics", json=_mixed_mode_logistics_payload(), headers=_headers("member")).status_code == 403
    assert client.patch(f"{BASE}/{tid}/bookings/ret-flight-1", json={"booking_status": "CONFIRMED"}, headers=_headers("member")).status_code == 403

    # L26: Outsider gets 404 on GET/PUT /logistics and PATCH /bookings.
    assert client.get(f"{BASE}/{tid}/logistics", headers=_headers("outsider")).status_code == 404
    assert client.put(f"{BASE}/{tid}/logistics", json=_mixed_mode_logistics_payload(), headers=_headers("outsider")).status_code == 404
    assert client.patch(f"{BASE}/{tid}/bookings/ret-flight-1", json={"booking_status": "CONFIRMED"}, headers=_headers("outsider")).status_code == 404

    # L27 + L38: Stale expected_revision rejected with HTTP 409 CONCURRENT_MODIFICATION.
    stale_put = client.put(f"{BASE}/{tid}/logistics", json=_mixed_mode_logistics_payload(expected_revision=rev), headers=_headers())
    assert stale_put.status_code == 409 and stale_put.json()["detail"]["code"] == "CONCURRENT_MODIFICATION"
    stale_patch = client.patch(f"{BASE}/{tid}/bookings/ret-flight-1", json={"booking_status": "CONFIRMED", "expected_revision": rev}, headers=_headers())
    assert stale_patch.status_code == 409 and stale_patch.json()["detail"]["code"] == "CONCURRENT_MODIFICATION"

    # L28: DB commit failure rolls back cleanly without partial write.
    before_rev = client.get(f"{BASE}/{tid}", headers=_headers()).json()["revision"]
    orig_commit = Session.commit

    def fail_commit(self):
        raise OperationalError("COMMIT", {}, Exception("simulated db failure"))

    monkeypatch.setattr(Session, "commit", fail_commit)
    err_res = client.patch(f"{BASE}/{tid}/bookings/ret-flight-1", json={"booking_status": "CONFIRMED"}, headers=_headers())
    monkeypatch.setattr(Session, "commit", orig_commit)
    assert err_res.status_code == 500
    after = client.get(f"{BASE}/{tid}/logistics", headers=_headers()).json()
    assert after["revision"] == before_rev
    assert after["transportation"][1]["booking_status"] == "NOT_BOOKED"


def test_l33_l35_l36_end_to_end_exact_4880000_no_actual_double_count_and_no_live_http(env, monkeypatch):
    """L33/L35/L36: End-to-end 4,880,000 budget, Expense never added to known_estimated_total, zero real HTTP calls."""
    client, _ = env
    # Install strict network guard (L36) while keeping MockTransport allowed only for mock Gemini.
    _install_mock_gemini(
        monkeypatch,
        lambda req: _gemini_ok([
            {"day_number": 1, "stops": []},
            {"day_number": 2, "stops": [{"place_id": "p1", "start_time": "08:00", "end_time": "09:30", "ai_reason": "Vé 120k x 4 = 480k."}]},
            {"day_number": 3, "stops": []},
        ]),
    )
    # 2-night homestay (Jan 10 -> Jan 12: 2 nights * 2 rooms * 500,000 = 2,000,000), outbound 300k*4, return 300k*4, tickets 120k*4 = 480k.
    payload = {
        "origin_city": "TP.HCM",
        "destination": "Đà Lạt",
        "start_date": "2027-01-10",
        "end_date": "2027-01-12",
        "budget": 5000000,
        "num_people": 4,
        "transport_only_days": [1, 3],
        "transportation": [
            {"transport_id": "out", "direction": "OUTBOUND", "transport_mode": "BUS", "departure_at": "2027-01-10T22:00:00+07:00", "arrival_at": "2027-01-11T06:00:00+07:00", "passenger_count": 4, "price_per_person": 300000, "booking_status": "CONFIRMED"},
            {"transport_id": "ret", "direction": "RETURN", "transport_mode": "BUS", "departure_at": "2027-01-12T08:00:00+07:00", "arrival_at": "2027-01-12T16:00:00+07:00", "passenger_count": 4, "price_per_person": 300000, "booking_status": "CONFIRMED"},
        ],
        "accommodations": [
            {"accommodation_id": "stay-2n", "place_id": "h_dl_1", "name": "Nhà Gió Homestay", "room_count": 2, "guest_count": 4, "nights": 2, "price_per_room_per_night": 500000, "booking_status": "CONFIRMED"},
        ],
    }
    res = client.post(BASE + "/generate", json=payload, headers=_headers())
    assert res.status_code == 201, res.text
    tid = res.json()["trip_id"]
    bs = res.json()["budget_summary"]
    assert bs["known_transport_total"] == 2400000.0
    assert bs["known_accommodation_total"] == 2000000.0
    assert bs["known_ticket_total"] == 480000.0
    assert bs["known_estimated_total"] == 4880000.0
    assert bs["remaining_budget"] == 120000.0

    # Block ALL httpx network sends now (L36) and run expenses + GET /logistics + GET /trip.
    async def forbid_network(self, request, *args, **kwargs):
        raise AssertionError(f"Unexpected live HTTP request to {request.url}")

    monkeypatch.setattr(_REAL_ASYNC_CLIENT, "send", forbid_network)

    # Add an actual Expense of 1,200,000 -> must NOT double-count into known_estimated_total (L35).
    exp = client.post(
        f"{BASE}/{tid}/expenses",
        json={"title": "Tiền vé xe thực tế", "amount": 1200000, "category": "transport"},
        headers=_headers(),
    )
    assert exp.status_code == 201, exp.text
    detail = client.get(f"{BASE}/{tid}", headers=_headers()).json()
    assert detail["budget_summary"]["known_estimated_total"] == 4880000.0
    assert detail["budget_summary"]["actual_expenses_total"] == 1200000.0
    assert client.get(f"{BASE}/{tid}/logistics", headers=_headers()).status_code == 200


def test_task9_be02_review_items_schedule_revision_and_origin_without_times(env):
    """Task 9 #1 & #2: PUT /schedule does not bump revision on no-op; origin_city without times reports needs_transport_schedule."""
    client, _ = env
    created = client.post(
        BASE,
        json={"origin_city": "TP.HCM", "destination": "Đà Lạt", "start_date": "2027-01-10", "end_date": "2027-01-12", "budget": 2000000},
        headers=_headers(),
    ).json()
    tid = created["trip_id"]
    assert created["revision"] == 1
    assert created["logistics"]["completeness"]["needs_transport_schedule"] is True
    assert created["logistics"]["completeness"]["has_verified_transport_schedule"] is False

    # No-op PUT /schedule keeps revision unchanged; real change increments revision.
    noop = client.put(f"{BASE}/{tid}/schedule", json={"origin_city": "TP.HCM", "fixed_events": []}, headers=_headers())
    assert noop.status_code == 200 and noop.json()["revision"] == 1
    real = client.put(f"{BASE}/{tid}/schedule", json={"origin_city": "Cần Thơ", "fixed_events": []}, headers=_headers())
    assert real.status_code == 200 and real.json()["revision"] == 2
