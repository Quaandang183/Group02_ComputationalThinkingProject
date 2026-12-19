"""Unit tests for feasibility_checker and route_optimizer against actual module interfaces."""
from __future__ import annotations

import asyncio
from datetime import date

import pytest

from app.modules.planning.feasibility_checker import check_plan_feasibility
from app.modules.planning.route_optimizer import optimize_route_greedy, route_length_km

TRIP_DAY = date(2026, 12, 20)


@pytest.fixture
def sample_places():
    return [
        {
            "id": "1",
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
            "id": "2",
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
            "id": "3",
            "name": "Chợ Bến Thành",
            "latitude": 10.7725,
            "longitude": 106.6980,
            "open_time": "06:00",
            "close_time": "19:00",
            "avg_duration_mins": 60,
            "ticket_price": 500000,
            "is_indoor": True,
            "verification_status": "verified",
            "attraction_score": 8.8,
        },
    ]


async def _mock_route_provider(origin, destination, mode="driving"):
    return {
        "distance_km": 1.2,
        "duration_mins": 10,
        "source": "tomtom_routes",
        "verified": True,
        "traffic_status": "NORMAL",
        "traffic_delay_mins": 0,
    }


def _places_map(sample_places):
    return {p["id"]: p for p in sample_places}


def _good_forecast():
    return [
        {
            "date": TRIP_DAY.isoformat(),
            "available": True,
            "rain_probability_percent": 10.0,
        }
    ]


# ==========================================
# PHẦN 1: KIỂM THỬ FEASIBILITY_CHECKER.PY
# ==========================================

def test_budget_too_low(sample_places):
    """Edge Case 1: Tổng chi phí vượt quá ngân sách cho phép."""
    itinerary = [
        {"place_id": "1", "start_time": "08:00", "end_time": "09:30"},
        {"place_id": "3", "start_time": "10:00", "end_time": "11:00"},
    ]
    report = asyncio.run(
        check_plan_feasibility(
            [itinerary],
            _places_map(sample_places),
            start_date=TRIP_DAY,
            total_budget=200000,
            party_size=1,
            forecasts=_good_forecast(),
            route_provider=_mock_route_provider,
        )
    )
    assert report.feasible is False
    assert report.estimated_cost == 540000.0
    assert any("budget" in issue.lower() or "ngân sách" in issue.lower() for issue in report.issues)


def test_place_closed_at_arrival_time(sample_places):
    """Edge Case 2: Giờ đến nằm ngoài khung giờ mở cửa của địa điểm."""
    itinerary = [{"place_id": "2", "start_time": "16:45", "end_time": "18:45"}]
    report = asyncio.run(
        check_plan_feasibility(
            [itinerary],
            _places_map(sample_places),
            start_date=TRIP_DAY,
            total_budget=500000,
            party_size=1,
            forecasts=_good_forecast(),
            route_provider=_mock_route_provider,
        )
    )
    assert report.feasible is False
    assert any("opening hours" in issue.lower() or "mở cửa" in issue.lower() for issue in report.issues)


def test_travel_and_visit_exceeds_daily_limit(sample_places):
    """Edge Case 3: Thời gian tham quan vượt quá giới hạn kết thúc ngày (22:00)."""
    # Scenario A (BE-01-R): two-stop late schedule exceeding daily_end="22:00".
    itinerary = [
        {"place_id": "1", "start_time": "18:00", "end_time": "20:00"},
        {"place_id": "2", "start_time": "20:45", "end_time": "22:45"},
    ]
    report = asyncio.run(
        check_plan_feasibility(
            [itinerary],
            _places_map(sample_places),
            start_date=TRIP_DAY,
            total_budget=500000,
            party_size=1,
            daily_end="22:00",
            forecasts=_good_forecast(),
            route_provider=_mock_route_provider,
        )
    )
    assert report.feasible is False
    assert any("khung giờ hoạt động" in issue.lower() or "outside the planned day" in issue.lower() for issue in report.issues)

    # Scenario B (PR #34): single open-late place (close_time 23:00) still rejected by daily_end="22:00".
    late_places = [{**sample_places[0], "close_time": "23:00"}]
    late_report = asyncio.run(
        check_plan_feasibility(
            [[{"place_id": "1", "start_time": "20:45", "end_time": "22:45"}]],
            _places_map(late_places),
            start_date=TRIP_DAY,
            total_budget=500000,
            party_size=1,
            daily_end="22:00",
            forecasts=_good_forecast(),
            route_provider=_mock_route_provider,
        )
    )
    assert late_report.feasible is False
    assert any("khung giờ hoạt động" in issue for issue in late_report.issues)


