"""Unit tests for BE-04 authorized snapshot builder & proposal validator (C15, C17-C21, C28-C34, C38, C40, C44)."""
from __future__ import annotations

import asyncio
from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import event

from app.core.security import get_password_hash
from app.database.models import (
    ActivityCheckin,
    Expense,
    Itinerary,
    Notification,
    Place,
    Trip,
    TripMember,
    User,
)
from app.modules.planning.assistant_context import (
    InvalidCurrentItemError,
    build_authorized_trip_snapshot,
    validate_assistant_proposals,
)
from app.modules.planning.assistant_service import AssistantProposal, answer_trip_question
from app.modules.planning.logistics_service import (
    LOGISTICS_META_KEY,
    LOGISTICS_META_VERSION,
    build_logistics_fixed_events,
    normalize_accommodations,
    normalize_transport_legs,
)
from app.modules.planning.schedule_constraints import (
    SCHEDULE_META_KEY,
    resolve_trip_schedule,
)


def _mk_user(db, email: str, full_name: str) -> User:
    u = User(email=email, hashed_password=get_password_hash("StrongPass123!"), full_name=full_name)
    db.add(u)
    db.flush()
    return u


def _mk_place(db, pid: str, name: str, *, city: str = "Đà Lạt", price: float | None = 60000.0, verified: str = "verified", indoor: bool = False) -> Place:
    p = Place(
        id=pid,
        name=name,
        city=city,
        category="Sightseeing" if not indoor else "Cafe",
        address=f"123 Đường {name}, {city}",
        latitude=11.9404,
        longitude=108.4583,
        open_time="07:00",
        close_time="21:00",
        avg_duration_mins=90,
        ticket_price=price,
        is_indoor=indoor,
        verification_status=verified,
    )
    db.add(p)
    db.flush()
    return p


def _mk_trip(db, owner: User, *, start_d: date = date(2027, 1, 10), end_d: date = date(2027, 1, 12), budget: float = 5000000.0, meta: dict | None = None, checklist: list | None = None) -> Trip:
    trip = Trip(
        owner_id=owner.id,
        title="Đà Lạt BE-04 Snapshot Test",
        destination_city="Đà Lạt",
        start_date=datetime(start_d.year, start_d.month, start_d.day),
        end_date=datetime(end_d.year, end_d.month, end_d.day),
        total_budget=Decimal(str(budget)),
        status="ACTIVE",
        budget_breakdown=meta if meta is not None else {},
        checklist_items=checklist if checklist is not None else [],
    )
    db.add(trip)
    db.flush()
    db.add(TripMember(trip_id=trip.id, user_id=owner.id, role="OWNER"))
    db.flush()
    return trip


def test_c15_wrong_trip_snapshot_rejected(db_session):
    """C15: assistant_service rejects a snapshot whose trip_id does not match requested trip_id."""
    owner = _mk_user(db_session, "c15@example.com", "Owner C15")
    trip_a = _mk_trip(db_session, owner)
    trip_b = _mk_trip(db_session, owner)
    db_session.commit()

    async def wrong_loader(req_trip_id: str, req_user_id: str):
        return build_authorized_trip_snapshot(db_session, trip_id=trip_b.id, user_id=req_user_id)

    with pytest.raises(LookupError):
        asyncio.run(answer_trip_question(trip_a.id, owner.id, "Hôm nay đi đâu?", wrong_loader))


