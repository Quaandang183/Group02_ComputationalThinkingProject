"""BE05.2 Group B regression tests — Price metadata & Decimal cost engine (B01–B15)."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

from app.modules.planning.logistics_service import compute_trip_budget_summary
from app.modules.planning.place_cost_service import (
    build_budget_status_message,
    compute_nights,
    estimate_itinerary_stop_cost,
    estimate_place_cost,
)


# B01. Ticket per person: 100.000đ x 4 = 400.000đ
def test_b01_ticket_per_person():
    place = {
        "id": "p_ticket",
        "ticket_price": 100000,
        "price_metadata": {
            "currency": "VND",
            "price_min": 100000,
            "price_max": 100000,
            "unit": "ticket",
            "price_type": "ticket",
            "operator": "=",
        },
    }
    est = estimate_place_cost(place, party_size=4)
    assert est.pricing_model == "ticket"
    assert est.known_exact == Decimal("400000.00")
    assert est.is_estimated is False
    assert est.is_unknown is False


# B02. Food/cafe estimated per person: 150.000đ x 4 = 600.000đ (flagged estimated)
def test_b02_food_estimated_per_person():
    place = {
        "id": "p_food",
        "ticket_price": 150000,
        "price_metadata": {
            "currency": "VND",
            "price_min": 150000,
            "price_max": 150000,
            "unit": "per_person",
            "price_type": "estimated_per_person",
            "operator": "=",
        },
    }
    est = estimate_place_cost(place, party_size=4)
    assert est.pricing_model == "estimated_per_person"
    assert est.known_exact == Decimal("600000.00")
    assert est.is_estimated is True
    assert "ước tính" in est.summary_vi.lower()


# B03. Free (0 VND) preserved distinct from None
def test_b03_free_stays_zero():
    place = {
        "id": "p_free",
        "ticket_price": 0.0,
        "price_metadata": {
            "currency": "VND",
            "price_min": 0.0,
            "price_max": 0.0,
            "unit": "ticket",
            "price_type": "ticket",
            "operator": "=",
        },
    }
    est = estimate_place_cost(place, party_size=4)
    assert est.pricing_model == "free"
    assert est.known_exact == Decimal("0.00")
    assert est.is_free is True
    assert est.is_unknown is False


# B04. Unknown price stays None (never converted to 0)
def test_b04_unknown_stays_none():
    place = {
        "id": "p_unknown",
        "ticket_price": None,
        "price_metadata": {
            "currency": "VND",
            "price_min": None,
            "price_max": None,
            "unit": "unknown",
            "price_type": "unknown",
            "operator": None,
        },
    }
    est = estimate_place_cost(place, party_size=4)
    assert est.pricing_model == "unknown"
    assert est.known_exact is None
    assert est.min_total is None
    assert est.max_total is None
    assert est.is_unknown is True


# B05. Room rate: 500.000đ/phòng/đêm, 4 guests, 2 guests/room, 2 nights -> 2 rooms -> 2.000.000đ
def test_b05_room_rate_per_room_per_night():
    place = {
        "id": "homestay_room",
        "ticket_price": None,
        "price_metadata": {
            "currency": "VND",
            "price_min": 500000,
            "price_max": 500000,
            "unit": "per_room_per_night",
            "price_type": "room_rate",
            "operator": "=",
        },
    }
    est = estimate_place_cost(place, party_size=4, nights=2, room_capacity=2)
    assert est.pricing_model == "per_room_per_night"
    assert est.rooms_needed == 2
    assert est.nights == 2
    assert est.known_exact == Decimal("2000000.00")
    assert est.is_lodging_rate is True


# B06. Whole unit rate: 700.000đ/căn/đêm, 1 unit, 2 nights, 4 guests -> 1.400.000đ (NOT x4)
def test_b06_whole_unit_rate_not_multiplied_by_guests():
    place = {
        "id": "villa_unit",
        "ticket_price": None,
        "price_metadata": {
            "currency": "VND",
            "price_min": 700000,
            "price_max": 700000,
            "unit": "per_whole_unit_per_night",
            "price_type": "whole_unit_rate",
            "operator": "=",
        },
    }
    est = estimate_place_cost(place, party_size=4, nights=2, unit_count=1, unit_capacity=6)
    assert est.pricing_model == "per_whole_unit_per_night"
    assert est.known_exact == Decimal("1400000.00")
    assert est.warnings == ()

    # Exceeding unit capacity produces explicit warning without corrupting cost math.
    est_over = estimate_place_cost(place, party_size=8, nights=2, unit_count=1, unit_capacity=6)
    assert est_over.known_exact == Decimal("1400000.00")
    assert any("sức chứa" in w for w in est_over.warnings)


# B07. Price range: 450.000-850.000đ/phòng/đêm, 2 rooms, 2 nights -> min 1.800.000, max 3.400.000
def test_b07_price_range_never_collapses_to_exact():
    room_place = {
        "id": "homestay_range",
        "ticket_price": None,
        "price_metadata": {
            "currency": "VND",
            "price_min": 450000,
            "price_max": 850000,
            "unit": "per_room_per_night",
            "price_type": "room_rate",
            "operator": "range",
        },
    }
    est = estimate_place_cost(room_place, party_size=4, nights=2, room_count=2)
    assert est.is_range is True
    assert est.known_exact is None
    assert est.min_total == Decimal("1800000.00")
    assert est.max_total == Decimal("3400000.00")

    # Per-person range (e.g. restaurant 120k-150k/person x 4)
    food_place = {
        "id": "food_range",
        "ticket_price": 120000,
        "price_metadata": {
            "currency": "VND",
            "price_min": 120000,
            "price_max": 150000,
            "unit": "per_person",
            "price_type": "estimated_per_person",
            "operator": "range",
        },
    }
    est_food = estimate_place_cost(food_place, party_size=4)
    assert est_food.is_range is True
    assert est_food.known_exact is None
    assert est_food.min_total == Decimal("480000.00")
    assert est_food.max_total == Decimal("600000.00")


# B08. Lower bound > 1.000.000đ preserves operator '>' and max_total=None
def test_b08_lower_bound_preserves_operator_and_no_max():
    place = {
        "id": "p_lb",
        "ticket_price": None,
        "price_metadata": {
            "currency": "VND",
            "price_min": 1000000,
            "price_max": None,
            "unit": "unknown",
            "price_type": "lower_bound",
            "operator": ">",
        },
    }
    est = estimate_place_cost(place, party_size=4)
    assert est.pricing_model == "lower_bound"
    assert est.operator == ">"
    assert est.is_lower_bound is True
    assert est.known_exact is None
    assert est.min_total == Decimal("1000000.00")
    assert est.max_total is None


# B09. Odd guest count rounds rooms up (ceil(5/2) = 3)
def test_b09_odd_guest_count_room_rounding():
    place = {
        "id": "homestay_odd",
        "price_metadata": {
            "price_min": 500000,
            "price_max": 500000,
            "unit": "per_room_per_night",
            "price_type": "room_rate",
            "operator": "=",
        },
    }
    est = estimate_place_cost(place, party_size=5, nights=2, room_capacity=2)
    assert est.rooms_needed == 3
    assert est.known_exact == Decimal("3000000.00")


# B10. Missing room capacity returns insufficient data instead of guessing
def test_b10_missing_room_capacity_no_guessing():
    place = {
        "id": "homestay_nocap",
        "price_metadata": {
            "price_min": 500000,
            "price_max": 500000,
            "unit": "per_room_per_night",
            "price_type": "room_rate",
            "operator": "=",
        },
    }
    est = estimate_place_cost(place, party_size=4, nights=2)
    assert est.is_unknown is True
    assert est.known_exact is None
    assert est.insufficient_data_reason == "missing_room_capacity"


# B11. Missing nights & overnight bus actual check-in/check-out night math
def test_b11_missing_nights_and_overnight_bus_nights():
    place = {
        "id": "homestay_nonights",
        "price_metadata": {
            "price_min": 500000,
            "price_max": 500000,
            "unit": "per_room_per_night",
            "price_type": "room_rate",
            "operator": "=",
        },
    }
    est = estimate_place_cost(place, party_size=4, room_count=2, nights=None)
    assert est.is_unknown is True
    assert est.insufficient_data_reason == "missing_nights"

    # Trip spans June 1 (22:00 overnight bus) -> June 4 (4 calendar days), but hotel stay is June 2 14:00 -> June 4 12:00 = 2 nights!
    nights = compute_nights("2026-06-02T14:00:00+07:00", "2026-06-04T12:00:00+07:00")
    assert nights == 2
    assert compute_nights("2026-06-02T14:00:00+07:00", "2026-06-02T18:00:00+07:00") is None


# B12. Confirmed booking price overrides catalog estimate
def test_b12_confirmed_booking_price_preserved():
    place = {
        "id": "homestay_booked",
        "price_metadata": {
            "price_min": 450000,
            "price_max": 850000,
            "unit": "per_room_per_night",
            "price_type": "room_rate",
            "operator": "range",
        },
    }
    est = estimate_place_cost(place, party_size=4, nights=2, room_count=2, confirmed_booking_total=Decimal("2250000"))
    assert est.pricing_model == "confirmed_booking"
    assert est.known_exact == Decimal("2250000.00")
    assert est.is_estimated is False


# B13. No double counting between logistics and itinerary + truthful unknown-cost budget message
def test_b13_no_double_counting_and_truthful_budget_message():
    homestay = SimpleNamespace(
        id="stay_1",
        name="Homestay Đà Lạt",
        category="Stay / Homestay",
        ticket_price=None,
        price_metadata={
            "price_min": 500000,
            "price_max": 500000,
            "unit": "per_room_per_night",
            "price_type": "room_rate",
            "operator": "=",
        },
    )
    sight = SimpleNamespace(
        id="sight_1",
        name="Thác Datanla",
        category="Nature",
        ticket_price=100000,
        price_metadata={"price_min": 100000, "price_max": 100000, "unit": "ticket", "price_type": "ticket", "operator": "="},
    )
    unknown_p = SimpleNamespace(
        id="unk_1",
        name="Chợ Địa Phương",
        category="Culture",
        ticket_price=None,
        price_metadata={"price_min": None, "price_max": None, "unit": "unknown", "price_type": "unknown", "operator": None},
    )
    rows = [
        SimpleNamespace(place_id="stay_1", estimated_cost=None),
        SimpleNamespace(place_id="stay_1", estimated_cost=None),
        SimpleNamespace(place_id="sight_1", estimated_cost=400000.0),
        SimpleNamespace(place_id="unk_1", estimated_cost=None),
    ]
    logistics = {
        "transportation": [
            {"transport_id": "out_1", "direction": "OUTBOUND", "total_cost": "1100000.00", "booking_status": "CONFIRMED"},
        ],
        "accommodations": [
            {"accommodation_id": "acc_1", "place_id": "stay_1", "name": "Homestay Đà Lạt", "total_cost": "2000000.00", "booking_status": "CONFIRMED"},
        ],
    }
    summary = compute_trip_budget_summary(
        total_budget=5000000,
        party_size=4,
        itinerary_rows=rows,
        places_by_id={"stay_1": homestay, "sight_1": sight, "unk_1": unknown_p},
        logistics=logistics,
        actual_expenses_total=Decimal("500000"),
    )
    # 400k (sight) + 1.1M (bus) + 2M (homestay counted ONCE!) = 3.5M
    assert summary["known_estimated_total"] == 3500000.0
    assert summary["known_accommodation_total"] == 2000000.0
    assert summary["unknown_cost_items_count"] == 1
    assert summary["has_unknown_costs"] is True
    assert summary["within_budget_certain"] is None
    assert "3.500.000đ" in summary["budget_status_message"]
    assert "1 khoản chưa có thông tin giá" in summary["budget_status_message"]

    # Direct check of exact prompt example: 5M budget, 3.5M known, 2 unknown
    msg, certain = build_budget_status_message(
        total_budget=Decimal("5000000"),
        known_total=Decimal("3500000"),
        unknown_count=2,
    )
    assert certain is None
    assert "3.500.000đ" in msg
    assert "2 khoản chưa có thông tin giá" in msg
    assert "chắc chắn" not in msg.lower()


# B14. Manual override cost preserved when party_size changes
def test_b14_manual_cost_preserved_on_party_size_change():
    place = SimpleNamespace(
        id="p_1",
        ticket_price=100000.0,
        price_metadata={"price_min": 100000, "price_max": 100000, "unit": "ticket", "price_type": "ticket", "operator": "="},
    )
    # Auto cost for 2 people = 200,000 -> grows to 4 people -> updates to 400,000.
    auto_new, _ = estimate_itinerary_stop_cost(place, party_size=4, stored_cost=200000.0, previous_party_size=2)
    assert auto_new == Decimal("400000.00")

    # Manual override = 350,000 (differs from 2*100k=200k) -> grows to 4 people -> PRESERVED at 350,000!
    manual_new, manual_est = estimate_itinerary_stop_cost(place, party_size=4, stored_cost=350000.0, previous_party_size=2)
    assert manual_new == Decimal("350000.00")
    assert manual_est.pricing_model == "manual_override"


# B15. Pure Decimal arithmetic (no float inaccuracy)
def test_b15_decimal_precision_no_float_drift():
    place = {
        "id": "p_dec",
        "price_metadata": {
            "price_min": "33333.33",
            "price_max": "33333.33",
            "unit": "ticket",
            "price_type": "ticket",
            "operator": "=",
        },
    }
    est = estimate_place_cost(place, party_size=3)
    assert isinstance(est.known_exact, Decimal)
    assert est.known_exact == Decimal("99999.99")
