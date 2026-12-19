"""BE06.3 Phase E regression tests: Trip Assistant (Phase D reserves & context) + Dynamic Replanning."""
from __future__ import annotations

import copy
import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.api import assistant_routes, trip_routes
from app.core import security
from app.core.config import settings
from app.database.models import ActivityCheckin, Itinerary, Notification, Place, Trip, TripMember, User
from app.modules.planning import planning_service as ps
from app.modules.planning.feasibility_checker import FeasibilityReport
from app.modules.planning.prompts import PlanDraft
from app.modules.planning.replanning_engine import propose_replacement

LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def _auth_headers(db_session, uid: str, full_name: str) -> dict[str, str]:
    db_session.merge(User(id=uid, email=f"{uid}@tripwise.test", hashed_password="h", full_name=full_name))
    db_session.commit()
    return {"Authorization": f"Bearer {security.create_access_token({'sub': uid})}"}


def _seed_places(db_session) -> None:
    rows = [
        Place(
            id="pe_t_outdoor", name="Vườn Hoa Ngoài Trời", city="Đà Lạt", category="Thiên nhiên",
            latitude=11.9480, longitude=108.4480, open_time="07:30", close_time="17:30",
            ticket_price=100_000, rating_score=4.7, is_indoor=False, tags=["thiên nhiên"],
            verification_status="verified",
        ),
        Place(
            id="pe_t_indoor_generic", name="Khu Giải Trí Trong Nhà", city="Đà Lạt", category="Giải trí",
            latitude=11.9482, longitude=108.4482, open_time="08:00", close_time="20:00",
            ticket_price=80_000, rating_score=4.9, is_indoor=True, tags=["giải trí"],
            verification_status="verified",
        ),
        Place(
            id="pe_t_indoor_culture", name="Bảo Tàng Văn Hóa Đà Lạt", city="Đà Lạt", category="Văn hóa",
            latitude=11.9492, longitude=108.4492, open_time="08:00", close_time="20:00",
            ticket_price=60_000, rating_score=4.7, is_indoor=True, tags=["văn hóa", "bảo tàng", "nghệ thuật"],
            verification_status="verified",
        ),
        Place(
            id="pe_t_food", name="Nhà Hàng Cơm Niêu", city="Đà Lạt", category="Nhà hàng",
            latitude=11.9440, longitude=108.4360, open_time="10:00", close_time="21:30",
            ticket_price=200_000, rating_score=4.8, is_indoor=True, tags=["ẩm thực"],
            verification_status="verified",
        ),
        Place(
            id="pe_t_cafe", name="Cafe Đồi Thông", city="Đà Lạt", category="Cafe",
            latitude=11.9415, longitude=108.4490, open_time="07:00", close_time="21:00",
            ticket_price=50_000, rating_score=4.8, is_indoor=True, tags=["cà phê"],
            verification_status="verified",
        ),
        Place(
            id="pe_t_unknown", name="Quán Chưa Rõ Giá", city="Đà Lạt", category="Cafe",
            latitude=11.9425, longitude=108.4375, open_time="08:00", close_time="21:00",
            ticket_price=None, price_metadata={"price_type": "unknown", "unit": "unknown"},
            rating_score=4.6, is_indoor=True, tags=["cà phê"], verification_status="verified",
        ),
        Place(
            id="pe_t_strict_lb", name="Trải Nghiệm Cận Dưới Chặt", city="Đà Lạt", category="Vui chơi",
            latitude=11.9470, longitude=108.4550, open_time="08:00", close_time="19:00",
            ticket_price=None,
            price_metadata={"price_type": "ticket", "unit": "per_person", "operator": ">", "price_min": 370_000, "price_max": None},
            rating_score=4.6, is_indoor=True, tags=["vui chơi"], verification_status="verified",
        ),
        Place(
            id="pe_t_expensive", name="Khu Vui Chơi Cao Cấp", city="Đà Lạt", category="Vui chơi",
            latitude=11.9481, longitude=108.4481, open_time="08:00", close_time="21:00",
            ticket_price=600_000, rating_score=5.0, is_indoor=True, tags=["vui chơi"],
            verification_status="verified",
        ),
        Place(
            id="pe_t_stay", name="Củi Homestay", city="Đà Lạt", category="Homestay",
            latitude=11.9280, longitude=108.4420, open_time="00:00", close_time="23:59",
            ticket_price=None, rating_score=4.8, is_indoor=True, tags=["lưu trú"],
            verification_status="verified",
        ),
    ]
    for p in rows:
        db_session.merge(p)
    db_session.commit()