def test_c17_c18_transport_only_day_and_overnight_events_in_snapshot(db_session):
    """C17 & C18: Snapshot preserves TRANSPORT_ONLY day 1 with fixed_events, overnight split, and zero fake stops."""
    owner = _mk_user(db_session, "c17@test.local", "Minh Anh")
    p1 = _mk_place(db_session, "p_c17_1", "Hồ Xuân Hương")
    start_d, end_d = date(2027, 1, 10), date(2027, 1, 12)

    legs = normalize_transport_legs(
        [
            {
                "transport_id": "bus-out",
                "direction": "OUTBOUND",
                "transport_mode": "BUS",
                "provider_name": "Nhà xe Thành Bưởi",
                "departure_location": "Bến xe Miền Đông",
                "arrival_location": "Bến xe Liên Tỉnh Đà Lạt",
                "meeting_location": "Cổng 2 Bến xe Miền Đông",
                "meeting_at": "2027-01-10T21:00:00+07:00",
                "departure_at": "2027-01-10T22:00:00+07:00",
                "arrival_at": "2027-01-11T06:00:00+07:00",
                "passenger_count": 4,
                "price_per_person": 300000,
                "booking_status": "CONFIRMED",
                "notes": "PNR=SECRET-XYZ-999 CCCD=079123456789 SĐT=0909123456",
            },
            {
                "transport_id": "bus-ret",
                "direction": "RETURN",
                "transport_mode": "BUS",
                "departure_at": "2027-01-12T15:00:00+07:00",
                "arrival_at": "2027-01-12T22:00:00+07:00",
                "passenger_count": 4,
                "price_per_person": 300000,
                "booking_status": "NOT_BOOKED",
            },
        ],
        start_date=start_d,
        end_date=end_d,
        default_party_size=4,
    )
    stays = normalize_accommodations(
        [
            {
                "accommodation_id": "stay-1",
                "accommodation_type": "HOMESTAY",
                "name": "Homestay Đồi Thông",
                "address": "12 Đống Đa, Đà Lạt",
                "checkin_at": "2027-01-11T14:00:00+07:00",
                "checkout_at": "2027-01-12T12:00:00+07:00",
                "room_count": 2,
                "nights": 1,
                "price_per_room_per_night": 500000,
                "booking_status": "PENDING",
                "notes": "Mã đặt phòng AGODA-88888 thẻ visa 4111-xxxx",
            }
        ],
        start_date=start_d,
        end_date=end_d,
        default_party_size=4,
    )
    fixed_events = build_logistics_fixed_events(legs, stays, start_date=start_d, end_date=end_d)
    schedule = resolve_trip_schedule(
        start_date=start_d,
        end_date=end_d,
        origin_city="TP.HCM",
        fixed_events=fixed_events,
        transport_only_days=[1],
    )
    meta = {
        "_revision": 3,
        "_party_size": 4,
        SCHEDULE_META_KEY: schedule.to_storage_meta(),
        LOGISTICS_META_KEY: {
            "version": LOGISTICS_META_VERSION,
            "transportation": legs,
            "accommodations": stays,
            "accommodation_required": True,
        },
    }
    trip = _mk_trip(db_session, owner, start_d=start_d, end_d=end_d, meta=meta)
    db_session.add(
        Itinerary(
            trip_id=trip.id,
            place_id=p1.id,
            day_number=2,
            order_index=0,
            start_time="08:30",
            end_time="10:30",
            estimated_cost=240000.0,
            status="PENDING",
        )
    )
    db_session.commit()

    snap = build_authorized_trip_snapshot(db_session, trip_id=trip.id, user_id=owner.id, today=date(2027, 1, 10))
    assert snap is not None
    assert snap["trip_id"] == trip.id
    assert snap["revision"] == 3
    assert snap["origin_city"] == "TP.HCM"
    assert len(snap["days"]) == 3

    day1, day2, day3 = snap["days"]
    assert day1["day_number"] == 1
    assert day1["date"] == "2027-01-10"
    assert day1["day_type"] == "TRANSPORT_ONLY"
    assert day1["items"] == []
    assert any(ev["event_type"] == "MEETING" for ev in day1["fixed_events"])
    assert any(ev["event_type"] == "OUTBOUND_TRANSPORT" and ev["end_time"] == "24:00" for ev in day1["fixed_events"])

    assert day2["day_number"] == 2
    assert day2["date"] == "2027-01-11"
    assert any(ev["event_type"] == "OUTBOUND_TRANSPORT" and ev["start_time"] == "00:00" and ev["end_time"] == "06:00" for ev in day2["fixed_events"])
    assert len(day2["items"]) == 1
    assert day2["items"][0]["place_name"] == "Hồ Xuân Hương"

    assert day3["day_number"] == 3
    assert any(ev["event_type"] == "RETURN_TRANSPORT" for ev in day3["fixed_events"])

    # C28: Sensitive data in notes/email/password MUST NEVER appear anywhere in snapshot
    serialized = str(snap)
    for forbidden in ("SECRET-XYZ-999", "079123456789", "0909123456", "AGODA-88888", "4111-xxxx", "c17@test.local", "hashed_password"):
        assert forbidden not in serialized


