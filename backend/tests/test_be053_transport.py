"""BE05.3 Transport Recommendation Regression Tests (T01–T08)."""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from app.modules.planning.logistics_service import (
    merge_checklist_items,
    normalize_transport_legs,
)
from app.modules.planning.transport_recommender import (
    load_bus_routes_catalog,
    load_transport_reference,
    normalize_city_name,
    recommend_roundtrip_transport,
)

LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


# ==============================================================================
# T01 — TP.HCM -> Đà Lạt overnight bus read dynamically from transport_reference
# ==============================================================================

def test_t01_hcm_to_dalat_overnight_bus_dynamic_catalog():
    """T01: Reads real transport_reference.json dynamically without hardcoded schedules."""
    ref = load_transport_reference()
    assert len(ref["routes"]) >= 2

    res = recommend_roundtrip_transport(
        origin_city="TP.HCM",
        destination_city="Đà Lạt",
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        party_size=4,
        budget_vnd=5_000_000,
    )
    assert res.status == "RECOMMENDED"
    assert len(res.transportation) == 2

    outbound = next(leg for leg in res.transportation if leg["direction"] == "OUTBOUND")
    ret = next(leg for leg in res.transportation if leg["direction"] == "RETURN")

    # Values come dynamically from transport_reference.json
    assert outbound["provider_name"] == "Phương Trang (FUTA Bus Lines)"
    assert outbound["departure_location"] == "Bến xe Miền Đông Mới"
    assert outbound["arrival_location"] == "Bến xe Liên tỉnh Đà Lạt"
    assert outbound["departure_at"] == "2027-03-10T23:00:00+07:00"
    assert outbound["arrival_at"] == "2027-03-11T06:00:00+07:00"
    assert outbound["meeting_at"] == "2027-03-10T22:30:00+07:00"
    assert outbound["meeting_time_source"] == "SYSTEM_SUGGESTED"
    assert outbound["price_min_per_person"] == 290000
    assert outbound["price_max_per_person"] == 350000
    assert outbound["booking_status"] == "NOT_BOOKED"
    assert outbound["selection_state"] == "SUGGESTED"
    assert outbound["verification_status"] == "UNVERIFIED"
    assert outbound["data_source"] == "CATALOG"
    assert outbound["lookup_url"] == "https://futabus.vn/"
    assert outbound["checked_at"] == "2026-12-17"

    # Return leg anchored to end_date (2027-03-12)
    assert ret["departure_at"] == "2027-03-12T14:00:00+07:00"
    assert ret["arrival_at"] == "2027-03-12T21:00:00+07:00"
    assert ret["meeting_at"] == "2027-03-12T13:30:00+07:00"
    assert ret["meeting_time_source"] == "SYSTEM_SUGGESTED"
    assert ret["booking_status"] == "NOT_BOOKED"

    # Normalize legs and verify bounded range pricing (4 pax * 290k..350k = 1,160,000..1,400,000 per leg)
    norm = normalize_transport_legs(
        res.transportation,
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        default_party_size=4,
    )
    for leg in norm:
        assert leg["total_cost"] is None
        assert leg["total_cost_min"] == "1160000.00"
        assert leg["total_cost_max"] == "1400000.00"
        assert leg["cost_status"] == "RANGE"
        assert leg["meeting_time_source"] == "SYSTEM_SUGGESTED"


# ==============================================================================
# T02 — City alias normalization
# ==============================================================================

@pytest.mark.parametrize(
    "origin_alias",
    ["TP.HCM", "TP. Hồ Chí Minh", "Hồ Chí Minh", "HCM", "Sài Gòn", "sai gon", "Ho Chi Minh City"],
)
@pytest.mark.parametrize(
    "dest_alias",
    ["Đà Lạt", "Đà Lạt, Lâm Đồng", "Da Lat", "dalat"],
)
def test_t02_city_alias_normalization(origin_alias: str, dest_alias: str):
    """T02: All reasonable TP.HCM and Đà Lạt aliases resolve to matching intercity routes."""
    assert normalize_city_name(origin_alias) == "tphcm"
    assert normalize_city_name(dest_alias) == "dalat"

    res = recommend_roundtrip_transport(
        origin_city=origin_alias,
        destination_city=dest_alias,
        start_date=date(2027, 4, 1),
        end_date=date(2027, 4, 3),
        party_size=2,
    )
    assert res.status == "RECOMMENDED"
    assert len(res.transportation) == 2


# ==============================================================================
# T03 — Overnight rollover across day, month, and year boundaries
# ==============================================================================