def _base_logistics_payload():
    return {
        "transportation": [
            {
                "transport_id": "pt-out", "direction": "OUTBOUND", "transport_mode": "BUS",
                "provider_name": "FUTA Bus Lines", "meeting_location": "Bến xe Miền Tây",
                "meeting_at": "2027-07-10T05:30:00+07:00",
                "departure_location": "Bến xe Miền Tây", "arrival_location": "Bến xe Liên tỉnh Đà Lạt",
                "departure_at": "2027-07-10T06:00:00+07:00", "arrival_at": "2027-07-10T12:00:00+07:00",
                "arrival_latitude": 11.9255, "arrival_longitude": 108.4455,
                "buffer_after_mins": 30, "passenger_count": 4, "price_per_person": 290_000,
                "booking_status": "CONFIRMED",
            },
            {
                "transport_id": "pt-ret", "direction": "RETURN", "transport_mode": "BUS",
                "provider_name": "FUTA Bus Lines", "meeting_location": "Bến xe Liên tỉnh Đà Lạt",
                "meeting_at": "2027-07-12T15:00:00+07:00",
                "departure_location": "Bến xe Liên tỉnh Đà Lạt", "arrival_location": "Bến xe Miền Tây",
                "departure_at": "2027-07-12T15:30:00+07:00", "arrival_at": "2027-07-12T21:30:00+07:00",
                "departure_latitude": 11.9255, "departure_longitude": 108.4455,
                "buffer_before_mins": 30, "passenger_count": 4, "price_per_person": 290_000,
                "booking_status": "NOT_BOOKED",
            },
        ],
        "accommodations": [{
            "accommodation_id": "pt-stay", "place_id": "pe_t_stay", "name": "Củi Homestay",
            "address": "79 Triệu Việt Vương, Đà Lạt", "latitude": 11.9280, "longitude": 108.4420,
            "checkin_at": "2027-07-10T14:00:00+07:00", "checkout_at": "2027-07-12T12:00:00+07:00",
            "room_count": 2, "room_capacity": 2, "guest_count": 4,
            "price_per_room_per_night": 450_000, "booking_status": "CONFIRMED",
        }],
    }