def test_c19_c20_c21_c28_checkins_3_of_5_dedup_other_item_departed_member_and_no_gps(db_session):
    """C19, C20, C21, C28: Exact 3/5 check-in count; ignores other item & departed member; strips GPS."""
    users = [_mk_user(db_session, f"m{i}@test.local", f"Thành viên {i}") for i in range(1, 6)]
    departed = _mk_user(db_session, "left@test.local", "Người đã rời")
    p1 = _mk_place(db_session, "p_chk_1", "Dinh Bảo Đại")
    p2 = _mk_place(db_session, "p_chk_2", "Thung Lũng Tình Yêu")
    trip = _mk_trip(db_session, users[0], start_d=date(2027, 2, 1), end_d=date(2027, 2, 1))
    for u in users[1:]:
        db_session.add(TripMember(trip_id=trip.id, user_id=u.id, role="MEMBER"))
    it1 = Itinerary(trip_id=trip.id, place_id=p1.id, day_number=1, order_index=0, start_time="08:00", end_time="10:00")
    it2 = Itinerary(trip_id=trip.id, place_id=p2.id, day_number=1, order_index=1, start_time="10:30", end_time="12:00")
    db_session.add_all([it1, it2])
    db_session.flush()

    # 3 active members check in to it1; 1 active member checks in to it2; departed user checked in to it1.
    for u in users[:3]:
        db_session.add(ActivityCheckin(itinerary_id=it1.id, user_id=u.id, checkin_lat=11.941234, checkin_lng=108.459876))
    db_session.add(ActivityCheckin(itinerary_id=it2.id, user_id=users[3].id, checkin_lat=11.955555, checkin_lng=108.466666))
    db_session.add(ActivityCheckin(itinerary_id=it1.id, user_id=departed.id, checkin_lat=11.940000, checkin_lng=108.450000))
    db_session.commit()

    snap = build_authorized_trip_snapshot(
        db_session,
        trip_id=trip.id,
        user_id=users[0].id,
        current_item_id=it1.id,
        today=date(2027, 2, 1),
    )
    assert snap is not None
    assert len(snap["members"]) == 5
    # Verify departed member excluded and no GPS/email keys exist
    assert all(row["user_id"] != departed.id for row in snap["checkins"])
    for row in snap["checkins"]:
        assert set(row.keys()) == {"trip_id", "item_id", "user_id"}
    for member in snap["members"]:
        assert "email" not in member
        assert "hashed_password" not in member
    assert "11.941234" not in str(snap)
    assert "108.459876" not in str(snap)

    # Inject an extra duplicate row in memory to verify assistant_service deduplication too (C20)
    snap_with_dup = {**snap, "checkins": [*snap["checkins"], dict(snap["checkins"][0])]}

    async def loader(tid: str, uid: str):
        return snap_with_dup

    ans = asyncio.run(answer_trip_question(trip.id, users[0].id, "Ai chưa check-in?", loader, today=date(2027, 2, 1)))
    assert "3/5 thành viên đã check-in." in ans.answer
    assert "Còn 2 người chưa check-in" in ans.answer
    assert "Thành viên 4" in ans.answer
    assert "Thành viên 5" in ans.answer
    assert "Người đã rời" not in ans.answer