@pytest.mark.parametrize(
    "start_d,end_d,expected_arr_date",
    [
        (date(2027, 3, 10), date(2027, 3, 12), "2027-03-11"),   # cross-day
        (date(2027, 1, 31), date(2027, 2, 2), "2027-02-01"),    # cross-month
        (date(2026, 12, 31), date(2027, 1, 2), "2027-01-01"),   # cross-year
    ],
)
def test_t03_overnight_rollover_day_month_year(start_d: date, end_d: date, expected_arr_date: str):
    """T03: Overnight 23:00 -> 06:00 rolls correctly over day, month, and year boundaries."""
    res = recommend_roundtrip_transport(
        origin_city="TP.HCM",
        destination_city="Đà Lạt",
        start_date=start_d,
        end_date=end_d,
        party_size=2,
    )
    assert res.status == "RECOMMENDED"
    outbound = next(leg for leg in res.transportation if leg["direction"] == "OUTBOUND")
    ret = next(leg for leg in res.transportation if leg["direction"] == "RETURN")

    assert outbound["departure_at"].startswith(f"{start_d.isoformat()}T23:00:00")
    assert outbound["arrival_at"].startswith(f"{expected_arr_date}T06:00:00")
    assert ret["departure_at"].startswith(f"{end_d.isoformat()}T14:00:00")
    assert ret["arrival_at"].startswith(f"{end_d.isoformat()}T21:00:00")
    assert res.outbound_arrival_at == datetime.fromisoformat(f"{expected_arr_date}T06:00:00+07:00")
    assert res.return_departure_at == datetime.fromisoformat(f"{end_d.isoformat()}T14:00:00+07:00")


# ==============================================================================
# T04 — 5-day trip return anchored to end_date (NOT hardcoded day_offset=2!)
# ==============================================================================

def test_t04_five_day_trip_return_anchored_to_end_date():
    """T04: 5-day trip return departs on Day 5 (end_date), never hardcoded to start_date + 2."""
    res = recommend_roundtrip_transport(
        origin_city="TP.HCM",
        destination_city="Đà Lạt",
        start_date=date(2027, 5, 1),
        end_date=date(2027, 5, 5),
        party_size=4,
    )
    assert res.status == "RECOMMENDED"
    ret = next(leg for leg in res.transportation if leg["direction"] == "RETURN")
    assert ret["departure_at"] == "2027-05-05T14:00:00+07:00"
    assert ret["arrival_at"] == "2027-05-05T21:00:00+07:00"


# ==============================================================================
# T05 — Missing origin_city never defaults to TP.HCM
# ==============================================================================

def test_t05_missing_origin_city_no_fake_route():
    """T05: Missing origin_city returns MISSING_ORIGIN without assuming TP.HCM."""
    res = recommend_roundtrip_transport(
        origin_city=None,
        destination_city="Đà Lạt",
        start_date=date(2027, 5, 1),
        end_date=date(2027, 5, 3),
        party_size=4,
    )
    assert res.status == "MISSING_ORIGIN"
    assert res.transportation == []
    assert res.needs_user_confirmation is True
    assert any("origin_city" in w or "xuất phát" in w.lower() for w in res.warnings)


# ==============================================================================
# T06 — Unavailable mode (FLIGHT / TRAIN): no fabrication, no silent switch
# ==============================================================================

@pytest.mark.parametrize("mode", ["FLIGHT", "TRAIN"])
def test_t06_unavailable_flight_or_train_no_fabrication_no_silent_switch(mode: str):
    """T06: Requesting FLIGHT or TRAIN with no catalog data never fabricates flights or silently switches to bus."""
    res = recommend_roundtrip_transport(
        origin_city="TP.HCM",
        destination_city="Đà Lạt",
        start_date=date(2027, 5, 1),
        end_date=date(2027, 5, 3),
        party_size=4,
        preferences={"preferred_transport_mode": mode},
    )
    assert res.status == "MODE_UNAVAILABLE"
    assert res.transportation == []
    assert res.needs_user_confirmation is True
    assert len(res.alternatives) >= 1
    assert all(alt["transport_mode"] == "BUS" for alt in res.alternatives)
    assert any("xác nhận" in w.lower() for w in res.warnings)


# ==============================================================================
# T07 — Private vehicle: NOT_REQUIRED booking, no bus ticket checklist task
# ==============================================================================