def test_phase_e_e03_assistant_budget_reserves_meal_modes_unknown_and_strict_lower_bound(client, db_session):
    """E03 regression: Trip Assistant honors Phase D-R3 budget_reserves, meal modes, unknown prices & strict > equality."""
    _seed_places(db_session)
    headers = _auth_headers(db_session, "pe_e03_owner", "Minh Khôi")

    # 1. ENVELOPE_MAX (meals_includes_itinerary_food=True): 8.5M budget, 4.12M logistics, 2.9M reserves, 800k restaurant.
    #    Expected expenditure = 6.52M, Allocated = 7.02M, Remaining discretionary = 1.48M (NO meal double-count!).
    r = client.post(
        "/api/v1/trips",
        json={
            "destination": "Đà Lạt", "origin_city": "TP. Hồ Chí Minh",
            "start_date": "2027-07-10", "end_date": "2027-07-12",
            "budget": 8_500_000, "num_people": 4,
            **_base_logistics_payload(),
            "budget_reserves": {
                "meals_vnd": 1_800_000, "local_transport_vnd": 600_000,
                "contingency_vnd": 500_000, "meals_includes_itinerary_food": True,
            },
        },
        headers=headers,
    )
    assert r.status_code == 201, r.text
    tid = r.json()["trip_id"]
    db_session.add(Itinerary(trip_id=tid, place_id="pe_t_food", day_number=2, order_index=0, start_time="12:00", end_time="13:30", status="PENDING"))
    db_session.commit()

    chat = client.post(f"/api/v1/trips/{tid}/assistant/chat", json={"message": "Ngân sách còn bao nhiêu và khoản dự trù thế nào?"}, headers=headers)
    assert chat.status_code == 200, chat.text
    ans = chat.json()["answer"]
    assert "6.520.000" in ans
    assert "7.020.000" in ans
    assert "1.480.000" in ans
    assert "1.800.000" in ans and "600.000" in ans and "500.000" in ans
    assert "gộp đồ ăn" in ans.lower()
    assert "3.580.000" not in ans and "4.380.000" not in ans

    # 2. Switch to ADDITIVE mode (meals_includes_itinerary_food=False): 800k food adds on top -> Allocated = 7.82M, Remaining = 680k.
    r_patch = client.patch(
        f"/api/v1/trips/{tid}/budget-reserves",
        json={"budget_reserves": {"meals_vnd": 1_800_000, "local_transport_vnd": 600_000, "contingency_vnd": 500_000, "meals_includes_itinerary_food": False}},
        headers=headers,
    )
    assert r_patch.status_code == 200, r_patch.text
    ans_add = client.post(f"/api/v1/trips/{tid}/assistant/chat", json={"message": "Còn bao nhiêu tiền?"}, headers=headers).json()["answer"]
    assert "7.820.000" in ans_add and "680.000" in ans_add and "cộng thêm" in ans_add.lower()

    # 3. Switch back to ENVELOPE_MAX and add unknown-priced stop -> NO guaranteed affordability promise!
    assert client.patch(
        f"/api/v1/trips/{tid}/budget-reserves",
        json={"budget_reserves": {"meals_vnd": 1_800_000, "local_transport_vnd": 600_000, "contingency_vnd": 500_000, "meals_includes_itinerary_food": True}},
        headers=headers,
    ).status_code == 200
    unk_row = Itinerary(trip_id=tid, place_id="pe_t_unknown", day_number=2, order_index=1, start_time="15:00", end_time="16:30", status="PENDING")
    db_session.add(unk_row)
    db_session.commit()
    ans_unk = client.post(f"/api/v1/trips/{tid}/assistant/chat", json={"message": "Còn đủ tiền không?"}, headers=headers).json()["answer"]
    assert "tối đa" in ans_unk.lower() and "1.480.000" in ans_unk
    assert "chưa xác định" in ans_unk.lower() or "chưa có thông tin giá" in ans_unk.lower()

    # 4. Strict > lower-bound equality (4.12M + 2.9M + >1.48M = >8.5M) -> MUST report definite overrun!
    db_session.delete(unk_row)
    db_session.add(Itinerary(trip_id=tid, place_id="pe_t_strict_lb", day_number=2, order_index=1, start_time="15:00", end_time="16:30", status="PENDING"))
    db_session.commit()
    ans_lb = client.post(f"/api/v1/trips/{tid}/assistant/chat", json={"message": "Có vượt ngân sách không?"}, headers=headers).json()["answer"]
    assert "chắc chắn vượt ngân sách" in ans_lb.lower()
    assert "tối đa 0" not in ans_lb.lower()


