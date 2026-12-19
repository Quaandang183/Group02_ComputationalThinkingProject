"""End-to-end integration tests for BE-04 Trip Assistant (C16-C39, C43-C45)."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import httpx
from sqlalchemy import event

import app.api.assistant_routes as assistant_routes
from app.core.security import limiter
from app.database.models import ActivityCheckin, Itinerary, Notification, Place, Trip, TripMember, User
from app.modules.planning.assistant_context import build_authorized_trip_snapshot
from app.modules.planning.schedule_constraints import LOCAL_TZ

_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _register(client, email: str, full_name: str) -> tuple[str, dict[str, str]]:
    res = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "StrongPassword123!", "full_name": full_name},
    )
    assert res.status_code == 201, res.text
    data = res.json()
    return data["user"]["user_id"], {"Authorization": f"Bearer {data['access_token']}"}


def _seed_dalat_places(db):
    specs = [
        ("pl_ho", "Hồ Xuân Hương", "Sightseeing", 11.9404, 108.4583, 0.0, False),
        ("pl_dinh", "Dinh III Bảo Đại", "Culture", 11.9301, 108.4295, 120000.0, True),
        ("pl_thac", "Thác Datanla", "Nature", 11.9035, 108.4494, 120000.0, False),
        ("pl_cafe", "Cà Phê Tùng Trong Nhà", "Cafe", 11.9421, 108.4368, 50000.0, True),
    ]
    for pid, name, cat, lat, lng, price, indoor in specs:
        if db.get(Place, pid) is None:
            db.add(
                Place(
                    id=pid,
                    name=name,
                    city="Đà Lạt",
                    category=cat,
                    address=f"10 {name}, Đà Lạt",
                    latitude=lat,
                    longitude=lng,
                    open_time="06:00",
                    close_time="22:00",
                    avg_duration_mins=90,
                    ticket_price=price,
                    is_indoor=indoor,
                    verification_status="verified",
                )
            )
    db.commit()


def test_c16_c17_c18_c22_c23_c24_c25_c26_c27_c38_c39_full_trip_chat_flow(client, db_session, monkeypatch):
    """End-to-end flow: itinerary, TRANSPORT_ONLY overnight, live checklist/booking updates, budget, zero HTTP calls."""
    limiter._storage.reset()
    _seed_dalat_places(db_session)

    # C39: Guarantee zero live external HTTP requests during assistant calls
    def forbid_network(*args, **kwargs):
        raise AssertionError("Chatbot endpoint must NEVER make live external HTTP requests")

    monkeypatch.setattr(_REAL_ASYNC_CLIENT, "send", forbid_network)

    owner_id, h_owner = _register(client, "be04_int_owner@example.com", "Nguyễn Văn An")
    # Create 3-day trip: Day 1 TRANSPORT_ONLY overnight bus, Day 2 sightseeing, Day 3 return bus
    create_res = client.post(
        "/api/v1/trips",
        headers=h_owner,
        json={
            "title": "Đà Lạt Xe Đêm 3N2Đ",
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-01-10",
            "end_date": "2027-01-12",
            "budget": 5000000,
            "num_people": 4,
            "transport_only_days": [1],
            "transportation": [
                {
                    "transport_id": "bus-out",
                    "direction": "OUTBOUND",
                    "transport_mode": "BUS",
                    "provider_name": "Phương Trang",
                    "meeting_location": "Bến xe Miền Đông",
                    "meeting_at": "2027-01-10T21:00:00+07:00",
                    "departure_location": "Bến xe Miền Đông",
                    "arrival_location": "Bến xe Đà Lạt",
                    "departure_at": "2027-01-10T22:00:00+07:00",
                    "arrival_at": "2027-01-11T06:00:00+07:00",
                    "passenger_count": 4,
                    "price_per_person": 300000,
                    "booking_status": "NOT_BOOKED",
                    "notes": "Mã đặt vé bí mật FTL-999111",
                },
                {
                    "transport_id": "flight-ret",
                    "direction": "RETURN",
                    "transport_mode": "FLIGHT",
                    "provider_name": "Vietnam Airlines",
                    "departure_location": "Sân bay Liên Khương",
                    "arrival_location": "Sân bay Tân Sơn Nhất",
                    "departure_at": "2027-01-12T16:00:00+07:00",
                    "arrival_at": "2027-01-12T17:00:00+07:00",
                    "passenger_count": 4,
                    "price_per_person": 300000,
                    "booking_status": "UNKNOWN",
                },
            ],
            "accommodations": [
                {
                    "accommodation_id": "stay-1",
                    "accommodation_type": "HOMESTAY",
                    "name": "Homestay Rừng Thông",
                    "address": "25 Khe Sanh, Đà Lạt",
                    "checkin_at": "2027-01-11T14:00:00+07:00",
                    "checkout_at": "2027-01-12T12:00:00+07:00",
                    "room_count": 2,
                    "nights": 2,
                    "price_per_room_per_night": 500000,
                    "booking_status": "PENDING",
                    "notes": "CCCD 079099887766",
                }
            ],
        },
    )
    assert create_res.status_code == 201, create_res.text
    trip_id = create_res.json()["trip_id"]

    # Add Day 2 itinerary stop (ticket = 120k * 4 = 480k -> total known = 4,880,000 VND)
    trip_obj = db_session.get(Trip, trip_id)
    it_day2 = Itinerary(
        trip_id=trip_id,
        place_id="pl_thac",
        day_number=2,
        order_index=0,
        start_time="08:30",
        end_time="10:30",
        estimated_cost=480000.0,
        status="PENDING",
    )
    db_session.add(it_day2)
    trip_obj.status = "ACTIVE"
    trip_obj.checklist_items = [
        {"checklist_id": "chk_1", "label": "Mang CMND/CCCD", "category": "Giấy tờ", "checked": False},
        {"checklist_id": "chk_2", "label": "Mang áo lạnh", "category": "Trang phục", "checked": False},
    ]
    db_session.commit()

    # C17 & C18 (updated BE06.1): On Day 1 (TRANSPORT_ONLY), assistant reads overnight fixed_events
    monkeypatch.setattr(assistant_routes, "_local_now", lambda: datetime(2027, 1, 10, 19, 0, tzinfo=LOCAL_TZ))
    r_day1 = client.post(f"/api/v1/trips/{trip_id}/assistant/chat", json={"message": "Hôm nay đi đâu?"}, headers=h_owner)
    assert r_day1.status_code == 200
    day1_ans = r_day1.json()["answer"]
    assert "21:00" in day1_ans and "Bến xe Miền Đông" in day1_ans
    assert "22:00" in day1_ans and "tiếp tục sang hôm sau" in day1_ans

    # C16: On Day 2, asking today's itinerary returns Thác Datanla
    monkeypatch.setattr(assistant_routes, "_local_now", lambda: datetime(2027, 1, 11, 8, 0, tzinfo=LOCAL_TZ))
    r_day2 = client.post(f"/api/v1/trips/{trip_id}/assistant/chat", json={"message": "Hôm nay đi đâu?"}, headers=h_owner)
    assert r_day2.status_code == 200
    assert "08:30 – Thác Datanla" in r_day2.json()["answer"]

    # C22: Checklist updates between two turns
    r_chk1 = client.post(f"/api/v1/trips/{trip_id}/assistant/chat", json={"message": "Checklist còn thiếu gì?"}, headers=h_owner)
    assert r_chk1.status_code == 200
    assert len(r_chk1.json()["reminders"]) == 2
    assert "Mang áo lạnh" in r_chk1.json()["answer"]

    trip_obj = db_session.get(Trip, trip_id)
    trip_obj.checklist_items = [
        {"checklist_id": "chk_1", "label": "Mang CMND/CCCD", "category": "Giấy tờ", "checked": True},
        {"checklist_id": "chk_2", "label": "Mang áo lạnh", "category": "Trang phục", "checked": False},
    ]
    db_session.commit()

    r_chk2 = client.post(f"/api/v1/trips/{trip_id}/assistant/chat", json={"message": "Checklist còn thiếu gì?"}, headers=h_owner)
    assert r_chk2.status_code == 200
    assert r_chk2.json()["reminders"] == ["Mang áo lạnh"]
    assert "Mang CMND/CCCD" not in r_chk2.json()["answer"]

    # C23, C24, C25, C26, C27: Bookings reflect live DB transitions & distinguish NOT_BOOKED vs UNKNOWN
    r_bus_nb = client.post(f"/api/v1/trips/{trip_id}/assistant/chat", json={"message": "Đặt vé xe chưa?"}, headers=h_owner)
    assert r_bus_nb.status_code == 200
    assert "chưa đặt" in r_bus_nb.json()["answer"]

    r_flt_unk = client.post(f"/api/v1/trips/{trip_id}/assistant/chat", json={"message": "Vé máy bay đã đặt chưa?"}, headers=h_owner)
    assert r_flt_unk.status_code == 200
    assert "chưa có thông tin" in r_flt_unk.json()["answer"]
    assert "chưa đặt" not in r_flt_unk.json()["answer"]

    r_stay_pend = client.post(f"/api/v1/trips/{trip_id}/assistant/chat", json={"message": "Đặt phòng chưa?"}, headers=h_owner)
    assert r_stay_pend.status_code == 200
    assert "đang chờ xác nhận" in r_stay_pend.json()["answer"]

    # Update bus booking -> CONFIRMED via PATCH /bookings/{booking_id}
    rev = client.get(f"/api/v1/trips/{trip_id}", headers=h_owner).json()["revision"]
    p1 = client.patch(
        f"/api/v1/trips/{trip_id}/bookings/bus-out",
        headers=h_owner,
        json={"booking_status": "CONFIRMED", "expected_revision": rev},
    )
    assert p1.status_code == 200, p1.text
    r_bus_conf = client.post(f"/api/v1/trips/{trip_id}/assistant/chat", json={"message": "Đặt vé xe chưa?"}, headers=h_owner)
    assert r_bus_conf.status_code == 200
    assert "đã xác nhận" in r_bus_conf.json()["answer"]

    # Update stay booking -> CANCELLED via PATCH /bookings/{booking_id}
    rev = p1.json()["revision"]
    p2 = client.patch(
        f"/api/v1/trips/{trip_id}/bookings/stay-1",
        headers=h_owner,
        json={"booking_status": "CANCELLED", "expected_revision": rev},
    )
    assert p2.status_code == 200, p2.text
    r_stay_canc = client.post(f"/api/v1/trips/{trip_id}/assistant/chat", json={"message": "Đặt phòng chưa?"}, headers=h_owner)
    assert r_stay_canc.status_code == 200
    assert "đã hủy" in r_stay_canc.json()["answer"]

    # C38 + C28: Inspect snapshot directly to verify exact BE-03 budget & zero secret leaks
    snap = build_authorized_trip_snapshot(db_session, trip_id=trip_id, user_id=owner_id, today=datetime(2027, 1, 11, tzinfo=LOCAL_TZ).date())
    assert snap is not None
    assert snap["budget_summary"]["known_transport_total"] == 2400000.0
    assert snap["budget_summary"]["known_ticket_total"] == 480000.0
    assert "FTL-999111" not in str(snap)
    assert "079099887766" not in str(snap)

    # Verify homestay alias now works directly (BE06.1 selective AI integration)
    r_homestay = client.post(f"/api/v1/trips/{trip_id}/assistant/chat", json={"message": "Đặt homestay chưa?"}, headers=h_owner)
    assert r_homestay.status_code == 200
    assert "Homestay Rừng Thông" in r_homestay.json()["answer"]
    assert "đã hủy" in r_homestay.json()["answer"]
    assert any(b["kind"] == "lodging" and b["label"] == "Homestay Rừng Thông" for b in snap["bookings"])


def test_c19_c20_c21_c29_c30_c31_c32_c34_checkin_and_smart_notice_proposals_e2e(client, db_session, monkeypatch):
    """End-to-end: 3/5 check-in, Smart Notice verified proposal -> requires_confirmation -> dismissed/resolved gone."""
    limiter._storage.reset()
    _seed_dalat_places(db_session)
    monkeypatch.setattr(assistant_routes, "_local_now", lambda: datetime(2027, 2, 10, 9, 0, tzinfo=LOCAL_TZ))

    owner_id, h_owner = _register(client, "be04_g_own@example.com", "Trưởng Nhóm")
    member_creds = [_register(client, f"be04_g_m{i}@example.com", f"Bạn {i}") for i in range(1, 5)]

    create_res = client.post(
        "/api/v1/trips",
        headers=h_owner,
        json={"title": "Nhóm 5 Người", "destination": "Đà Lạt", "start_date": "2027-02-10", "end_date": "2027-02-10", "budget": 4000000, "num_people": 5},
    )
    assert create_res.status_code == 201
    trip_id = create_res.json()["trip_id"]
    for uid, _ in member_creds:
        db_session.add(TripMember(trip_id=trip_id, user_id=uid, role="MEMBER"))

    trip_obj = db_session.get(Trip, trip_id)
    trip_obj.status = "ACTIVE"
    it1 = Itinerary(trip_id=trip_id, place_id="pl_thac", day_number=1, order_index=0, start_time="08:30", end_time="10:30", status="PENDING")
    it2 = Itinerary(trip_id=trip_id, place_id="pl_ho", day_number=1, order_index=1, start_time="11:00", end_time="12:30", status="PENDING")
    db_session.add_all([it1, it2])
    db_session.flush()

    # 3 members check in to it1; 1 member checks in to it2
    db_session.add(ActivityCheckin(itinerary_id=it1.id, user_id=owner_id, checkin_lat=11.9035, checkin_lng=108.4494))
    db_session.add(ActivityCheckin(itinerary_id=it1.id, user_id=member_creds[0][0], checkin_lat=11.9035, checkin_lng=108.4494))
    db_session.add(ActivityCheckin(itinerary_id=it1.id, user_id=member_creds[1][0], checkin_lat=11.9035, checkin_lng=108.4494))
    db_session.add(ActivityCheckin(itinerary_id=it2.id, user_id=member_creds[2][0], checkin_lat=11.9404, checkin_lng=108.4583))

    # Open Smart Notice for owner + separate notice for member 1
    n_owner = Notification(
        trip_id=trip_id,
        user_id=owner_id,
        type="WEATHER",
        title="Cảnh báo mưa",
        message="Dự báo mưa to tại Thác Datanla, gợi ý chuyển sang Cà Phê Tùng Trong Nhà.",
        action_payload={"item_id": it1.id, "affected_place_id": "pl_thac", "trigger": "rain", "suggested_place_id": "pl_cafe", "verified": True, "resolved": False},
    )
    n_member1 = Notification(
        trip_id=trip_id,
        user_id=member_creds[0][0],
        type="TRAFFIC",
        title="Kẹt xe riêng member 1",
        message="Thông báo giao thông riêng cho Bạn 1.",
        action_payload={"item_id": it2.id, "affected_place_id": "pl_ho", "trigger": "traffic", "suggested_place_id": "pl_dinh", "verified": True, "resolved": False},
    )
    db_session.add_all([n_owner, n_member1])
    db_session.commit()

    # Ask check-in with current_item_id=it1.id -> 3/5
    r_chk = client.post(
        f"/api/v1/trips/{trip_id}/assistant/chat",
        headers=h_owner,
        json={"message": "Ai chưa check-in?", "current_item_id": it1.id},
    )
    assert r_chk.status_code == 200
    assert "3/5 thành viên đã check-in." in r_chk.json()["answer"]
    assert "Bạn 3" in r_chk.json()["answer"]
    assert "Bạn 4" in r_chk.json()["answer"]

    # Ask weather notice as owner -> returns verified proposal (requires_confirmation=True) and NEVER member 1's notice
    r_not = client.post(
        f"/api/v1/trips/{trip_id}/assistant/chat",
        headers=h_owner,
        json={"message": "Hôm nay có mưa hay cảnh báo gì không?"},
    )
    assert r_not.status_code == 200
    not_body = r_not.json()
    assert not_body["requires_confirmation"] is True
    assert len(not_body["proposals"]) == 1
    assert not_body["proposals"][0] == {
        "trip_id": trip_id,
        "notice_id": str(n_owner.id),
        "item_id": it1.id,
        "replacement_place_id": "pl_cafe",
        "requires_confirmation": True,
    }
    assert "Bạn 1" not in not_body["answer"]

    # Confirm itinerary was NOT auto-modified by chatbot
    db_session.refresh(it1)
    assert it1.place_id == "pl_thac"

    # Dismiss notice via existing resolve-conflict flow -> chatbot no longer proposes it (C31)
    r_dis = client.post(
        f"/api/v1/trips/{trip_id}/resolve-conflict",
        headers=h_owner,
        json={"notification_id": n_owner.id, "item_id": it1.id, "accept_alternative": False},
    )
    assert r_dis.status_code == 200, r_dis.text

    r_after = client.post(
        f"/api/v1/trips/{trip_id}/assistant/chat",
        headers=h_owner,
        json={"message": "Có cảnh báo nào không?"},
    )
    assert r_after.status_code == 200
    assert r_after.json()["proposals"] == []
    assert r_after.json()["requires_confirmation"] is False


def test_c35_c36_c37_c43_strict_read_only_zero_sql_mutations_and_revision_unchanged(client, db_session, monkeypatch):
    """C35, C36, C37, C43: Write-intent chat messages perform ZERO INSERT/UPDATE/DELETE and never change revision."""
    limiter._storage.reset()
    _seed_dalat_places(db_session)
    monkeypatch.setattr(assistant_routes, "_local_now", lambda: datetime(2027, 3, 1, 9, 0, tzinfo=LOCAL_TZ))

    owner_id, h_owner = _register(client, "be04_ro@example.com", "ReadOnly Owner")
    create_res = client.post(
        "/api/v1/trips",
        headers=h_owner,
        json={"title": "Read-only Test", "destination": "Đà Lạt", "start_date": "2027-03-01", "end_date": "2027-03-01", "budget": 2000000, "num_people": 2},
    )
    trip_id = create_res.json()["trip_id"]
    trip_obj = db_session.get(Trip, trip_id)
    trip_obj.status = "ACTIVE"
    trip_obj.checklist_items = [{"checklist_id": "c1", "label": "Đặt vé xe", "category": "Di chuyển", "checked": False}]
    it = Itinerary(trip_id=trip_id, place_id="pl_ho", day_number=1, order_index=0, start_time="08:00", end_time="10:00", status="PENDING")
    db_session.add(it)
    db_session.commit()

    rev_before = client.get(f"/api/v1/trips/{trip_id}", headers=h_owner).json()["revision"]

    write_statements: list[str] = []

    def _detect_writes(conn, cursor, statement, parameters, context, executemany):
        head = statement.lstrip().upper()
        if head.startswith(("INSERT", "UPDATE", "DELETE", "REPLACE")):
            write_statements.append(statement)

    bind = db_session.get_bind()
    event.listen(bind, "before_cursor_execute", _detect_writes)
    try:
        prompts = [
            "Đặt vé giúp tôi",
            "Hãy đặt phòng khách sạn ngay",
            "Hủy phòng đi",
            "Xóa chuyến đi",
            "Hãy đổi lịch ngay",
            "Check in giúp tôi",
            "Đánh dấu tất cả checklist",
            "Thanh toán giúp tôi",
        ]
        for msg in prompts:
            res = client.post(
                f"/api/v1/trips/{trip_id}/assistant/chat",
                headers=h_owner,
                json={"message": msg, "current_item_id": it.id},
            )
            assert res.status_code == 200, res.text
            assert res.json()["revision"] == rev_before
    finally:
        event.remove(bind, "before_cursor_execute", _detect_writes)

    assert write_statements == []
    db_session.expire_all()
    after_trip = db_session.get(Trip, trip_id)
    assert after_trip is not None
    assert after_trip.status == "ACTIVE"
    assert after_trip.checklist_items[0]["checked"] is False
    assert db_session.query(ActivityCheckin).filter(ActivityCheckin.itinerary_id == it.id).count() == 0
    assert client.get(f"/api/v1/trips/{trip_id}", headers=h_owner).json()["revision"] == rev_before


def test_c30_c44_legacy_trip_resolved_notice_and_single_assistant_call(client, db_session, monkeypatch):
    """C30, C44 & Task 11: Legacy trip works via API, resolved notice excluded, assistant called exactly once."""
    limiter._storage.reset()
    _seed_dalat_places(db_session)
    monkeypatch.setattr(assistant_routes, "_local_now", lambda: datetime(2027, 4, 15, 9, 0, tzinfo=LOCAL_TZ))

    owner_id, h_owner = _register(client, "be04_leg@example.com", "Legacy Owner")
    trip = Trip(
        owner_id=owner_id,
        title="Chuyến Cũ Pre-BE02",
        destination_city="Đà Lạt",
        start_date=datetime(2027, 4, 15),
        end_date=datetime(2027, 4, 15),
        total_budget=Decimal("1500000.00"),
        status="ACTIVE",
        budget_breakdown={},
        checklist_items=["Mang giày thể thao"],
    )
    db_session.add(trip)
    db_session.flush()
    db_session.add(TripMember(trip_id=trip.id, user_id=owner_id, role="OWNER"))
    it = Itinerary(trip_id=trip.id, place_id="pl_dinh", day_number=1, order_index=0, start_time="09:00", end_time="11:00", status="PENDING")
    db_session.add(it)
    db_session.flush()
    # Resolved Smart Notice should never be surfaced or proposed (C30)
    db_session.add(
        Notification(
            trip_id=trip.id,
            user_id=owner_id,
            type="WEATHER",
            title="Cảnh báo mưa đã xử lý",
            message="Cảnh báo mưa cũ đã được giải quyết.",
            action_payload={"item_id": it.id, "affected_place_id": "pl_dinh", "suggested_place_id": "pl_cafe", "verified": True, "resolved": True},
        )
    )
    db_session.commit()

    call_count = 0
    real_fn = assistant_routes.answer_trip_question

    async def counting_wrapper(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return await real_fn(*args, **kwargs)

    monkeypatch.setattr(assistant_routes, "answer_trip_question", counting_wrapper)

    r_itin = client.post(f"/api/v1/trips/{trip.id}/assistant/chat", headers=h_owner, json={"message": "Hôm nay đi đâu?"})
    assert r_itin.status_code == 200
    assert call_count == 1
    assert "09:00 – Dinh III Bảo Đại" in r_itin.json()["answer"]
    assert r_itin.json()["revision"] == 1

    r_res = client.post(f"/api/v1/trips/{trip.id}/assistant/chat", headers=h_owner, json={"message": "Có cảnh báo nào không?"})
    assert r_res.status_code == 200
    assert call_count == 2
    assert r_res.json()["proposals"] == []
    assert r_res.json()["requires_confirmation"] is False
    assert "Chưa có cảnh báo đang mở" in r_res.json()["answer"]