def test_c29_c30_c31_c32_c33_c34_notice_filtering_and_proposal_validation(db_session):
    """C29-C34: Open user notice kept; resolved/dismissed/stale/other-user excluded; forged proposals dropped."""
    owner = _mk_user(db_session, "own_n@test.local", "Owner")
    member = _mk_user(db_session, "mem_n@test.local", "Member")
    p_out = _mk_place(db_session, "p_out", "Đồi Chè Cầu Đất", indoor=False)
    p_in_verified = _mk_place(db_session, "p_in_v", "Bảo Tàng Lâm Đồng", indoor=True, verified="verified")
    p_in_unverified = _mk_place(db_session, "p_in_u", "Quán Chưa Xác Minh", indoor=True, verified="unverified")

    trip = _mk_trip(db_session, owner, start_d=date(2027, 3, 10), end_d=date(2027, 3, 11))
    db_session.add(TripMember(trip_id=trip.id, user_id=member.id, role="MEMBER"))
    it1 = Itinerary(trip_id=trip.id, place_id=p_out.id, day_number=1, order_index=0, start_time="09:00", end_time="11:00", status="PENDING")
    it_done = Itinerary(trip_id=trip.id, place_id=p_out.id, day_number=1, order_index=1, start_time="13:00", end_time="15:00", status="COMPLETED")
    db_session.add_all([it1, it_done])
    db_session.flush()

    n_open = Notification(
        trip_id=trip.id,
        user_id=owner.id,
        type="WEATHER",
        title="Cảnh báo mưa",
        message="Có mưa lớn tại Đồi Chè Cầu Đất, gợi ý chuyển sang Bảo Tàng Lâm Đồng.",
        action_payload={"item_id": it1.id, "affected_place_id": p_out.id, "trigger": "rain", "suggested_place_id": p_in_verified.id, "verified": True, "resolved": False, "secret_token": "DO-NOT-LEAK"},
    )
    n_resolved = Notification(
        trip_id=trip.id, user_id=owner.id, type="WEATHER", title="Đã xử lý", message="Cảnh báo đã xử lý.",
        action_payload={"item_id": it1.id, "suggested_place_id": p_in_verified.id, "verified": True, "resolved": True},
    )
    n_dismissed = Notification(
        trip_id=trip.id, user_id=owner.id, type="WEATHER", title="Đã bỏ qua", message="Cảnh báo đã bỏ qua.",
        action_payload={"item_id": it1.id, "suggested_place_id": p_in_verified.id, "verified": True, "dismissed": True},
    )
    n_other_user = Notification(
        trip_id=trip.id, user_id=member.id, type="WEATHER", title="Của member", message="Thông báo riêng của thành viên khác.",
        action_payload={"item_id": it1.id, "suggested_place_id": p_in_verified.id, "verified": True, "resolved": False},
    )
    n_completed_item = Notification(
        trip_id=trip.id, user_id=owner.id, type="WEATHER", title="Điểm đã xong", message="Cảnh báo cho điểm đã hoàn thành.",
        action_payload={"item_id": it_done.id, "suggested_place_id": p_in_verified.id, "verified": True, "resolved": False},
    )
    n_unverified_repl = Notification(
        trip_id=trip.id, user_id=owner.id, type="WEATHER", title="Thay thế chưa xác minh", message="Mưa nhưng điểm thay thế chưa xác minh.",
        action_payload={"item_id": it1.id, "affected_place_id": p_out.id, "trigger": "rain", "suggested_place_id": p_in_unverified.id, "verified": True, "resolved": False},
    )
    db_session.add_all([n_open, n_resolved, n_dismissed, n_other_user, n_completed_item, n_unverified_repl])
    db_session.commit()

    snap = build_authorized_trip_snapshot(db_session, trip_id=trip.id, user_id=owner.id, today=date(2027, 3, 10))
    assert snap is not None
    notice_ids = {n["notification_id"] for n in snap["notices"]}
    assert str(n_open.id) in notice_ids
    assert str(n_resolved.id) not in notice_ids
    assert str(n_dismissed.id) not in notice_ids
    assert str(n_other_user.id) not in notice_ids
    assert str(n_completed_item.id) not in notice_ids
    assert "DO-NOT-LEAK" not in str(snap)

    # Unverified replacement place must be stripped even if raw DB payload claimed verified=True
    unver_entry = next(n for n in snap["notices"] if n["notification_id"] == str(n_unverified_repl.id))
    assert unver_entry["action_payload"]["verified"] is False
    assert unver_entry["action_payload"]["suggested_place_id"] is None

    # Validate proposals: valid kept (requires_confirmation=True), forged/cross-trip/wrong-item/unverified dropped
    valid_prop = AssistantProposal(trip_id=trip.id, notice_id=str(n_open.id), item_id=it1.id, replacement_place_id=p_in_verified.id, requires_confirmation=False)
    forged_wrong_trip = AssistantProposal(trip_id="other-trip", notice_id=str(n_open.id), item_id=it1.id, replacement_place_id=p_in_verified.id)
    forged_wrong_item = AssistantProposal(trip_id=trip.id, notice_id=str(n_open.id), item_id="wrong-item", replacement_place_id=p_in_verified.id)
    forged_wrong_notice = AssistantProposal(trip_id=trip.id, notice_id="999999", item_id=it1.id, replacement_place_id=p_in_verified.id)
    forged_unverified = AssistantProposal(trip_id=trip.id, notice_id=str(n_unverified_repl.id), item_id=it1.id, replacement_place_id=p_in_unverified.id)

    validated = validate_assistant_proposals(
        [valid_prop, forged_wrong_trip, forged_wrong_item, forged_wrong_notice, forged_unverified],
        snap,
        trip.id,
    )
    assert len(validated) == 1
    assert validated[0] == {
        "trip_id": trip.id,
        "notice_id": str(n_open.id),
        "item_id": it1.id,
        "replacement_place_id": p_in_verified.id,
        "requires_confirmation": True,
    }


