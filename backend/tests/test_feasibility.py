"""Run the original QA scenarios against the current feasibility API."""

import asyncio
from datetime import date

import pytest

from app.modules.planning.feasibility_checker import check_plan_feasibility
from app.modules.planning.route_optimizer import optimize_route_greedy, route_length_km


@pytest.fixture
def sample_places():
    return [
        {
            "id": 1,
            "name": "Bảo tàng Chứng tích Chiến tranh",
            "latitude": 10.7795,
            "longitude": 106.6921,
            "open_time": "07:30",
            "close_time": "17:30",
            "avg_duration_mins": 90,
            "ticket_price": 40000,
            "is_indoor": True,
            "verification_status": "verified",
            "attraction_score": 9.2,
        },
        {
            "id": 2,
            "name": "Dinh Độc Lập",
            "latitude": 10.7769,
            "longitude": 106.6953,
            "open_time": "08:00",
            "close_time": "16:30",
            "avg_duration_mins": 120,
            "ticket_price": 65000,
            "is_indoor": True,
            "verification_status": "verified",
            "attraction_score": 9.5,
        },
        {
            "id": 3,
            "name": "Chợ Bến Thành",
            "latitude": 10.7725,
            "longitude": 106.6980,
            "open_time": "06:00",
            "close_time": "19:00",
            "avg_duration_mins": 60,
            "ticket_price": 500000,  # Chi phí ăn uống/mua sắm ước tính
            "is_indoor": True,
            "verification_status": "verified",
            "attraction_score": 8.8,
        },
    ]


def _visit(pid, start, end):
    return {"place_id": pid, "start_time": start, "end_time": end}


def _report(visits, places, *, budget=500_000, daily_end="24:00", **kwargs):
    async def verified_route(*args):
        return {"verified": True, "duration_mins": 15, "distance_km": 2}

    return asyncio.run(check_plan_feasibility(
        [visits], {p["id"]: p for p in places}, start_date=date(2026, 12, 16),
        total_budget=budget, party_size=1, daily_end=daily_end,
        route_provider=verified_route, **kwargs,
    ))


def test_budget_too_low(sample_places):
    report = _report([_visit(1, "08:00", "09:30"), _visit(3, "10:00", "11:00")], sample_places, budget=200_000)
    assert not report.feasible and report.estimated_cost == 540_000
    assert any("vượt ngân sách" in issue for issue in report.issues)


def test_place_closed_at_arrival_time(sample_places):
    report = _report([_visit(2, "16:45", "18:45")], sample_places)
    assert not report.feasible and any("giờ mở cửa" in issue for issue in report.issues)


def test_travel_and_visit_exceeds_daily_limit(sample_places):
    late = [{**sample_places[0], "close_time": "23:00"}]
    report = _report([_visit(1, "20:45", "22:45")], late, daily_end="22:00")
    assert not report.feasible and any("khung giờ hoạt động" in issue for issue in report.issues)


def test_manual_edit_causes_time_overlap(sample_places):
    report = _report([_visit(1, "09:00", "11:00"), _visit(2, "10:30", "12:00")], sample_places)
    assert not report.feasible and any("trùng giờ" in issue for issue in report.issues)


def test_valid_feasible_itinerary(sample_places):
    report = _report([_visit(1, "08:00", "09:30"), _visit(2, "10:00", "12:00")], sample_places)
    assert report.feasible and report.verified and not report.issues


def test_route_optimizer_minimizes_distance(sample_places):
    unoptimized = [sample_places[0], sample_places[2], sample_places[1]]
    start = (sample_places[0]["latitude"], sample_places[0]["longitude"])
    optimized = optimize_route_greedy(unoptimized, start=start)
    assert [p["id"] for p in optimized] == [1, 2, 3]
    assert route_length_km(optimized, start=start) < route_length_km(unoptimized, start=start)
