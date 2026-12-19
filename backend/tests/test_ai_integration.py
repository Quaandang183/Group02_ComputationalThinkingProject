"""Exercise Smart Notice evidence and the read-only trip Assistant."""

import asyncio
from copy import deepcopy
from datetime import date

import pytest

from app.modules.planning.assistant_service import answer_trip_question
from app.modules.planning.checklist_generator import DayForecast, generate_checklist
from app.modules.planning.feasibility_checker import check_plan_feasibility
from app.modules.planning.prompts import PlanDraft
from app.modules.planning.replanning_engine import propose_replacement


def _place(pid, latitude, *, indoor=True, price=10):
    return {"id": pid, "name": pid, "is_indoor": indoor, "latitude": latitude,
            "longitude": 108.4, "ticket_price": price, "open_time": "06:00", "close_time": "23:30",
            "verification_status": "verified"}


@pytest.mark.parametrize("trigger, unavailable_leg, new_price, proposed", [
    ("rain", None, 10, True), ("rain", "incoming", 10, False), ("rain", "outgoing", 10, False),
    ("traffic", None, 10, True), ("traffic", "incoming", 10, False), ("traffic", "outgoing", 10, False),
    ("traffic", None, 500, False),
])
def test_smart_notice_scopes_evidence_to_replacement(trigger, unavailable_leg, new_price, proposed):
    current = PlanDraft.model_validate({"days": [
        {"day_number": 1, "stops": [
            {"place_id": "near", "start_time": "06:30", "end_time": "07:00", "ai_reason": "Điểm đầu."},
            {"place_id": "old", "start_time": "07:30", "end_time": "08:30", "ai_reason": "Điểm cũ."},
            {"place_id": "after", "start_time": "09:00", "end_time": "10:00", "ai_reason": "Điểm sau."},
        ]},
        {"day_number": 2, "stops": [
            {"place_id": "unknown", "start_time": "21:15", "end_time": "22:15", "ai_reason": "Ngày sau."},
            {"place_id": "late", "start_time": "22:45", "end_time": "23:15", "ai_reason": "Ngày sau."},
        ]},
    ]})
    old_place = _place("old", 11.91, indoor=False)
    new_place = _place("new", 11.92, price=new_price)
    places = {"near": _place("near", 11.90), "old": old_place, "new": new_place, "after": _place("after", 11.95),
              "unknown": _place("unknown", 11.93, indoor=False, price=None), "late": _place("late", 11.94)}
    original = current.model_dump()

    async def route(a, b, mode):
        legs = {(11.90, 11.92): "incoming", (11.92, 11.95): "outgoing"}
        leg = legs[(a[0], b[0])]
        return {"duration_mins": 10, "distance_km": 2,
                "verified": leg != unavailable_leg, "traffic_status": "NORMAL"}

    async def check(plan):
        return await check_plan_feasibility(
            [[s.model_dump() for s in d.stops] for d in plan.days], places,
            start_date=date(2026, 12, 16), total_budget=100, party_size=1, route_provider=route,
        )

    result = asyncio.run(propose_replacement(
        current, day_number=1, stop_index=1, affected_place=old_place,
        candidates=[new_place], check_feasible=check, trigger=trigger,
    ))
    assert (result.plan is not None) is proposed
    assert current.model_dump() == original
    if proposed:
        assert result.plan.days[1] == current.days[1]
        assert result.report.verified is True
        assert result.report.as_dict()["verified"] is False


def test_checklist_mentions_only_days_with_missing_forecasts():
    days = [date(2026, 12, n) for n in (16, 17, 18)]
    known = [DayForecast(date=day, available=True, rain_probability_percent=10) for day in days]
    missing = generate_checklist(days, known[:2])
    assert [line for line in missing if "dự báo" in line] == ["Kiểm tra lại dự báo thời tiết: 18/12/2026"]
    assert not any("dự báo" in line for line in generate_checklist(days, known))