def test_c38_snapshot_reuses_be03_budget_exact_4880000(db_session):
    """C38: Snapshot budget_summary reuses BE-03 compute_trip_budget_summary accurately."""
    owner = _mk_user(db_session, "bud@test.local", "Budget Owner")
    p_ticket = _mk_place(db_session, "p_bud_1", "Thác Datanla", price=120000.0)
    start_d, end_d = date(2027, 4, 1), date(2027, 4, 3)
    legs = normalize_transport_legs(
        [
            {"transport_id": "t-out", "direction": "OUTBOUND", "transport_mode": "BUS", "passenger_count": 4, "price_per_person": 300000, "booking_status": "CONFIRMED"},
            {"transport_id": "t-ret", "direction": "RETURN", "transport_mode": "BUS", "passenger_count": 4, "price_per_person": 300000, "booking_status": "CONFIRMED"},
        ],
        start_date=start_d,
        end_date=end_d,
        default_party_size=4,
    )
    stays = normalize_accommodations(
        [
            {"accommodation_id": "s-1", "accommodation_type": "HOTEL", "name": "Khách sạn Dalat", "room_count": 2, "nights": 2, "price_per_room_per_night": 500000, "booking_status": "CONFIRMED"}
        ],
        start_date=start_d,
        end_date=end_d,
        default_party_size=4,
    )
    meta = {
        "_party_size": 4,
        LOGISTICS_META_KEY: {"version": LOGISTICS_META_VERSION, "transportation": legs, "accommodations": stays, "accommodation_required": True},
    }
    trip = _mk_trip(db_session, owner, start_d=start_d, end_d=end_d, budget=5000000.0, meta=meta)
    db_session.add(Itinerary(trip_id=trip.id, place_id=p_ticket.id, day_number=1, order_index=0, start_time="09:00", end_time="11:00", estimated_cost=480000.0))
    db_session.add(Expense(trip_id=trip.id, payer_id=owner.id, title="Cà phê nhóm", amount=Decimal("150000.00"), category="food", split_type="EQUAL"))
    db_session.commit()

    snap = build_authorized_trip_snapshot(db_session, trip_id=trip.id, user_id=owner.id)
    assert snap is not None
    bs = snap["budget_summary"]
    assert bs["total_budget"] == 5000000.0
    assert bs["known_transport_total"] == 2400000.0
    assert bs["known_accommodation_total"] == 2000000.0
    assert bs["known_ticket_total"] == 480000.0
    assert bs["known_estimated_total"] == 4880000.0
    assert bs["actual_expenses_total"] == 150000.0
    assert bs["remaining_budget"] == 120000.0
    assert bs["has_unknown_costs"] is False