def test_phase_e_e02_assistant_context_before_during_remaining_and_completed(client, db_session, monkeypatch):
    """E02 regression: Trip Assistant answers current day, remaining today schedule, and respects COMPLETED status."""
    _seed_places(db_session)
    headers = _auth_headers(db_session, "pe_e02_owner", "Khánh Linh")
    r = client.post(
        "/api/v1/trips",
        json={
            "destination": "Đà Lạt", "origin_city": "TP. Hồ Chí Minh",
            "start_date": "2027-07-10", "end_date": "2027-07-12",
            "budget": 8_500_000, "num_people": 4,
            **_base_logistics_payload(),
        },
        headers=headers,
    )
    tid = r.json()["trip_id"]
    trip = db_session.get(Trip, tid)
    trip.status = "ACTIVE"
    db_session.add_all([
        Itinerary(trip_id=tid, place_id="pe_t_cafe", day_number=2, order_index=0, start_time="08:00", end_time="09:30", status="PENDING"),
        Itinerary(trip_id=tid, place_id="pe_t_indoor_culture", day_number=2, order_index=1, start_time="10:00", end_time="11:30", status="PENDING"),
        Itinerary(trip_id=tid, place_id="pe_t_food", day_number=2, order_index=2, start_time="12:30", end_time="14:00", status="PENDING"),
    ])
    db_session.commit()

    # Before trip starts
    monkeypatch.setattr(assistant_routes, "_local_now", lambda: datetime(2027, 7, 8, 9, 0, tzinfo=LOCAL_TZ))
    a_before = client.post(f"/api/v1/trips/{tid}/assistant/chat", json={"message": "Hôm nay là ngày thứ mấy?"}, headers=headers).json()["answer"]
    assert "chưa bắt đầu" in a_before.lower() and "10/07/2027" in a_before

    # Midday on Day 2 (10:30 +07:00)
    monkeypatch.setattr(assistant_routes, "_local_now", lambda: datetime(2027, 7, 11, 10, 30, tzinfo=LOCAL_TZ))
    a_day = client.post(f"/api/v1/trips/{tid}/assistant/chat", json={"message": "Hôm nay là ngày thứ mấy?"}, headers=headers).json()["answer"]
    assert "ngày 2/3" in a_day.lower()

    a_rem = client.post(f"/api/v1/trips/{tid}/assistant/chat", json={"message": "Lịch trình còn lại hôm nay?"}, headers=headers).json()["answer"]
    assert "Bảo Tàng Văn Hóa Đà Lạt" in a_rem and "Nhà Hàng Cơm Niêu" in a_rem
    assert "Cafe Đồi Thông" not in a_rem

    # Early COMPLETED trip status while clock is still Day 2
    trip = db_session.get(Trip, tid)
    trip.status = "COMPLETED"
    db_session.commit()
    a_done_next = client.post(f"/api/v1/trips/{tid}/assistant/chat", json={"message": "Hoạt động tiếp theo là gì?"}, headers=headers).json()["answer"]
    assert "đã kết thúc" in a_done_next.lower() and "Nhà Hàng Cơm Niêu" not in a_done_next
    a_done_day = client.post(f"/api/v1/trips/{tid}/assistant/chat", json={"message": "Đang ở ngày mấy?"}, headers=headers).json()["answer"]
    assert "đã kết thúc" in a_done_day.lower()


