"""BE05.3 Accommodation Recommendation Regression Tests (A01–A10)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.database.seed import map_place_record
from app.modules.planning.accommodation_recommender import (
    compute_stay_window,
    load_accommodation_reference,
    recommend_trip_accommodation,
)
from app.modules.planning.logistics_service import (
    merge_checklist_items,
    normalize_accommodations,
)

LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
RAW_CATALOG_PATH = Path(__file__).resolve().parents[1] / "app" / "database" / "raw_data" / "dalat_places_cleaned.json"


@dataclass
class _FakePlace:
    id: str
    name: str
    city: str
    category: str
    address: str | None = None
    latitude: float | None = 11.94
    longitude: float | None = 108.44
    rating_score: float | None = 4.5
    ticket_price: float | None = None
    price_metadata: dict[str, Any] | None = None
    verification_status: str = "verified"


def _load_real_dalat_places_map() -> dict[str, _FakePlace]:
    raw = json.loads(RAW_CATALOG_PATH.read_text(encoding="utf-8"))
    now = datetime(2026, 6, 1, 0, 0, tzinfo=ZoneInfo("UTC"))
    out: dict[str, _FakePlace] = {}
    for rec in raw:
        m = map_place_record(rec, now)
        out[m["id"]] = _FakePlace(
            id=m["id"],
            name=m["name"],
            city=m.get("city") or "Đà Lạt",
            category=m.get("category") or "",
            address=m.get("address"),
            latitude=m.get("latitude"),
            longitude=m.get("longitude"),
            rating_score=m.get("rating_score"),
            ticket_price=m.get("ticket_price"),
            price_metadata=m.get("price_metadata"),
            verification_status=m.get("verification_status") or "verified",
        )
    return out


# ==============================================================================
# A01 & A02 — Room count from guest_count and room_capacity
# ==============================================================================

def test_a01_four_guests_capacity_two_gives_two_rooms():
    """A01: 4 guests, room_capacity=2 -> 2 rooms, exact range 900k–1.7M for 1 night at Nhà Gió."""
    places = _load_real_dalat_places_map()
    single = {"homestay_dalat_001": places["homestay_dalat_001"]}
    res = recommend_trip_accommodation(
        destination_city="Đà Lạt",
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        party_size=4,
        db_places_by_id=single,
        outbound_arrival_at=datetime(2027, 3, 11, 6, 0, tzinfo=LOCAL_TZ),
        return_departure_at=datetime(2027, 3, 12, 14, 0, tzinfo=LOCAL_TZ),
    )
    assert res.status == "RECOMMENDED"
    assert res.nights == 1
    assert len(res.accommodations) == 1

    norm = normalize_accommodations(
        res.accommodations,
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        default_party_size=4,
        catalog_places=single,
    )
    stay = norm[0]
    assert stay["room_count"] == 2
    assert stay["room_count_source"] == "DERIVED_FROM_CAPACITY"
    assert stay["nights"] == 1
    assert stay["total_cost"] is None
    assert stay["total_cost_min"] == "900000.00"
    assert stay["total_cost_max"] == "1700000.00"
    assert stay["cost_status"] == "RANGE"
    assert stay["booking_status"] == "NOT_BOOKED"
    assert stay["price_verified"] is False
    assert stay["availability_verified"] is False


def test_a02_five_guests_capacity_two_gives_three_rooms():
    """A02: 5 guests, room_capacity=2 -> ceil(5/2) = 3 rooms."""
    places = _load_real_dalat_places_map()
    single = {"homestay_dalat_001": places["homestay_dalat_001"]}
    res = recommend_trip_accommodation(
        destination_city="Đà Lạt",
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        party_size=5,
        db_places_by_id=single,
        outbound_arrival_at=datetime(2027, 3, 11, 6, 0, tzinfo=LOCAL_TZ),
        return_departure_at=datetime(2027, 3, 12, 14, 0, tzinfo=LOCAL_TZ),
    )
    norm = normalize_accommodations(
        res.accommodations,
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        default_party_size=5,
        catalog_places=single,
    )
    assert norm[0]["room_count"] == 3
    assert norm[0]["total_cost_min"] == "1350000.00"
    assert norm[0]["total_cost_max"] == "2550000.00"


# ==============================================================================
# A03 & A04 — Whole-unit capacity (homestay_dalat_006: capacity 4)
# ==============================================================================

def test_a03_whole_unit_sufficient_capacity_four_guests_one_unit():
    """A03: homestay_dalat_006 (capacity 4) with 4 guests -> 1 unit, 700k–1.6M for 1 night."""
    places = _load_real_dalat_places_map()
    single = {"homestay_dalat_006": places["homestay_dalat_006"]}
    res = recommend_trip_accommodation(
        destination_city="Đà Lạt",
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        party_size=4,
        db_places_by_id=single,
        outbound_arrival_at=datetime(2027, 3, 11, 6, 0, tzinfo=LOCAL_TZ),
        return_departure_at=datetime(2027, 3, 12, 14, 0, tzinfo=LOCAL_TZ),
    )
    assert res.status == "RECOMMENDED"
    norm = normalize_accommodations(
        res.accommodations,
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        default_party_size=4,
        catalog_places=single,
    )
    assert norm[0]["pricing_mode"] == "PER_WHOLE_UNIT_PER_NIGHT"
    assert norm[0]["unit_count"] == 1
    assert norm[0]["total_cost_min"] == "700000.00"
    assert norm[0]["total_cost_max"] == "1600000.00"


def test_a04_whole_unit_six_guests_auto_two_units_and_user_one_unit_warns():
    """A04: homestay_dalat_006 (cap 4) with 6 guests -> auto uses 2 units; user selecting 1 unit warns."""
    places = _load_real_dalat_places_map()
    single = {"homestay_dalat_006": places["homestay_dalat_006"]}

    # Auto recommendation -> ceil(6/4) = 2 units!
    res = recommend_trip_accommodation(
        destination_city="Đà Lạt",
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        party_size=6,
        db_places_by_id=single,
        outbound_arrival_at=datetime(2027, 3, 11, 6, 0, tzinfo=LOCAL_TZ),
        return_departure_at=datetime(2027, 3, 12, 14, 0, tzinfo=LOCAL_TZ),
    )
    norm_auto = normalize_accommodations(
        res.accommodations,
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        default_party_size=6,
        catalog_places=single,
    )
    assert norm_auto[0]["unit_count"] == 2
    assert norm_auto[0]["total_cost_min"] == "1400000.00"
    assert norm_auto[0]["total_cost_max"] == "3200000.00"

    # User explicitly selects 1 unit -> preserved with capacity warning!
    user_choice = [{
        "accommodation_id": "user-stay-1",
        "place_id": "homestay_dalat_006",
        "name": places["homestay_dalat_006"].name,
        "checkin_at": "2027-03-11T14:00:00+07:00",
        "checkout_at": "2027-03-12T12:00:00+07:00",
        "pricing_mode": "PER_WHOLE_UNIT_PER_NIGHT",
        "unit_count": 1,
        "room_capacity": 4,
        "guest_count": 6,
    }]
    norm_user = normalize_accommodations(
        user_choice,
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        default_party_size=6,
        catalog_places=single,
    )
    assert norm_user[0]["unit_count"] == 1
    assert norm_user[0]["total_cost_min"] == "700000.00"
    assert norm_user[0]["total_cost_max"] == "1600000.00"
    assert any("sức chứa" in w.lower() for w in norm_user[0]["cost_warnings"])


# ==============================================================================
# A05 — Unknown capacity never defaults to 1 room
# ==============================================================================

def test_a05_unknown_capacity_returns_insufficient_data_no_default_one_room():
    """A05: Lodging without capacity or user room_count -> INSUFFICIENT_DATA, room_count=None."""
    no_cap_place = _FakePlace(
        id="custom_hotel_nocap",
        name="Khách sạn Không Rõ Sức Chứa",
        city="Đà Lạt",
        category="Khách sạn",
        price_metadata={
            "price_min": 500000,
            "price_max": 700000,
            "unit": "per_room_per_night",
            "price_type": "room_rate",
            "operator": "range",
        },
    )
    res = recommend_trip_accommodation(
        destination_city="Đà Lạt",
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        party_size=6,
        db_places_by_id={no_cap_place.id: no_cap_place},
        reference_entries=[],  # No reference capacity
        outbound_arrival_at=datetime(2027, 3, 11, 6, 0, tzinfo=LOCAL_TZ),
        return_departure_at=datetime(2027, 3, 12, 14, 0, tzinfo=LOCAL_TZ),
    )
    assert res.status == "RECOMMENDED"
    norm = normalize_accommodations(
        res.accommodations,
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        default_party_size=6,
        catalog_places={no_cap_place.id: no_cap_place},
    )
    assert norm[0]["room_count"] is None
    assert norm[0]["total_cost"] is None
    assert norm[0]["cost_status"] == "INSUFFICIENT_DATA"
    assert any("số phòng" in w.lower() or "sức chứa" in w.lower() for w in norm[0]["cost_warnings"])


# ==============================================================================
# A06 — accommodation_required=False skips lodging & checklist task
# ==============================================================================

def test_a06_accommodation_not_required_skips_stay_and_checklist():
    """A06: accommodation_required=False returns NOT_REQUIRED and zero lodging checklist items."""
    places = _load_real_dalat_places_map()
    res = recommend_trip_accommodation(
        destination_city="Đà Lạt",
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        party_size=4,
        db_places_by_id=places,
        accommodation_required=False,
    )
    assert res.status == "NOT_REQUIRED"
    assert res.accommodations == []
    assert res.nights == 0

    cl = merge_checklist_items([], logistics={"transportation": [], "accommodations": []})
    assert not any(c["category"] == "Lưu trú" for c in cl)


# ==============================================================================
# A07 — Overnight bus night count (Day 1 23:00 -> Day 2 06:00 -> Day 3 12:00 = 1 night!)
# ==============================================================================

def test_a07_overnight_bus_counts_one_night_not_two():
    """A07: Bus sleeping night (Day 1 23:00 -> Day 2 06:00) is NEVER billed as a hotel night."""
    ci, co, nights = compute_stay_window(
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        outbound_arrival_at=datetime(2027, 3, 11, 6, 0, tzinfo=LOCAL_TZ),
        return_departure_at=datetime(2027, 3, 12, 14, 0, tzinfo=LOCAL_TZ),
    )
    assert nights == 1
    assert ci == datetime(2027, 3, 11, 14, 0, tzinfo=LOCAL_TZ)
    assert co == datetime(2027, 3, 12, 12, 0, tzinfo=LOCAL_TZ)

    # 5-day trip with overnight outbound: Day 2 check-in -> Day 5 check-out = 3 nights (NOT 4)
    ci5, co5, nights5 = compute_stay_window(
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 14),
        outbound_arrival_at=datetime(2027, 3, 11, 6, 0, tzinfo=LOCAL_TZ),
        return_departure_at=datetime(2027, 3, 14, 14, 0, tzinfo=LOCAL_TZ),
    )
    assert nights5 == 3
    assert ci5.date() == date(2027, 3, 11)
    assert co5.date() == date(2027, 3, 14)


# ==============================================================================
# A08 & A09 — CONFIRMED booking & manual price never replaced
# ==============================================================================

def test_a08_a09_confirmed_booking_and_manual_price_preserved():
    """A08 & A09: Existing CONFIRMED accommodation and manual price are never replaced."""
    places = _load_real_dalat_places_map()
    confirmed = [{
        "accommodation_id": "user-confirmed-stay",
        "place_id": "homestay_dalat_001",
        "name": "Nhà Gió Homestay",
        "checkin_at": "2027-03-11T14:00:00+07:00",
        "checkout_at": "2027-03-12T12:00:00+07:00",
        "room_count": 2,
        "room_capacity": 2,
        "guest_count": 4,
        "nights": 1,
        "total_cost": 1_100_000,
        "booking_status": "CONFIRMED",
        "selection_state": "USER_CONFIRMED",
    }]
    res = recommend_trip_accommodation(
        destination_city="Đà Lạt",
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        party_size=4,
        db_places_by_id=places,
        existing_accommodations=confirmed,
    )
    assert res.status == "USER_PROVIDED_KEPT"
    assert len(res.accommodations) == 1
    assert res.accommodations[0]["accommodation_id"] == "user-confirmed-stay"
    assert res.accommodations[0]["booking_status"] == "CONFIRMED"

    norm = normalize_accommodations(
        res.accommodations,
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        default_party_size=4,
        catalog_places=places,
    )
    assert norm[0]["total_cost"] == "1100000.00"
    assert norm[0]["cost_status"] == "CONFIRMED_MANUAL"


# ==============================================================================
# A10 — Reference entry missing from DB or unverified is skipped (no fake Place)
# ==============================================================================

def test_a10_reference_entry_missing_or_unverified_in_db_is_skipped():
    """A10: Entries in accommodation_reference.json not verified in live DB are never returned."""
    refs = load_accommodation_reference()
    assert len(refs) >= 10

    unverified_stay = _FakePlace(
        id="homestay_dalat_001",
        name="Nhà Gió Homestay",
        city="Đà Lạt",
        category="Homestay",
        verification_status="needs_review",  # NOT verified!
        price_metadata={"price_min": 450000, "price_max": 850000, "unit": "per_room_per_night", "price_type": "room_rate", "operator": "range"},
    )
    # DB only has 1 unverified stay + 0 other lodging places
    res = recommend_trip_accommodation(
        destination_city="Đà Lạt",
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        party_size=4,
        db_places_by_id={"homestay_dalat_001": unverified_stay},
        outbound_arrival_at=datetime(2027, 3, 11, 6, 0, tzinfo=LOCAL_TZ),
        return_departure_at=datetime(2027, 3, 12, 14, 0, tzinfo=LOCAL_TZ),
    )
    assert res.status == "NO_CANDIDATE"
    assert res.accommodations == []


def test_a11_deterministic_ranking_returns_one_primary_and_up_to_two_alternatives():
    """Full Dalat catalog produces 1 primary stay + up to 2 deterministic alternatives."""
    places = _load_real_dalat_places_map()
    res1 = recommend_trip_accommodation(
        destination_city="Đà Lạt",
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        party_size=4,
        db_places_by_id=places,
        outbound_arrival_at=datetime(2027, 3, 11, 6, 0, tzinfo=LOCAL_TZ),
        return_departure_at=datetime(2027, 3, 12, 14, 0, tzinfo=LOCAL_TZ),
        remaining_budget_vnd=2_500_000,
    )
    res2 = recommend_trip_accommodation(
        destination_city="Đà Lạt",
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        party_size=4,
        db_places_by_id=places,
        outbound_arrival_at=datetime(2027, 3, 11, 6, 0, tzinfo=LOCAL_TZ),
        return_departure_at=datetime(2027, 3, 12, 14, 0, tzinfo=LOCAL_TZ),
        remaining_budget_vnd=2_500_000,
    )
    assert res1.status == "RECOMMENDED"
    assert len(res1.accommodations) == 1
    assert 1 <= len(res1.alternatives) <= 2
    assert res1.accommodations[0]["place_id"] == res2.accommodations[0]["place_id"]
    assert [a["place_id"] for a in res1.alternatives] == [a["place_id"] for a in res2.alternatives]
