"""BE05.2 Group D regression tests — Smart Notice & Replanning (D01–D08)."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from app.api import trip_routes
from app.core.security import create_access_token, get_password_hash
from app.database.models import ActivityCheckin, Itinerary, Notification, Place, Trip, TripMember, User
from app.modules.planning.logistics_service import LOGISTICS_META_KEY


def _future_weekday(target_weekday: int, min_days_ahead: int = 3) -> date:
    """Return a future date >= min_days_ahead days from today matching target_weekday (0=Mon..6=Sun)."""
    d = date.today() + timedelta(days=min_days_ahead)
    while d.weekday() != target_weekday:
        d += timedelta(days=1)
    return d


def _make_user(db_session, email: str, name: str = "User Test") -> tuple[User, dict[str, str]]:
    user = User(email=email, full_name=name, hashed_password=get_password_hash("TestPass123!"))
    db_session.add(user)
    db_session.commit()
    token = create_access_token({"sub": user.id})
    return user, {"Authorization": f"Bearer {token}"}


def _mock_route_and_rain(monkeypatch, visit_day: date, rain_prob: float = 85.0):
    async def fake_route(origin, dest, mode="driving"):
        return {
            "distance_km": 1.5,
            "duration_mins": 8,
            "source": "tomtom_routes",
            "verified": True,
            "traffic_status": "NORMAL",
            "traffic_delay_mins": 0,
        }

    async def fake_weather(lat, lng, start_d, end_d):
        return [
            {
                "date": visit_day.isoformat(),
                "available": True,
                "rain_probability_percent": rain_prob,
                "min_temperature_c": 16.0,
                "max_temperature_c": 22.0,
                "summary": "mưa rào",
            }
        ]

    monkeypatch.setattr(trip_routes, "get_route", fake_route)
    monkeypatch.setattr(trip_routes, "get_daily_forecast", fake_weather)


def _setup_active_trip(db_session, owner: User, trip_date: date, places: list[Place], stop_place_id: str, *, extra_meta: dict | None = None, checklist: list | None = None) -> tuple[Trip, Itinerary]:
    for p in places:
        db_session.add(p)
    meta = {"_party_size": 2, "_revision": 1, "_finance_revision": 3}
    if extra_meta:
        meta.update(extra_meta)
    trip = Trip(
        owner_id=owner.id,
        title="Đà Lạt Smart Notice Test",
        destination_city="Đà Lạt",
        start_date=datetime.combine(trip_date, datetime.min.time()),
        end_date=datetime.combine(trip_date, datetime.min.time()),
        total_budget=3000000.0,
        status="ACTIVE",
        invite_code="SN052001",
        budget_breakdown=meta,
        checklist_items=checklist or [],
    )
    db_session.add(trip)
    db_session.flush()
    db_session.add(TripMember(trip_id=trip.id, user_id=owner.id, role="OWNER"))
    item = Itinerary(
        trip_id=trip.id,
        place_id=stop_place_id,
        day_number=1,
        order_index=0,
        start_time="09:00",
        end_time="11:00",
        status="PENDING",
        estimated_cost=100000.0,
    )
    db_session.add(item)
    db_session.commit()
    return trip, item


# D01. Rain >= 70% finds open verified indoor replacement with valid GPS
def test_d01_rain_suggests_open_verified_indoor_with_gps(client, db_session, monkeypatch):
    tuesday = _future_weekday(1)
    _mock_route_and_rain(monkeypatch, tuesday, rain_prob=85.0)
    owner, headers = _make_user(db_session, "d01@example.com")

    outdoor = Place(
        id="p_out", name="Đồi Thông", city="Đà Lạt", category="Nature",
        latitude=11.940, longitude=108.440, open_time="07:00", close_time="18:00",
        ticket_price=50000.0, is_indoor=False, weather_suitability="Ngoài trời", verification_status="verified",
    )
    indoor_ok = Place(
        id="p_in_ok", name="Bảo Tàng Lâm Đồng", city="Đà Lạt", category="Culture",
        latitude=11.942, longitude=108.442, open_time="08:00", close_time="17:00",
        ticket_price=40000.0, is_indoor=True, weather_suitability="Trong nhà", verification_status="verified",
    )
    trip, item = _setup_active_trip(db_session, owner, tuesday, [outdoor, indoor_ok], "p_out")

    r = client.post(f"/api/v1/trips/{trip.id}/notices/refresh", headers=headers)
    assert r.status_code == 200
    assert r.json()["created"] == 1

    notifs = client.get(f"/api/v1/notifications?trip_id={trip.id}", headers=headers).json()["notifications"]
    assert len(notifs) == 1
    assert notifs[0]["action_required"] is True
    assert notifs[0]["conflict_payload"]["suggested_place"]["place_id"] == "p_in_ok"
    assert notifs[0]["conflict_payload"]["verified"] is True


# D02. Indoor candidate that is CLOSED on Tuesday is skipped; open indoor candidate chosen
def test_d02_closed_indoor_candidate_rejected(client, db_session, monkeypatch):
    tuesday = _future_weekday(1)
    _mock_route_and_rain(monkeypatch, tuesday, rain_prob=90.0)
    owner, headers = _make_user(db_session, "d02@example.com")

    outdoor = Place(
        id="p_out2", name="Vườn Hoa", city="Đà Lạt", category="Nature",
        latitude=11.940, longitude=108.440, open_time="07:00", close_time="18:00",
        ticket_price=50000.0, is_indoor=False, weather_suitability="Ngoài trời", verification_status="verified",
    )
    # Closer & higher-rated indoor place, but CLOSED on Tuesday!
    indoor_closed_tue = Place(
        id="p_in_closed", name="Quán Đóng Thứ Ba", city="Đà Lạt", category="Cà phê",
        latitude=11.9401, longitude=108.4401, open_time=None, close_time=None,
        opening_schedule={
            "status": "weekly_variable",
            "days": {
                "mon": {"state": "OPEN", "closed": False, "shifts": [{"open": "08:00", "close": "17:00", "overnight": False}]},
                "tue": {"state": "CLOSED", "closed": True, "shifts": []},
            },
        },
        ticket_price=30000.0, is_indoor=True, weather_suitability="Trong nhà", rating_score=5.0, verification_status="verified",
    )
    indoor_open_tue = Place(
        id="p_in_open", name="Quán Mở Thứ Ba", city="Đà Lạt", category="Cà phê",
        latitude=11.945, longitude=108.445, open_time="08:00", close_time="17:00",
        ticket_price=40000.0, is_indoor=True, weather_suitability="Trong nhà", rating_score=4.2, verification_status="verified",
    )
    trip, _ = _setup_active_trip(db_session, owner, tuesday, [outdoor, indoor_closed_tue, indoor_open_tue], "p_out2")

    r = client.post(f"/api/v1/trips/{trip.id}/notices/refresh", headers=headers)
    assert r.status_code == 200
    notifs = client.get(f"/api/v1/notifications?trip_id={trip.id}", headers=headers).json()["notifications"]
    assert notifs[0]["conflict_payload"]["suggested_place"]["place_id"] == "p_in_open"


# D03. Indoor candidate missing GPS or with (0,0) is rejected as replacement
def test_d03_missing_gps_indoor_candidate_rejected(client, db_session, monkeypatch):
    wednesday = _future_weekday(2)
    _mock_route_and_rain(monkeypatch, wednesday, rain_prob=80.0)
    owner, headers = _make_user(db_session, "d03@example.com")

    outdoor = Place(
        id="p_out3", name="Thác Nước", city="Đà Lạt", category="Nature",
        latitude=11.940, longitude=108.440, open_time="07:00", close_time="18:00",
        ticket_price=50000.0, is_indoor=False, weather_suitability="Ngoài trời", verification_status="verified",
    )
    indoor_no_gps = Place(
        id="p_in_nogps", name="Trong Nhà Thiếu GPS", city="Đà Lạt", category="Culture",
        latitude=None, longitude=None, open_time="08:00", close_time="17:00",
        ticket_price=30000.0, is_indoor=True, weather_suitability="Trong nhà", verification_status="verified",
    )
    indoor_zero_gps = Place(
        id="p_in_zero", name="Trong Nhà GPS 0,0", city="Đà Lạt", category="Culture",
        latitude=0.0, longitude=0.0, open_time="08:00", close_time="17:00",
        ticket_price=30000.0, is_indoor=True, weather_suitability="Trong nhà", verification_status="verified",
    )
    trip, _ = _setup_active_trip(db_session, owner, wednesday, [outdoor, indoor_no_gps, indoor_zero_gps], "p_out3")

    r = client.post(f"/api/v1/trips/{trip.id}/notices/refresh", headers=headers)
    assert r.status_code == 200
    notifs = client.get(f"/api/v1/notifications?trip_id={trip.id}", headers=headers).json()["notifications"]
    assert len(notifs) == 1
    assert notifs[0]["action_required"] is False
    assert notifs[0]["conflict_payload"]["suggested_place"] is None
    assert notifs[0]["conflict_payload"]["verified"] is False


# D04. No suitable candidate returns clear notice without fabricating any place
def test_d04_no_suitable_candidate_returns_clear_message(client, db_session, monkeypatch):
    wednesday = _future_weekday(2)
    _mock_route_and_rain(monkeypatch, wednesday, rain_prob=88.0)
    owner, headers = _make_user(db_session, "d04@example.com")

    outdoor = Place(
        id="p_out4", name="Hồ Tuyền Lâm", city="Đà Lạt", category="Nature",
        latitude=11.90, longitude=108.43, open_time="07:00", close_time="18:00",
        ticket_price=0.0, is_indoor=False, weather_suitability="Ngoài trời", verification_status="verified",
    )
    # Only an excluded indoor place exists -> MUST NOT be suggested!
    excluded_indoor = Place(
        id="p_excl", name="Ngoài Đà Lạt", city="Đà Lạt", category="Culture",
        latitude=11.901, longitude=108.431, open_time="08:00", close_time="17:00",
        ticket_price=0.0, is_indoor=True, verification_status="excluded_non_dalat",
    )
    trip, _ = _setup_active_trip(db_session, owner, wednesday, [outdoor, excluded_indoor], "p_out4")

    r = client.post(f"/api/v1/trips/{trip.id}/notices/refresh", headers=headers)
    assert r.status_code == 200
    notifs = client.get(f"/api/v1/notifications?trip_id={trip.id}", headers=headers).json()["notifications"]
    assert notifs[0]["action_required"] is False
    assert notifs[0]["conflict_payload"]["suggested_place"] is None
    assert "Hồ Tuyền Lâm" in notifs[0]["message"]


# D05, D06, D08. Unconfirmed proposal doesn't mutate trip; stale apply -> 409; valid apply preserves logistics/checklist/finance_revision
def test_d05_d06_d08_proposal_safety_stale_409_and_preserve_metadata(client, db_session, monkeypatch):
    wednesday = _future_weekday(2)
    _mock_route_and_rain(monkeypatch, wednesday, rain_prob=85.0)
    owner, headers = _make_user(db_session, "d05@example.com")

    outdoor = Place(
        id="p_out5", name="Đồi Chè", city="Đà Lạt", category="Nature",
        latitude=11.940, longitude=108.440, open_time="07:00", close_time="18:00",
        ticket_price=50000.0, is_indoor=False, weather_suitability="Ngoài trời", verification_status="verified",
    )
    indoor_ok = Place(
        id="p_in5", name="Dinh Bảo Đại", city="Đà Lạt", category="Culture",
        latitude=11.941, longitude=108.441, open_time="08:00", close_time="17:00",
        ticket_price=40000.0, is_indoor=True, weather_suitability="Trong nhà", verification_status="verified",
    )
    logistics_meta = {
        LOGISTICS_META_KEY: {
            "version": 1,
            "transportation": [
                {"transport_id": "out-1", "direction": "OUTBOUND", "transport_mode": "BUS", "booking_status": "CONFIRMED", "total_cost": "600000.00"},
            ],
            "accommodations": [
                {"accommodation_id": "stay-1", "name": "Homestay Xinh", "booking_status": "CONFIRMED", "room_count": 2, "nights": 2, "total_cost": "1800000.00"},
            ],
            "accommodation_required": True,
        }
    }
    custom_checklist = [
        {"checklist_id": "chk_1", "label": "Giấy tờ tùy thân", "category": "Chuẩn bị", "checked": True, "source": "SYSTEM"},
        {"checklist_id": "chk_custom_99", "label": "Mang sạc dự phòng", "category": "Tự thêm", "checked": True, "source": "USER", "is_custom": True},
    ]
    trip, item = _setup_active_trip(db_session, owner, wednesday, [outdoor, indoor_ok], "p_out5", extra_meta=logistics_meta, checklist=custom_checklist)

    # Refresh creates proposal
    r = client.post(f"/api/v1/trips/{trip.id}/notices/refresh", headers=headers)
    assert r.status_code == 200
    notif_id = int(client.get(f"/api/v1/notifications?trip_id={trip.id}", headers=headers).json()["notifications"][0]["notification_id"])

    # D05: Unconfirmed proposal MUST NOT mutate itinerary or revision in DB
    db_session.expire_all()
    assert db_session.get(Itinerary, item.id).place_id == "p_out5"
    assert db_session.get(Trip, trip.id).budget_breakdown["_revision"] == 1

    # D06: Stale expected_revision returns 409 and leaves DB untouched
    stale_resp = client.post(
        f"/api/v1/trips/{trip.id}/resolve-conflict",
        headers=headers,
        json={"notification_id": notif_id, "item_id": item.id, "accept_alternative": True, "expected_revision": 99},
    )
    assert stale_resp.status_code == 409
    db_session.expire_all()
    assert db_session.get(Itinerary, item.id).place_id == "p_out5"

    # D08: Valid apply updates item, increments revision, and preserves logistics, confirmed bookings, custom checklist, and _finance_revision!
    ok_resp = client.post(
        f"/api/v1/trips/{trip.id}/resolve-conflict",
        headers=headers,
        json={"notification_id": notif_id, "item_id": item.id, "accept_alternative": True, "expected_revision": 1},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["resolved"] is True

    db_session.expire_all()
    updated_item = db_session.get(Itinerary, item.id)
    updated_trip = db_session.get(Trip, trip.id)
    assert updated_item.place_id == "p_in5"
    assert updated_trip.budget_breakdown["_revision"] == 2
    assert updated_trip.budget_breakdown["_finance_revision"] == 3
    assert updated_trip.budget_breakdown[LOGISTICS_META_KEY]["accommodations"][0]["booking_status"] == "CONFIRMED"
    assert any(c["checklist_id"] == "chk_custom_99" and c["checked"] is True for c in updated_trip.checklist_items)


# D07. Checked-in item cannot be replaced by Smart Notice resolve-conflict
def test_d07_checked_in_item_protected_from_replacement(client, db_session, monkeypatch):
    wednesday = _future_weekday(2)
    _mock_route_and_rain(monkeypatch, wednesday, rain_prob=85.0)
    owner, headers = _make_user(db_session, "d07@example.com")

    outdoor = Place(
        id="p_out7", name="Thung Lũng", city="Đà Lạt", category="Nature",
        latitude=11.940, longitude=108.440, open_time="07:00", close_time="18:00",
        ticket_price=50000.0, is_indoor=False, weather_suitability="Ngoài trời", verification_status="verified",
    )
    indoor_ok = Place(
        id="p_in7", name="Bảo Tàng", city="Đà Lạt", category="Culture",
        latitude=11.941, longitude=108.441, open_time="08:00", close_time="17:00",
        ticket_price=40000.0, is_indoor=True, weather_suitability="Trong nhà", verification_status="verified",
    )
    trip, item = _setup_active_trip(db_session, owner, wednesday, [outdoor, indoor_ok], "p_out7")

    # Generate notice first while PENDING
    client.post(f"/api/v1/trips/{trip.id}/notices/refresh", headers=headers)
    notif_id = int(client.get(f"/api/v1/notifications?trip_id={trip.id}", headers=headers).json()["notifications"][0]["notification_id"])

    # Now user checks in at the item
    db_session.add(ActivityCheckin(itinerary_id=item.id, user_id=owner.id, checkin_lat=11.940, checkin_lng=108.440))
    db_session.commit()

    # Applying the notice now MUST return 409 and NOT modify the checked-in stop
    resp = client.post(
        f"/api/v1/trips/{trip.id}/resolve-conflict",
        headers=headers,
        json={"notification_id": notif_id, "item_id": item.id, "accept_alternative": True},
    )
    assert resp.status_code == 409
    db_session.expire_all()
    assert db_session.get(Itinerary, item.id).place_id == "p_out7"


# Bonus Smart Notice check: weekly closed day triggers closure Smart Notice
def test_smart_notice_triggers_on_weekly_closed_day(client, db_session, monkeypatch):
    tuesday = _future_weekday(1)
    _mock_route_and_rain(monkeypatch, tuesday, rain_prob=10.0)
    owner, headers = _make_user(db_session, "d_closed@example.com")

    closed_tue = Place(
        id="p_tue_closed", name="Anna's Coffee House", city="Đà Lạt", category="Cà phê",
        latitude=11.940, longitude=108.440, open_time=None, close_time=None,
        opening_schedule={
            "status": "weekly_variable",
            "days": {"tue": {"state": "CLOSED", "closed": True, "shifts": []}},
        },
        ticket_price=65000.0, is_indoor=True, weather_suitability="Cả hai", verification_status="verified",
    )
    open_tue = Place(
        id="p_tue_open", name="Cà Phê Mở Cửa", city="Đà Lạt", category="Cà phê",
        latitude=11.941, longitude=108.441, open_time="07:00", close_time="20:00",
        ticket_price=50000.0, is_indoor=True, weather_suitability="Trong nhà", verification_status="verified",
    )
    trip, _ = _setup_active_trip(db_session, owner, tuesday, [closed_tue, open_tue], "p_tue_closed")

    r = client.post(f"/api/v1/trips/{trip.id}/notices/refresh", headers=headers)
    assert r.status_code == 200
    assert r.json()["created"] == 1
    notifs = client.get(f"/api/v1/notifications?trip_id={trip.id}", headers=headers).json()["notifications"]
    assert notifs[0]["action_required"] is True
    assert notifs[0]["conflict_payload"]["suggested_place"]["place_id"] == "p_tue_open"
    assert "Thứ Ba" in notifs[0]["message"]
