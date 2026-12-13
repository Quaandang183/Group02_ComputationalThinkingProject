import pytest
from app.modules.planning.feasibility_checker import FeasibilityChecker
from app.modules.planning.route_optimizer import RouteOptimizer


# --- FIXTURE DỮ LIỆU MẪU (MOCK) ---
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
            "attraction_score": 8.8,
        },
    ]


# ==========================================
# PHẦN 1: KIỂM THỬ FEASIBILITY_CHECKER.PY
# ==========================================

def test_budget_too_low(sample_places):
    """Edge Case 1: Tổng chi phí vượt quá ngân sách cho phép."""
    itinerary = [
        {"place_id": 1, "start_time": "08:00", "end_time": "09:30", "estimated_cost": 40000},
        {"place_id": 3, "start_time": "10:00", "end_time": "11:00", "estimated_cost": 500000},
    ]
    total_budget = 200000  # Thấp hơn tổng 540,000

    result = FeasibilityChecker.check_budget(itinerary, total_budget)

    assert result["is_feasible"] is False
    assert result["error_code"] == "BUDGET_EXCEEDED"
    assert result["over_budget_amount"] == 340000


def test_place_closed_at_arrival_time(sample_places):
    """Edge Case 2: Giờ đến nằm ngoài khung giờ mở cửa của địa điểm."""
    place = sample_places[1]  # Dinh Độc Lập mở 08:00 - 16:30
    item_too_late = {"place_id": 2, "start_time": "16:45", "end_time": "18:45"}

    result = FeasibilityChecker.check_opening_hours(item_too_late, place)

    assert result["is_feasible"] is False
    assert result["error_code"] == "PLACE_CLOSED"


def test_travel_and_visit_exceeds_daily_limit():
    """Edge Case 3: Thời gian di chuyển + tham quan bị lố giờ kết thúc ngày (VD: sau 22:00)."""
    itinerary = [
        {"place_id": 1, "start_time": "18:00", "end_time": "20:00", "travel_time_mins": 45},
        {"place_id": 2, "start_time": "20:45", "end_time": "22:45", "travel_time_mins": 30},
    ]
    daily_end_limit = "22:00"

    result = FeasibilityChecker.check_daily_time_limit(itinerary, daily_end_limit)

    assert result["is_feasible"] is False
    assert result["error_code"] == "DAILY_TIME_EXCEEDED"


def test_manual_edit_causes_time_overlap():
    """Edge Case 4: Người dùng chỉnh sửa lịch trình thủ công gây trùng giờ giữa 2 điểm."""
    itinerary = [
        {"place_id": 1, "start_time": "09:00", "end_time": "11:00", "travel_time_mins": 15},
        # Điểm 2 bắt đầu lúc 10:30 -> trùng với điểm 1 (kết thúc 11:00)
        {"place_id": 2, "start_time": "10:30", "end_time": "12:00", "travel_time_mins": 10},
    ]

    result = FeasibilityChecker.check_time_overlap(itinerary)

    assert result["is_feasible"] is False
    assert result["error_code"] == "TIME_OVERLAP"
    assert result["conflicting_items"] == (1, 2)


def test_valid_feasible_itinerary(sample_places):
    """Happy Path: Lịch trình thỏa mãn cả ngân sách, giờ mở cửa, không trùng giờ, không lố giờ."""
    itinerary = [
        {"place_id": 1, "start_time": "08:00", "end_time": "09:30", "travel_time_mins": 0, "estimated_cost": 40000},
        {"place_id": 2, "start_time": "10:00", "end_time": "12:00", "travel_time_mins": 15, "estimated_cost": 65000},
    ]
    result = FeasibilityChecker.validate_all(
        itinerary=itinerary,
        places_map={p["id"]: p for p in sample_places},
        total_budget=500000,
        daily_end_limit="22:00",
    )

    assert result["is_feasible"] is True
    assert result["errors"] == []


# ==========================================
# PHẦN 2: KIỂM THỬ ROUTE_OPTIMIZER.PY
# ==========================================

def test_route_optimizer_minimizes_distance(sample_places):
    """Kiểm tra thuật toán sắp xếp thứ tự tham quan giúp tổng quãng đường ngắn hơn thứ tự đi vòng."""
    # Thứ tự đi vòng: Bảo tàng (1) -> Chợ Bến Thành (3) -> Dinh Độc Lập (2)
    unoptimized_order = [sample_places[0], sample_places[2], sample_places[1]]

    optimized = RouteOptimizer.optimize_route(unoptimized_order, start_point=sample_places[0])

    # Thứ tự tối ưu từ Bảo tàng (1) phải đi qua Dinh Độc Lập (2) rồi mới tới Chợ Bến Thành (3)
    optimized_ids = [p["id"] for p in optimized]
    assert optimized_ids == [1, 2, 3]