def test_phase_e_e04_e08_preference_weather_replanning_and_safe_confirmation(client, db_session, monkeypatch):
    """E04 & E08 regression: rain replacement preserves user preferences, budget reserves, read-only proposals & OCC."""
    _seed_places(db_session)
    owner_h = _auth_headers(db_session, "pe_e04_owner", "Minh Châu")
    outsider_h = _auth_headers(db_session, "pe_e04_outsider", "Người Lạ")

    r = client.post(
        "/api/v1/trips",
        json={
            "destination": "Đà Lạt", "origin_city": "TP. Hồ Chí Minh",
            "start_date": "2027-07-10", "end_date": "2027-07-12",
            "budget": 8_500_000, "num_people": 4,
            "travel_style": ["văn hóa", "nghệ thuật"],
            "preferences": ["bảo tàng"],
            **_base_logistics_payload(),
            "budget_reserves": {
                "meals_vnd": 1_800_000, "local_transport_vnd": 600_000,
                "contingency_vnd": 500_000, "meals_includes_itinerary_food": True,
            },
        },
        headers=owner_h,
    )
    assert r.status_code == 201, r.text
    tid = r.json()["trip_id"]
    trip = db_session.get(Trip, tid)
    trip.status = "ACTIVE"
    it_d1 = Itinerary(trip_id=tid, place_id="pe_t_food", day_number=1, order_index=0, start_time="15:30", end_time="17:00", status="PENDING")
    it_d2_0 = Itinerary(trip_id=tid, place_id="pe_t_cafe", day_number=2, order_index=0, start_time="08:00", end_time="09:30", status="PENDING")
    it_d2_1 = Itinerary(trip_id=tid, place_id="pe_t_outdoor", day_number=2, order_index=1, start_time="10:30", end_time="12:00", status="PENDING")
    it_d3 = Itinerary(trip_id=tid, place_id="pe_t_stay", day_number=3, order_index=0, start_time="09:00", end_time="10:00", status="PENDING")
    db_session.add_all([it_d1, it_d2_0, it_d2_1, it_d3])
    db_session.commit()

    async def verified_route(origin, destination, mode="driving"):
        return {"distance_km": 1.1, "duration_mins": 5, "source": "mock_verified", "verified": True, "traffic_status": "NORMAL", "traffic_delay_mins": 0}

    orig_check = trip_routes.check_plan_feasibility

    async def check_with_verified(*args, **kwargs):
        kwargs.setdefault("route_provider", verified_route)
        return await orig_check(*args, **kwargs)

    async def rain_fc(lat, lng, sd, ed):
        return [
            {"date": "2027-07-10", "available": True, "rain_probability_percent": 10},
            {"date": "2027-07-11", "available": True, "rain_probability_percent": 90},
            {"date": "2027-07-12", "available": True, "rain_probability_percent": 10},
        ]

    monkeypatch.setattr(trip_routes, "get_route", verified_route)
    monkeypatch.setattr(trip_routes, "check_plan_feasibility", check_with_verified)
    monkeypatch.setattr(trip_routes, "get_daily_forecast", rain_fc)
    monkeypatch.setattr(assistant_routes, "_local_now", lambda: datetime(2027, 7, 10, 9, 0, tzinfo=LOCAL_TZ))

    # Outsider cannot read assistant or refresh notices
    assert client.post(f"/api/v1/trips/{tid}/assistant/chat", json={"message": "Hôm nay đi đâu?"}, headers=outsider_h).status_code == 404
    assert client.post(f"/api/v1/trips/{tid}/notices/refresh", headers=outsider_h).status_code == 404

    # Refresh weather alert -> MUST pick preference-matched indoor museum (pe_t_indoor_culture), NOT generic or expensive!
    r_ref = client.post(f"/api/v1/trips/{tid}/notices/refresh", headers=owner_h)
    assert r_ref.status_code == 200, r_ref.text
    chat = client.post(f"/api/v1/trips/{tid}/assistant/chat", json={"message": "Có cảnh báo thời tiết không?"}, headers=owner_h).json()
    assert chat["requires_confirmation"] is True
    assert len(chat["proposals"]) == 1
    prop = chat["proposals"][0]
    assert prop["replacement_place_id"] == "pe_t_indoor_culture"

    # Stale expected_revision MUST be rejected with HTTP 409 CONCURRENT_MODIFICATION without mutating DB
    before_meta = copy.deepcopy(db_session.get(Trip, tid).budget_breakdown)
    r_stale = client.post(
        f"/api/v1/trips/{tid}/resolve-conflict",
        json={"notification_id": int(prop["notice_id"]), "item_id": prop["item_id"], "accept_alternative": True, "expected_revision": chat["revision"] + 5},
        headers=owner_h,
    )
    assert r_stale.status_code == 409 and r_stale.json()["error"]["code"] == "CONCURRENT_MODIFICATION"
    db_session.expire_all()
    assert db_session.get(Trip, tid).budget_breakdown == before_meta
    assert db_session.get(Itinerary, it_d2_1.id).place_id == "pe_t_outdoor"

    # Valid explicit confirmation updates ONLY affected stop and preserves reserves
    r_ok = client.post(
        f"/api/v1/trips/{tid}/resolve-conflict",
        json={"notification_id": int(prop["notice_id"]), "item_id": prop["item_id"], "accept_alternative": True, "expected_revision": chat["revision"]},
        headers=owner_h,
    )
    assert r_ok.status_code == 200, r_ok.text
    db_session.expire_all()
    assert db_session.get(Itinerary, it_d2_1.id).place_id == "pe_t_indoor_culture"
    assert db_session.get(Trip, tid).budget_breakdown["_budget_reserves"] == before_meta["_budget_reserves"]