@pytest.mark.parametrize("mode", ["PRIVATE_CAR", "MOTORBIKE"])
def test_t07_private_vehicle_no_ticket_booking_required(mode: str):
    """T07: PRIVATE_CAR / MOTORBIKE sets booking_status=NOT_REQUIRED and creates no ticket booking task."""
    res = recommend_roundtrip_transport(
        origin_city="TP.HCM",
        destination_city="Đà Lạt",
        start_date=date(2027, 5, 1),
        end_date=date(2027, 5, 3),
        party_size=4,
        preferences={"preferred_transport_mode": mode, "departure_point": "Quận 1, TP.HCM"},
    )
    assert res.status == "PRIVATE_VEHICLE"
    assert len(res.transportation) == 2
    for leg in res.transportation:
        assert leg["transport_mode"] == mode
        assert leg["booking_status"] == "NOT_REQUIRED"

    norm = normalize_transport_legs(
        res.transportation,
        start_date=date(2027, 5, 1),
        end_date=date(2027, 5, 3),
        default_party_size=4,
    )
    cl = merge_checklist_items([], logistics={"transportation": norm, "accommodations": []})
    assert not any("Đặt vé" in item["label"] for item in cl)


# ==============================================================================
# T08 — Local buses, airport shuttle, and taxis are NEVER selected as intercity
# ==============================================================================

def test_t08_never_selects_local_bus_shuttle_or_taxi_as_intercity():
    """T08: Only route_type=='intercity_bus' from dalat_bus_routes.json can be selected."""
    all_routes = load_bus_routes_catalog()
    non_intercity_ids = {
        r["route_id"] for r in all_routes if r.get("route_type") != "intercity_bus"
    }
    assert non_intercity_ids, "Expected local/shuttle/taxi routes in dalat_bus_routes.json"

    # Secondary route (Nha Trang -> Đà Lạt) uses dalat_bus_routes.json intercity_bus only
    res = recommend_roundtrip_transport(
        origin_city="Nha Trang",
        destination_city="Đà Lạt",
        start_date=date(2027, 5, 1),
        end_date=date(2027, 5, 3),
        party_size=2,
        reference_data={"routes": []},  # Force fallback to dalat_bus_routes.json
    )
    assert res.status == "RECOMMENDED"
    for leg in res.transportation:
        for bad_id in non_intercity_ids:
            assert bad_id not in leg["transport_id"]

    # Unknown origin city must NOT match airport_shuttle or local_bus!
    res_unknown = recommend_roundtrip_transport(
        origin_city="Sân bay Liên Khương",
        destination_city="Đà Lạt",
        start_date=date(2027, 5, 1),
        end_date=date(2027, 5, 3),
        party_size=2,
        reference_data={"routes": []},
    )
    assert res_unknown.status == "ROUTE_UNAVAILABLE"
    assert res_unknown.transportation == []


def test_t09_trip_too_short_detected_without_extending_dates():
    """1-day trip TP.HCM -> Đà Lạt overnight arrives after end_date -> TRIP_TOO_SHORT."""
    res = recommend_roundtrip_transport(
        origin_city="TP.HCM",
        destination_city="Đà Lạt",
        start_date=date(2027, 5, 1),
        end_date=date(2027, 5, 1),
        party_size=2,
    )
    assert res.status == "TRIP_TOO_SHORT"
    assert res.transportation == []
    assert res.needs_user_confirmation is True


def test_t10_user_confirmed_transport_never_overwritten():
    """User-provided/CONFIRMED transport legs are always preserved untouched."""
    user_legs = [
        {
            "transport_id": "user-out-1",
            "direction": "OUTBOUND",
            "transport_mode": "BUS",
            "provider_name": "Thành Bưởi",
            "departure_at": "2027-05-01T08:00:00+07:00",
            "arrival_at": "2027-05-01T15:00:00+07:00",
            "booking_status": "CONFIRMED",
            "selection_state": "USER_CONFIRMED",
            "total_cost": 1_200_000,
        },
        {
            "transport_id": "user-ret-1",
            "direction": "RETURN",
            "transport_mode": "BUS",
            "provider_name": "Thành Bưởi",
            "departure_at": "2027-05-03T13:00:00+07:00",
            "arrival_at": "2027-05-03T20:00:00+07:00",
            "booking_status": "CONFIRMED",
            "selection_state": "USER_CONFIRMED",
            "total_cost": 1_200_000,
        },
    ]
    res = recommend_roundtrip_transport(
        origin_city="TP.HCM",
        destination_city="Đà Lạt",
        start_date=date(2027, 5, 1),
        end_date=date(2027, 5, 3),
        party_size=4,
        existing_transportation=user_legs,
    )
    assert res.status == "USER_PROVIDED_KEPT"
    assert [l["transport_id"] for l in res.transportation] == ["user-out-1", "user-ret-1"]
    assert res.transportation[0]["provider_name"] == "Thành Bưởi"