def test_assistant_reloads_current_trip_and_never_applies_a_proposal():
    today = date(2026, 12, 16)
    snapshot = {
        "trip_id": "trip-a", "start_date": "2026-12-16", "current_item_id": "item",
        "days": [{"day_number": 1, "items": [{"item_id": "item", "place_name": "Bảo tàng",
                                             "start_time": "10:00"}]}],
        "members": [{"user_id": str(n), "full_name": f"Bạn {n}"} for n in range(5)],
        "checkins": [{"item_id": "item", "user_id": str(n)} for n in range(3)],
        "checklist": [{"label": "Mang ô", "checked": False}, {"label": "Sạc pin", "checked": False},
                      {"label": "Không hiển thị", "checked": False, "trip_id": "trip-b"}],
        "bookings": [{"label": "Phòng", "status": "pending"}],
        "notices": [{"id": "n1", "message": "Mưa ở điểm ngoài trời.", "action_payload": {
            "item_id": "item", "suggested_place_id": "underground", "verified": True,
        }}, {"id": "n2", "trip_id": "trip-b", "message": "Không hiển thị"}],
    }
    calls = []

    async def load(trip_id, user_id):
        calls.append((trip_id, user_id))
        return snapshot

    def ask(question, trip="trip-a"):
        return asyncio.run(answer_trip_question(trip, "0", question, load, today=today))

    assert "Bảo tàng" in ask("Hôm nay đi đâu?").answer
    response = ask("Ai chưa check-in?").answer
    assert "3/5" in response and "Bạn 3" in response and "Bạn 4" in response
    assert ask("Còn thiếu gì?").reminders == ["Mang ô", "Sạc pin"]
    assert "đang chờ" in ask("Đặt phòng chưa?").answer
    snapshot["checklist"][0]["checked"] = True
    snapshot["bookings"][0]["status"] = "confirmed"
    assert ask("Còn thiếu gì?").reminders == ["Sạc pin"]
    assert "đã xác nhận" in ask("Đặt phòng chưa?").answer
    assert "chưa có" in ask("Giá phòng và lịch xe?").answer
    before = deepcopy(snapshot)
    notice = ask("Giải thích cảnh báo mưa")
    assert notice.proposals[0].requires_confirmation and "Không hiển thị" not in notice.answer
    assert snapshot == before
    with pytest.raises(LookupError):
        ask("Hôm nay đi đâu?", trip="trip-b")
    assert calls == [("trip-a", "0")] * 8 + [("trip-b", "0")]


@pytest.fixture
def be04_snapshot():
    return {
        "trip_id": "be04",
        "start_date": "2027-01-10",
        "days": [
            {"date": "2027-01-10", "day_number": 1, "day_type": "TRANSPORT_ONLY", "items": [],
             "fixed_events": [
                 {"event_id": "depart", "event_type": "OUTBOUND_TRANSPORT", "title": "Xe Phương Trang",
                  "start_time": "22:00", "end_time": "24:00", "continues_next_day": True},
                 {"event_id": "meeting", "event_type": "MEETING", "title": "Tập trung",
                  "start_time": "21:00", "end_time": "21:30", "start_at": "2027-01-10T21:00:00+07:00",
                  "location_name": "Bến xe Miền Đông", "notes": "private detail to omit"},
             ]},
            {"date": "2027-01-11", "day_number": 2, "day_type": "MIXED",
             "fixed_events": [{"event_id": "depart", "title": "Xe Phương Trang", "start_time": "00:00",
                               "end_time": "06:00", "is_continuation": True}],
             "items": [{"item_id": "falls", "place_name": "Thác Datanla", "start_time": "08:30"}]},
        ],
        "transportation": [
            {"direction": "OUTBOUND", "transport_mode": "BUS", "provider_name": "Phương Trang",
             "meeting_at": "2027-01-10T14:00:00Z", "meeting_location": "Bến xe Miền Đông",
             "departure_at": "2027-01-10T22:00:00+07:00", "arrival_at": "2027-01-11T06:00:00+07:00",
             "verification_status": "USER_CONFIRMED"},
            {"direction": "RETURN", "transport_mode": "FLIGHT", "departure_at": "2027-01-12T16:00:00+07:00",
             "verification_status": "UNVERIFIED"},
            {"trip_id": "other", "transport_mode": "BUS", "provider_name": "Another trip"},
        ],
        "bookings": [
            {"kind": "bus", "label": "Vé xe chiều đi", "status": "confirmed"},
            {"kind": "flight", "label": "Vé máy bay chiều về", "status": "not_booked"},
            {"kind": "lodging", "label": "Homestay Rừng Thông", "status": "pending"},
            {"kind": "private_car", "label": "Xe riêng", "status": "not_required"},
            {"kind": "motorbike", "label": "Xe máy", "status": "unknown"},
        ],
        "accommodations": [
            {"name": "Homestay Rừng Thông", "address": "25 Khe Sanh", "booking_status": "PENDING",
             "verification_status": "UNVERIFIED", "checkin_at": "2027-01-11T14:00:00+07:00"},
        ],
        "notices": [
            {"type": "WEATHER", "message": "Mưa lớn tại Thác Datanla.", "notification_id": "1",
             "action_payload": {"item_id": "falls", "suggested_place_id": "pc", "verified": True}},
        ],
        "budget_summary": {"total_budget": 5_000_000, "remaining_budget": 1_120_000,
                           "actual_expenses_total": 125_000, "has_unknown_costs": True},
    }