def test_manual_edit_causes_time_overlap(sample_places):
    """Edge Case 4: Chỉnh sửa thủ công gây trùng giờ giữa 2 điểm."""
    itinerary = [
        {"place_id": "1", "start_time": "09:00", "end_time": "11:00"},
        {"place_id": "2", "start_time": "10:30", "end_time": "12:00"},
    ]
    report = asyncio.run(
        check_plan_feasibility(
            [itinerary],
            _places_map(sample_places),
            start_date=TRIP_DAY,
            total_budget=500000,
            party_size=1,
            forecasts=_good_forecast(),
            route_provider=_mock_route_provider,
        )
    )
    assert report.feasible is False
    assert any("overlap" in issue.lower() or "trùng giờ" in issue.lower() for issue in report.issues)


def test_valid_feasible_itinerary(sample_places):
    """Happy Path: Lịch trình thỏa mãn ngân sách, giờ mở cửa, không trùng giờ, đủ thời gian di chuyển."""
    itinerary = [
        {"place_id": "1", "start_time": "08:00", "end_time": "09:30"},
        {"place_id": "2", "start_time": "10:00", "end_time": "12:00"},
    ]
    report = asyncio.run(
        check_plan_feasibility(
            [itinerary],
            _places_map(sample_places),
            start_date=TRIP_DAY,
            total_budget=500000,
            party_size=1,
            daily_end="22:00",
            forecasts=_good_forecast(),
            route_provider=_mock_route_provider,
        )
    )
    assert report.feasible is True
    assert report.verified is True
    assert report.issues == []

    # PR #34 scenario: default daily_end="24:00" and without explicit forecast for indoor-only verified places.
    indoor_default_report = asyncio.run(
        check_plan_feasibility(
            [itinerary],
            _places_map(sample_places),
            start_date=TRIP_DAY,
            total_budget=500000,
            party_size=1,
            route_provider=_mock_route_provider,
        )
    )
    assert indoor_default_report.feasible is True
    assert indoor_default_report.verified is True
    assert indoor_default_report.issues == []


# ==========================================
# PHẦN 2: KIỂM THỬ ROUTE_OPTIMIZER.PY
# ==========================================

def test_route_optimizer_minimizes_distance(sample_places):
    """Kiểm tra thuật toán sắp xếp thứ tự tham quan giúp tổng quãng đường ngắn hơn thứ tự đi vòng."""
    unoptimized_order = [sample_places[0], sample_places[2], sample_places[1]]
    start = (sample_places[0]["latitude"], sample_places[0]["longitude"])

    # Without explicit start (BE-01-R) and with explicit start anchor (PR #34).
    optimized_no_start = optimize_route_greedy(unoptimized_order)
    assert [p["id"] for p in optimized_no_start] == ["1", "2", "3"]
    assert route_length_km(optimized_no_start) <= route_length_km(unoptimized_order)

    optimized_with_start = optimize_route_greedy(unoptimized_order, start=start)
    assert [p["id"] for p in optimized_with_start] == ["1", "2", "3"]
    assert route_length_km(optimized_with_start, start=start) < route_length_km(unoptimized_order, start=start)