def test_phase_e_replacement_is_verified_missing_stop_price_no_keyerror():
    """Guard FeasibilityReport.replacement_is_verified() against KeyError when _stop_prices lacks target."""
    rep = FeasibilityReport(
        feasible=True, verified=False, issues=[], warnings=[],
        estimated_cost=0.0, route_distance_km=0.0, route_duration_mins=0,
        _stop_verified={(1, 0): True}, _route_verified={(1, 0): True},
        _stop_prices={}, _cost_complete=False,
    )
    assert rep.replacement_is_verified(1, 0, old_ticket_price=100_000) is False


def test_phase_e_r1_1_overnight_remaining_today_timeline():
    """Phase E-R1.1: _remaining_today_answer includes ongoing cross-midnight events, deduplicates continuations,
    excludes exact end time, includes future today stops, excludes completed/cancelled items, and respects COMPLETED."""
    import asyncio
    from app.modules.planning.assistant_service import answer_trip_question

    base_snap = {
        "trip_id": "r1-overnight",
        "trip_status": "ACTIVE",
        "start_date": "2027-07-10",
        "end_date": "2027-07-12",
        "days": [
            {
                "trip_id": "r1-overnight",
                "day_number": 1,
                "date": "2027-07-10",
                "fixed_events": [{
                    "event_id": "ev-overnight-bus",
                    "event_type": "OUTBOUND_TRANSPORT",
                    "title": "Xe giường nằm FUTA",
                    "start_at": "2027-07-10T22:00:00+07:00",
                    "end_at": "2027-07-11T05:30:00+07:00",
                    "start_time": "22:00",
                    "end_time": "24:00",
                    "continues_next_day": True,
                }],
                "items": [],
            },
            {
                "trip_id": "r1-overnight",
                "day_number": 2,
                "date": "2027-07-11",
                "fixed_events": [{
                    "event_id": "ev-overnight-bus",
                    "event_type": "OUTBOUND_TRANSPORT",
                    "title": "Xe giường nằm FUTA",
                    "start_at": "2027-07-10T22:00:00+07:00",
                    "end_at": "2027-07-11T05:30:00+07:00",
                    "start_time": "00:00",
                    "end_time": "05:30",
                    "is_continuation": True,
                }],
                "items": [
                    {"item_id": "it-done", "place_name": "Điểm Đã Xong", "start_time": "08:00", "end_time": "09:00", "status": "COMPLETED"},
                    {"item_id": "it-cancel", "place_name": "Điểm Đã Hủy", "start_time": "09:15", "end_time": "10:00", "status": "CANCELLED"},
                    {"item_id": "it-future", "place_name": "Cafe Sáng Đà Lạt", "start_time": "10:30", "end_time": "12:00", "status": "PENDING"},
                ],
            },
            {
                "trip_id": "r1-overnight",
                "day_number": 3,
                "date": "2027-07-12",
                "fixed_events": [],
                "items": [
                    {"item_id": "it-d3", "place_name": "Điểm Ngày Mai", "start_time": "09:00", "end_time": "10:00", "status": "PENDING"},
                ],
            },
        ],
    }

    async def _ask(snap: dict, dt: datetime) -> str:
        res = await answer_trip_question(
            "r1-overnight", "u1", "Lịch trình còn lại hôm nay?",
            lambda tid, uid: asyncio.sleep(0, result=snap),
            now=dt,
        )
        return res.answer

    # 1. Ongoing overnight event started yesterday (02:00 on Day 2) -> included ONCE + future stop, excludes completed/cancelled/tomorrow!
    ans_0200 = asyncio.run(_ask(base_snap, datetime(2027, 7, 11, 2, 0, tzinfo=LOCAL_TZ)))
    assert "Xe giường nằm FUTA" in ans_0200
    assert ans_0200.count("Xe giường nằm FUTA") == 1  # Deduplicated continuation!
    assert "Cafe Sáng Đà Lạt" in ans_0200
    assert "Điểm Đã Xong" not in ans_0200
    assert "Điểm Đã Hủy" not in ans_0200
    assert "Điểm Ngày Mai" not in ans_0200

    # 2. Exact end time exclusion (05:30 on Day 2) -> overnight bus excluded, future stop remains!
    ans_0530 = asyncio.run(_ask(base_snap, datetime(2027, 7, 11, 5, 30, tzinfo=LOCAL_TZ)))
    assert "Xe giường nằm FUTA" not in ans_0530
    assert "Cafe Sáng Đà Lạt" in ans_0530

    # 3. After all Day 2 events end (12:00 exact) -> no remaining events today!
    ans_1200 = asyncio.run(_ask(base_snap, datetime(2027, 7, 11, 12, 0, tzinfo=LOCAL_TZ)))
    assert "không còn hoạt động nào" in ans_1200.lower()

    # 4. COMPLETED trip status -> returns completed message even at 02:00!
    done_snap = {**base_snap, "trip_status": "COMPLETED"}
    ans_done = asyncio.run(_ask(done_snap, datetime(2027, 7, 11, 2, 0, tzinfo=LOCAL_TZ)))
    assert "đã kết thúc" in ans_done.lower()
    assert "Xe giường nằm FUTA" not in ans_done and "Cafe Sáng Đà Lạt" not in ans_done