def _ask_be04(snapshot, question, today=date(2027, 1, 10)):
    """Invoke only the public Assistant entrypoint with a mock Backend loader."""
    async def load(trip_id, user_id):
        assert (trip_id, user_id) == ("be04", "member")
        return snapshot

    return asyncio.run(answer_trip_question("be04", "member", question, load, today=today))


@pytest.mark.parametrize("question, expected, excluded", [
    ("Đặt homestay chưa?", ("Homestay Rừng Thông", "đang chờ xác nhận"), ("Vé xe",)),
    ("Tập trung lúc nào, ở đâu?", ("21:00", "Bến xe Miền Đông", "người dùng tự xác nhận"), ("Another trip",)),
    ("Mấy giờ xe chạy?", ("22:00", "06:00 ngày 11/01/2027", "người dùng tự xác nhận"), ("16:00",)),
    ("Ở khách sạn nào?", ("Homestay Rừng Thông", "25 Khe Sanh", "14:00", "chưa xác minh"), ()),
    ("Vé xe và phòng đã đặt chưa?", ("Vé xe chiều đi: đã xác nhận", "Homestay Rừng Thông: đang chờ xác nhận"),
     ("Vé máy bay",)),
    ("Có mưa ở khách sạn không?", ("Chưa có dữ liệu cảnh báo thời tiết tại nơi lưu trú",),
     ("Thác Datanla", "đang chờ xác nhận", "0%")),
    ("Còn bao nhiêu tiền?", ("1.120.000 ₫", "125.000 ₫", "dự toán", "Còn khoản chưa có chi phí"), ()),
    ("Hôm nay có những hoạt động gì?", ("21:00", "Tập trung", "22:00", "24:00", "tiếp tục sang hôm sau"),
     ("Thác Datanla", "private detail")),
    ("Xe riêng đã đặt chưa?", ("không cần đặt",), ("chưa đặt",)),
    ("Xe máy đã đặt chưa?", ("chưa có thông tin",), ("chưa đặt",)),
    ("Chuyến bay chiều về khởi hành mấy giờ?", ("16:00", "chưa xác minh"), ("22:00",)),
])
def test_be04_snapshot_benchmark(be04_snapshot, question, expected, excluded):
    original = deepcopy(be04_snapshot)
    reply = _ask_be04(be04_snapshot, question)
    assert all(part in reply.answer for part in expected), reply.answer
    assert all(part not in reply.answer for part in excluded), reply.answer
    assert not reply.proposals and be04_snapshot == original


def test_be04_meeting_fallback_and_next_day_continuation(be04_snapshot):
    be04_snapshot.pop("transportation")
    meeting = _ask_be04(be04_snapshot, "Điểm hẹn ở đâu?")
    assert "21:00" in meeting.answer and "Bến xe Miền Đông" in meeting.answer
    assert "chưa xác minh" in meeting.answer and "private detail" not in meeting.answer
    day = _ask_be04(be04_snapshot, "Lịch hôm nay?", date(2027, 1, 11)).answer
    assert "tiếp nối từ hôm trước" in day and "08:30 – Thác Datanla" in day
    assert day.index("00:00") < day.index("08:30")


def test_be04_weather_proposals_and_write_commands(be04_snapshot):
    weather = _ask_be04(be04_snapshot, "Hôm nay có mưa không?")
    assert weather.proposals[0].requires_confirmation is True
    assert weather.proposals[0].item_id == "falls"
    for question in ("Đặt vé giúp tôi", "Hủy phòng đi", "Xóa chuyến đi",
                     "Đổi lịch ngay", "Đánh dấu tất cả checklist"):
        reply = _ask_be04(be04_snapshot, question)
        assert "chỉ đọc" in reply.answer and not reply.proposals
    be04_snapshot["notices"][0]["resolved"] = True
    assert not _ask_be04(be04_snapshot, "Hôm nay có mưa không?").proposals
