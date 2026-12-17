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