def test_c40_no_n_plus_1_queries_scaling_members_and_items(db_session):
    """C40: Snapshot query count stays constant O(1) as members and itinerary items scale up."""
    def _count_queries(member_count: int, item_count: int) -> int:
        owner = _mk_user(db_session, f"n1_owner_{member_count}_{item_count}@test.local", "Owner")
        trip = _mk_trip(db_session, owner, start_d=date(2027, 5, 1), end_d=date(2027, 5, 3))
        members = [owner]
        for i in range(1, member_count):
            u = _mk_user(db_session, f"n1_m{i}_{member_count}_{item_count}@test.local", f"Mem {i}")
            db_session.add(TripMember(trip_id=trip.id, user_id=u.id, role="MEMBER"))
            members.append(u)
        for j in range(item_count):
            p = _mk_place(db_session, f"p_n1_{member_count}_{item_count}_{j}", f"Place {j}")
            it = Itinerary(trip_id=trip.id, place_id=p.id, day_number=(j % 3) + 1, order_index=j, start_time="08:00", end_time="09:00")
            db_session.add(it)
            db_session.flush()
            db_session.add(ActivityCheckin(itinerary_id=it.id, user_id=members[j % len(members)].id))
            db_session.add(Notification(trip_id=trip.id, user_id=owner.id, type="WEATHER", title=f"N{j}", message=f"Msg {j}", action_payload={"item_id": it.id, "resolved": False}))
        db_session.commit()
        db_session.expire_all()

        sql_statements: list[str] = []

        def _before_exec(conn, cursor, statement, parameters, context, executemany):
            sql_statements.append(statement)

        bind = db_session.get_bind()
        event.listen(bind, "before_cursor_execute", _before_exec)
        try:
            snap = build_authorized_trip_snapshot(db_session, trip_id=trip.id, user_id=owner.id, today=date(2027, 5, 1))
            assert snap is not None
            assert len(snap["members"]) == member_count
        finally:
            event.remove(bind, "before_cursor_execute", _before_exec)
        return len(sql_statements)

    q_small = _count_queries(2, 2)
    q_large = _count_queries(12, 15)
    assert q_small <= 8
    assert q_large == q_small


def test_c44_legacy_trip_without_logistics_or_schedule_meta(db_session):
    """C44: Legacy trip with empty/None budget_breakdown and string checklist works without error."""
    owner = _mk_user(db_session, "legacy@test.local", "Legacy User")
    p1 = _mk_place(db_session, "p_leg_1", "Chợ Đêm Đà Lạt")
    trip = _mk_trip(db_session, owner, start_d=date(2027, 6, 1), end_d=date(2027, 6, 1), meta={}, checklist=["Mang áo ấm"])
    db_session.add(Itinerary(trip_id=trip.id, place_id=p1.id, day_number=1, order_index=0, start_time="18:00", end_time="20:00"))
    db_session.commit()

    snap = build_authorized_trip_snapshot(db_session, trip_id=trip.id, user_id=owner.id, today=date(2027, 6, 1))
    assert snap is not None
    assert snap["revision"] == 1
    assert snap["origin_city"] is None
    assert snap["transportation"] == []
    assert snap["accommodations"] == []
    assert snap["bookings"] == []
    assert snap["checklist"] == [
        {"trip_id": trip.id, "checklist_id": "chk_1", "label": "Mang áo ấm", "checked": False, "category": "Chuẩn bị"}
    ]
    with pytest.raises(InvalidCurrentItemError):
        build_authorized_trip_snapshot(db_session, trip_id=trip.id, user_id=owner.id, current_item_id="non-existent-item")