def test_phase_e_r1_2_per_person_expenditure_vs_allocation_all_modes(client, db_session):
    """Phase E-R1.2: Per-person budget answer clearly distinguishes expected expenditure vs allocated budget
    across ENVELOPE_MAX, ADDITIVE, exact, range, lower-bound, unknown, strict > equality, legacy, and invalid party_size."""
    import asyncio
    from app.modules.planning.assistant_service import answer_trip_question

    _seed_places(db_session)
    headers = _auth_headers(db_session, "pe_r12_owner", "Đức Anh")

    # 1. End-to-end HTTP D03 ENVELOPE_MAX: expected 6,520,000 (1,630,000/person) vs allocated 7,020,000 (1,755,000/person)
    r = client.post(
        "/api/v1/trips",
        json={
            "destination": "Đà Lạt", "origin_city": "TP. Hồ Chí Minh",
            "start_date": "2027-07-10", "end_date": "2027-07-12",
            "budget": 8_500_000, "num_people": 4,
            **_base_logistics_payload(),
            "budget_reserves": {
                "meals_vnd": 1_800_000, "local_transport_vnd": 600_000,
                "contingency_vnd": 500_000, "meals_includes_itinerary_food": True,
            },
        },
        headers=headers,
    )
    assert r.status_code == 201, r.text
    tid = r.json()["trip_id"]
    db_session.add(Itinerary(trip_id=tid, place_id="pe_t_food", day_number=2, order_index=0, start_time="12:00", end_time="13:30", status="PENDING"))
    db_session.commit()

    ans_env = client.post(f"/api/v1/trips/{tid}/assistant/chat", json={"message": "Chi phí dự kiến mỗi người bao nhiêu?"}, headers=headers).json()["answer"]
    assert "1.630.000" in ans_env and "chưa gồm dự phòng" in ans_env.lower()
    assert "1.755.000" in ans_env and "gồm dự phòng" in ans_env.lower()
    assert "gộp đồ ăn" in ans_env.lower()

    # 2. ADDITIVE mode: 800k food adds on top -> expected 7,320,000 (1,830,000/person), allocated 7,820,000 (1,955,000/person)
    assert client.patch(
        f"/api/v1/trips/{tid}/budget-reserves",
        json={"budget_reserves": {"meals_vnd": 1_800_000, "local_transport_vnd": 600_000, "contingency_vnd": 500_000, "meals_includes_itinerary_food": False}},
        headers=headers,
    ).status_code == 200
    ans_add = client.post(f"/api/v1/trips/{tid}/assistant/chat", json={"message": "Mỗi người bao nhiêu tiền?"}, headers=headers).json()["answer"]
    assert "1.830.000" in ans_add and "1.955.000" in ans_add and "cộng thêm" in ans_add.lower()

    # 3. Direct snapshot checks for range, lower-bound >=, unknown, strict > equality, legacy no-reserves, and invalid party_size
    async def _ask_snap(snap: dict) -> str:
        res = await answer_trip_question(
            snap["trip_id"], "u1", "Chi phí dự kiến mỗi người bao nhiêu?",
            lambda tid_, uid_: asyncio.sleep(0, result=snap),
        )
        return res.answer

    # 3a. Bounded range costs with reserves: exp 6.0M..6.8M (1.5M..1.7M/p), alloc 6.5M..7.3M (1.625M..1.825M/p)
    snap_range = {
        "trip_id": "r12-range", "party_size": 4, "days": [], "transportation": [], "accommodations": [],
        "budget_reserves": {"meals_vnd": 1800000.0, "local_transport_vnd": 600000.0, "contingency_vnd": 500000.0, "meals_includes_itinerary_food": True},
        "budget_summary": {
            "total_budget": 8500000.0, "estimated_min_total": 6500000.0, "estimated_max_total": 7300000.0,
            "expected_expenditure_min_total": 6000000.0, "expected_expenditure_max_total": 6800000.0,
            "allocated_budget_min_total": 6500000.0, "allocated_budget_max_total": 7300000.0,
            "total_reserves_vnd": 2900000.0, "meal_accounting_mode": "ENVELOPE_MAX",
            "has_unknown_costs": False, "has_lower_bound_costs": False, "within_budget_certain": True,
        },
    }
    ans_rng = asyncio.run(_ask_snap(snap_range))
    assert "1.500.000 ₫–1.700.000 ₫" in ans_rng and "1.625.000 ₫–1.825.000 ₫" in ans_rng

    # 3b. Lower-bound >= and unknown costs -> "từ ... trở lên" + uncertainty caveat (NO guaranteed total!)
    snap_lb = {
        **snap_range, "trip_id": "r12-lb",
        "budget_summary": {
            **snap_range["budget_summary"],
            "estimated_max_total": None, "expected_expenditure_max_total": None, "allocated_budget_max_total": None,
            "has_lower_bound_costs": True, "has_unknown_costs": True, "within_budget_certain": None,
        },
    }
    ans_lb = asyncio.run(_ask_snap(snap_lb))
    assert "từ 1.500.000 ₫ trở lên" in ans_lb and "từ 1.625.000 ₫ trở lên" in ans_lb
    assert "chưa phải tổng cuối cùng" in ans_lb.lower()

    # 3c. Strict > lower-bound equality (within_budget_certain == False) -> definite overrun warning!
    snap_strict = {
        **snap_lb, "trip_id": "r12-strict",
        "budget_summary": {
            **snap_lb["budget_summary"],
            "estimated_min_total": 8500000.0, "expected_expenditure_min_total": 8000000.0,
            "allocated_budget_min_total": 8500000.0, "within_budget_certain": False,
        },
    }
    ans_strict = asyncio.run(_ask_snap(snap_strict))
    assert "2.000.000" in ans_strict and "2.125.000" in ans_strict and "chắc chắn vượt ngân sách" in ans_strict.lower()

    # 3d. Legacy no-reserves compatibility
    snap_legacy = {
        "trip_id": "r12-legacy", "party_size": 4, "days": [], "transportation": [{"direction": "OUTBOUND", "booking_status": "CONFIRMED"}],
        "accommodations": [],
        "budget_summary": {
            "total_budget": 8500000.0, "known_estimated_total": 4120000.0,
            "estimated_min_total": 4120000.0, "estimated_max_total": 4120000.0,
            "has_unknown_costs": False, "has_lower_bound_costs": False, "within_budget_certain": True,
        },
    }
    ans_leg = asyncio.run(_ask_snap(snap_legacy))
    assert "1.030.000 ₫" in ans_leg and "chưa gồm dự phòng" not in ans_leg.lower()

    # 3e. Missing or invalid party_size -> honest fallback, never crashes or fabricates!
    for bad_party in (None, 0, -2, True, "four"):
        snap_bad_p = {**snap_range, "trip_id": "r12-badp", "party_size": bad_party, "members": []}
        ans_bp = asyncio.run(_ask_snap(snap_bad_p))
        assert "chưa xác định được số lượng thành viên" in ans_bp.lower()
