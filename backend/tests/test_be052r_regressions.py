"""BE05.2-R Independent Review Regression Tests (R01–R04)."""
from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from app.api import trip_routes
from app.core.security import create_access_token, get_password_hash
from app.database.models import Itinerary, Place, Trip, TripMember, User
from app.database.seed import map_place_record
from app.modules.planning.feasibility_checker import check_plan_feasibility
from app.modules.planning.logistics_service import (
    LOGISTICS_META_KEY,
    compute_trip_budget_summary,
    normalize_accommodations,
)
from app.modules.planning.place_cost_service import (
    build_budget_status_message,
    estimate_place_cost,
)

RAW_CATALOG_PATH = Path(__file__).resolve().parents[1] / "app" / "database" / "raw_data" / "dalat_places_cleaned.json"


def _future_weekday(target_weekday: int, min_days_ahead: int = 5) -> date:
    d = date.today() + timedelta(days=min_days_ahead)
    while d.weekday() != target_weekday:
        d += timedelta(days=1)
    return d


def _create_user(db_session, email: str, full_name: str) -> tuple[User, dict[str, str]]:
    user = User(email=email, full_name=full_name, hashed_password=get_password_hash("ReviewPass123!"))
    db_session.add(user)
    db_session.commit()
    return user, {"Authorization": f"Bearer {create_access_token({'sub': user.id})}"}


def _load_real_mapped_catalog() -> list[dict]:
    raw = json.loads(RAW_CATALOG_PATH.read_text(encoding="utf-8"))
    now = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
    return [map_place_record(r, now) for r in raw]


# ==============================================================================
# R01 — ACCOMMODATION ROOM COUNT & CAPACITY (SERVICE + API)
# ==============================================================================

def test_r01_service_room_derivation_missing_and_warnings():
    start_d, end_d = date(2027, 2, 10), date(2027, 2, 12)

    # 1. 6 guests, room_capacity=2, 2 nights, 500k/room -> 3 rooms, total 3,000,000
    derived_6 = normalize_accommodations(
        [{
            "accommodation_id": "s6",
            "name": "Homestay 6 Khách",
            "guest_count": 6,
            "room_capacity": 2,
            "nights": 2,
            "price_per_room_per_night": 500000,
        }],
        start_date=start_d,
        end_date=end_d,
        default_party_size=6,
    )[0]
    assert derived_6["room_count"] == 3
    assert derived_6["room_count_source"] == "DERIVED_FROM_CAPACITY"
    assert derived_6["total_cost"] == "3000000.00"
    assert derived_6["cost_status"] == "EXACT"
    assert derived_6["cost_warnings"] == []

    # 2. 5 guests, room_capacity=2 -> 3 rooms
    derived_5 = normalize_accommodations(
        [{
            "accommodation_id": "s5",
            "name": "Homestay 5 Khách",
            "guest_count": 5,
            "room_capacity": 2,
            "nights": 2,
            "price_per_room_per_night": 500000,
        }],
        start_date=start_d,
        end_date=end_d,
        default_party_size=5,
    )[0]
    assert derived_5["room_count"] == 3
    assert derived_5["room_count_source"] == "DERIVED_FROM_CAPACITY"
    assert derived_5["total_cost"] == "3000000.00"

    # 3. 6 guests, missing both room_count and room_capacity -> UNKNOWN room_count, total_cost=None, warning!
    missing = normalize_accommodations(
        [{
            "accommodation_id": "s_miss",
            "name": "Homestay Thiếu Phòng",
            "guest_count": 6,
            "nights": 2,
            "price_per_room_per_night": 500000,
        }],
        start_date=start_d,
        end_date=end_d,
        default_party_size=6,
    )[0]
    assert missing["room_count"] is None
    assert missing["room_count_source"] == "UNKNOWN"
    assert missing["total_cost"] is None
    assert missing["cost_status"] == "INSUFFICIENT_DATA"
    assert any("chưa đủ dữ liệu" in w.lower() for w in missing["cost_warnings"])

    # 4. 6 guests, user inputs 2 rooms, room_capacity=2 -> keeps 2 rooms & warns insufficient capacity
    under_cap = normalize_accommodations(
        [{
            "accommodation_id": "s_under",
            "name": "Homestay 2 Phòng",
            "guest_count": 6,
            "room_count": 2,
            "room_capacity": 2,
            "nights": 2,
            "price_per_room_per_night": 500000,
        }],
        start_date=start_d,
        end_date=end_d,
        default_party_size=6,
    )[0]
    assert under_cap["room_count"] == 2
    assert under_cap["room_count_source"] == "USER_PROVIDED"
    assert under_cap["total_cost"] == "2000000.00"
    assert any("không đủ" in w.lower() for w in under_cap["cost_warnings"])

    # 5. 6 guests, 1 whole unit, 2 nights, range 700k-1.6M/unit/night -> 1.4M-3.2M for whole group
    whole_unit = normalize_accommodations(
        [{
            "accommodation_id": "s_unit",
            "name": "Villa Nguyên Căn",
            "pricing_mode": "PER_WHOLE_UNIT_PER_NIGHT",
            "guest_count": 6,
            "unit_count": 1,
            "nights": 2,
            "price_min_per_night": 700000,
            "price_max_per_night": 1600000,
        }],
        start_date=start_d,
        end_date=end_d,
        default_party_size=6,
    )[0]
    assert whole_unit["pricing_mode"] == "PER_WHOLE_UNIT_PER_NIGHT"
    assert whole_unit["unit_count"] == 1
    assert whole_unit["total_cost"] is None
    assert whole_unit["total_cost_min"] == "1400000.00"
    assert whole_unit["total_cost_max"] == "3200000.00"
    assert whole_unit["cost_status"] == "RANGE"

    # 6. CONFIRMED booking with manual total_cost preserved during budget recalculation
    confirmed_manual = normalize_accommodations(
        [{
            "accommodation_id": "s_conf",
            "name": "Khách Sạn Đã Đặt",
            "guest_count": 6,
            "nights": 2,
            "price_per_room_per_night": 500000,
            "total_cost": 2750000,
            "booking_status": "CONFIRMED",
        }],
        start_date=start_d,
        end_date=end_d,
        default_party_size=6,
    )[0]
    assert confirmed_manual["total_cost"] == "2750000.00"
    assert confirmed_manual["cost_status"] == "CONFIRMED_MANUAL"
    assert confirmed_manual["booking_status"] == "CONFIRMED"
    bs = compute_trip_budget_summary(
        total_budget=10000000,
        party_size=6,
        itinerary_rows=[],
        places_by_id={},
        logistics={"transportation": [], "accommodations": [confirmed_manual]},
    )
    assert bs["known_accommodation_total"] == 2750000.0
    assert bs["has_unknown_costs"] is False


def test_r01_api_create_update_and_read_trip_accommodations(client, db_session):
    """Verify R01 end-to-end across POST /trips, PUT /logistics, and GET /trips/{id}."""
    owner, headers = _create_user(db_session, "r01_api@example.com", "R01 Owner")
    start_d = _future_weekday(4)
    end_d = start_d + timedelta(days=2)

    # Case A: Reproduces the exact reviewer scenario on POST /api/v1/trips:
    # 6 guests, 2 nights, 500k/room, NO room_count, NO room_capacity -> MUST NOT default to 1 room / 1M!
    resp_missing = client.post(
        "/api/v1/trips",
        headers=headers,
        json={
            "title": "R01 Missing Room Count",
            "destination": "Đà Lạt",
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "budget": 10000000,
            "num_people": 6,
            "accommodations": [
                {
                    "accommodation_id": "acc-miss",
                    "name": "Homestay Không Rõ Phòng",
                    "guest_count": 6,
                    "nights": 2,
                    "price_per_room_per_night": 500000,
                }
            ],
        },
    )
    assert resp_missing.status_code == 201, resp_missing.text
    body = resp_missing.json()
    trip_id = body["trip_id"]
    stay = body["logistics"]["accommodations"][0]
    assert stay["room_count"] is None
    assert stay["room_count_source"] == "UNKNOWN"
    assert stay["total_cost"] is None
    assert stay["cost_status"] == "INSUFFICIENT_DATA"
    assert len(stay["cost_warnings"]) >= 1
    assert body["budget_summary"]["known_accommodation_total"] == 0.0
    assert body["budget_summary"]["has_unknown_costs"] is True
    assert body["budget_summary"]["within_budget_certain"] is None

    # Case B: Update logistics via PUT with room_capacity=2 (still no room_count) -> derives 3 rooms = 3,000,000!
    upd1 = client.put(
        f"/api/v1/trips/{trip_id}/logistics",
        headers=headers,
        json={
            "expected_revision": body["revision"],
            "accommodations": [
                {
                    "accommodation_id": "acc-cap",
                    "name": "Homestay Có Sức Chứa",
                    "guest_count": 6,
                    "room_capacity": 2,
                    "nights": 2,
                    "price_per_room_per_night": 500000,
                }
            ],
        },
    )
    assert upd1.status_code == 200, upd1.text
    stay1 = upd1.json()["logistics"]["accommodations"][0]
    assert stay1["room_count"] == 3
    assert stay1["room_count_source"] == "DERIVED_FROM_CAPACITY"
    assert stay1["total_cost"] == 3000000.0
    assert upd1.json()["budget_summary"]["known_accommodation_total"] == 3000000.0

    # Case C: Update logistics via PUT with whole-unit range 700k-1.6M x 1 unit x 2 nights -> 1.4M-3.2M!
    upd2 = client.put(
        f"/api/v1/trips/{trip_id}/logistics",
        headers=headers,
        json={
            "expected_revision": upd1.json()["revision"],
            "accommodations": [
                {
                    "accommodation_id": "acc-villa",
                    "name": "Villa Nguyên Căn",
                    "pricing_mode": "PER_WHOLE_UNIT_PER_NIGHT",
                    "guest_count": 6,
                    "unit_count": 1,
                    "nights": 2,
                    "price_min_per_night": 700000,
                    "price_max_per_night": 1600000,
                }
            ],
        },
    )
    assert upd2.status_code == 200, upd2.text
    detail = client.get(f"/api/v1/trips/{trip_id}", headers=headers).json()
    stay2 = detail["logistics"]["accommodations"][0]
    assert stay2["total_cost"] is None
    assert stay2["total_cost_min"] == 1400000.0
    assert stay2["total_cost_max"] == 3200000.0
    assert detail["budget_summary"]["estimated_min_total"] == 1400000.0
    assert detail["budget_summary"]["estimated_max_total"] == 3200000.0
    assert detail["budget_summary"]["unknown_cost_items_count"] == 0


# ==============================================================================
# R02 — PRICE UNIT CLASSIFICATION (UNIT + FULL 266-PLACE REAL CATALOG)
# ==============================================================================

def test_r02_price_unit_classification_and_real_catalog_audit():
    mapped = _load_real_mapped_catalog()
    by_id = {m["id"]: m for m in mapped}

    # 1. Real bar_dl_001 ("120.000 - 250.000 VNĐ / ly") with 6 guests must NOT become 720k-1.5M ticket!
    bar1 = estimate_place_cost(by_id["bar_dl_001"], party_size=6)
    assert bar1.pricing_model == "per_glass"
    assert bar1.unit == "per_glass"
    assert bar1.known_exact is None
    assert bar1.min_total is None
    assert bar1.max_total is None
    assert bar1.unit_price_min == Decimal("120000.00")
    assert bar1.unit_price_max == Decimal("250000.00")
    assert bar1.is_unknown is True
    assert bar1.insufficient_data_reason == "missing_quantity"
    assert "vé" not in bar1.summary_vi.lower()

    # With explicit quantity=4 glasses -> computes 480k-1.0M
    bar1_qty = estimate_place_cost(by_id["bar_dl_001"], party_size=6, quantity=4)
    assert bar1_qty.is_unknown is False
    assert bar1_qty.min_total == Decimal("480000.00")
    assert bar1_qty.max_total == Decimal("1000000.00")

    # 2. Per-item (bar_dl_004 "65.000 - 160.000 VNĐ / món") NOT auto-multiplied by party_size
    bar4 = estimate_place_cost(by_id["bar_dl_004"], party_size=6)
    assert bar4.pricing_model == "per_item"
    assert bar4.unit == "per_item"
    assert bar4.min_total is None
    assert bar4.max_total is None
    assert bar4.unit_price_min == Decimal("65000.00")
    assert bar4.unit_price_max == Decimal("160000.00")
    bar4_qty = estimate_place_cost(by_id["bar_dl_004"], party_size=6, quantity=3)
    assert bar4_qty.min_total == Decimal("195000.00")
    assert bar4_qty.max_total == Decimal("480000.00")

    # 3. Ticket per person STILL multiplies accurately
    ticket_est = estimate_place_cost(
        {"ticket_price": 100000, "price_metadata": {"price_min": 100000, "price_max": 100000, "unit": "ticket", "price_type": "ticket", "operator": "="}},
        party_size=6,
    )
    assert ticket_est.pricing_model == "ticket"
    assert ticket_est.known_exact == Decimal("600000.00")

    # 4. Whole unit (homestay_dalat_006) does NOT multiply by party_size
    whole_est = estimate_place_cost(by_id["homestay_dalat_006"], party_size=6, nights=2, unit_count=1)
    assert whole_est.pricing_model == "per_whole_unit_per_night"
    assert whole_est.min_total == Decimal("1400000.00")
    assert whole_est.max_total == Decimal("3200000.00")

    # 5. Unknown unit keeps reference price without fabricating group total
    unk_unit_est = estimate_place_cost(
        {
            "ticket_price": None,
            "price_metadata": {
                "price_min": 200000,
                "price_max": 300000,
                "unit": "unknown",
                "price_type": "unknown",
                "operator": "range",
                "raw_text": "200.000 - 300.000 VND",
            },
        },
        party_size=6,
    )
    assert unk_unit_est.pricing_model == "unknown_unit"
    assert unk_unit_est.unit == "unknown"
    assert unk_unit_est.min_total is None
    assert unk_unit_est.max_total is None
    assert unk_unit_est.unit_price_min == Decimal("200000.00")
    assert unk_unit_est.unit_price_max == Decimal("300000.00")
    assert unk_unit_est.is_unknown is True
    assert "vé" not in unk_unit_est.summary_vi.lower()

    # 6. Free stays 0; Unknown stays None (never free)
    free_est = estimate_place_cost({"ticket_price": 0, "price_metadata": {"price_min": 0, "price_max": 0, "unit": "ticket", "price_type": "ticket", "operator": "="}}, party_size=6)
    assert free_est.pricing_model == "free" and free_est.known_exact == Decimal("0.00") and free_est.is_unknown is False

    none_est = estimate_place_cost({"ticket_price": None, "price_metadata": {"price_min": None, "price_max": None, "unit": "unknown", "price_type": "unknown", "operator": None}}, party_size=6)
    assert none_est.pricing_model == "unknown" and none_est.known_exact is None and none_est.is_free is False and none_est.is_unknown is True

    # 7. Legacy ticket_price without price_metadata still works
    legacy_est = estimate_place_cost({"ticket_price": 50000, "price_metadata": None}, party_size=6)
    assert legacy_est.pricing_model == "ticket"
    assert legacy_est.known_exact == Decimal("300000.00")

    # 8. Full real catalog sweep (all 266 places): ZERO places with structured unit='unknown' may be misclassified as 'ticket'
    for m in mapped:
        pm = m.get("price_metadata") or {}
        est = estimate_place_cost(m, party_size=6)
        if pm.get("unit") == "unknown" and pm.get("price_type") == "unknown":
            assert est.pricing_model != "ticket", f"{m['id']} misclassified as ticket: {pm}"


# ==============================================================================
# R03 — BUDGET RANGE AGGREGATION & STATUS MESSAGE (CASES A–I)
# ==============================================================================

def _range_place(pid: str, pmin: int, pmax: int, *, unit: str = "per_person", ptype: str = "estimated_per_person"):
    return SimpleNamespace(
        id=pid,
        name=f"Place {pid}",
        category="Food",
        ticket_price=None,
        price_metadata={"price_min": pmin, "price_max": pmax, "unit": unit, "price_type": ptype, "operator": "range"},
    )


def _exact_place(pid: str, price: int):
    return SimpleNamespace(
        id=pid,
        name=f"Place {pid}",
        category="Culture",
        ticket_price=float(price),
        price_metadata={"price_min": price, "price_max": price, "unit": "ticket", "price_type": "ticket", "operator": "="},
    )


def _lower_place(pid: str, pmin: int, op: str = ">"):
    return SimpleNamespace(
        id=pid,
        name=f"Place {pid}",
        category="Culture",
        ticket_price=None,
        price_metadata={"price_min": pmin, "price_max": None, "unit": "unknown", "price_type": "lower_bound", "operator": op},
    )


def _unknown_place(pid: str):
    return SimpleNamespace(
        id=pid,
        name=f"Place {pid}",
        category="Culture",
        ticket_price=None,
        price_metadata={"price_min": None, "price_max": None, "unit": "unknown", "price_type": "unknown", "operator": None},
    )


def test_r03_cases_a_through_i_budget_range_and_messages():
    # A. 4 x 100k-150k, budget 300k -> min 400k, max 600k, over by at least 100k, NEVER "0đ"!
    p_a = _range_place("ra", 100000, 150000)
    res_a = compute_trip_budget_summary(
        total_budget=300000,
        party_size=4,
        itinerary_rows=[SimpleNamespace(place_id="ra", estimated_cost=None)],
        places_by_id={"ra": p_a},
        logistics={"transportation": [], "accommodations": []},
    )
    assert res_a["estimated_min_total"] == 400000.0
    assert res_a["estimated_max_total"] == 600000.0
    assert res_a["unknown_cost_items_count"] == 0
    assert res_a["range_cost_items_count"] == 1
    assert res_a["within_budget_certain"] is False
    assert "400.000đ" in res_a["budget_status_message"]
    assert "600.000đ" in res_a["budget_status_message"]
    assert "100.000đ" in res_a["budget_status_message"]
    # Case I: NEVER outputs "0đ" over budget
    assert " 0đ" not in res_a["budget_status_message"]

    # B. Same cost (400k-600k), budget 500k -> possibly over budget
    res_b = compute_trip_budget_summary(
        total_budget=500000,
        party_size=4,
        itinerary_rows=[SimpleNamespace(place_id="ra", estimated_cost=None)],
        places_by_id={"ra": p_a},
        logistics={"transportation": [], "accommodations": []},
    )
    assert res_b["estimated_min_total"] == 400000.0
    assert res_b["estimated_max_total"] == 600000.0
    assert res_b["within_budget_certain"] is None
    assert "có khả năng vượt ngân sách" in res_b["budget_status_message"]

    # C. Same cost (400k-600k), budget 700k -> within budget for calculated items
    res_c = compute_trip_budget_summary(
        total_budget=700000,
        party_size=4,
        itinerary_rows=[SimpleNamespace(place_id="ra", estimated_cost=None)],
        places_by_id={"ra": p_a},
        logistics={"transportation": [], "accommodations": []},
    )
    assert res_c["estimated_min_total"] == 400000.0
    assert res_c["estimated_max_total"] == 600000.0
    assert res_c["within_budget_certain"] is True
    assert "nằm trong ngân sách" in res_c["budget_status_message"]

    # D. Exact 200k + range 100k-300k (party=1) -> min 300k, max 500k
    p_ex = _exact_place("ex", 200000)
    p_rg = _range_place("rg", 100000, 300000)
    res_d = compute_trip_budget_summary(
        total_budget=600000,
        party_size=1,
        itinerary_rows=[SimpleNamespace(place_id="ex", estimated_cost=200000.0), SimpleNamespace(place_id="rg", estimated_cost=None)],
        places_by_id={"ex": p_ex, "rg": p_rg},
        logistics={"transportation": [], "accommodations": []},
    )
    assert res_d["known_estimated_total"] == 200000.0
    assert res_d["estimated_min_total"] == 300000.0
    assert res_d["estimated_max_total"] == 500000.0
    assert res_d["unknown_cost_items_count"] == 0
    assert res_d["within_budget_certain"] is True

    # E. Range + unknown -> keep minimum, max=None, warn unknown
    p_u = _unknown_place("unk")
    res_e = compute_trip_budget_summary(
        total_budget=600000,
        party_size=1,
        itinerary_rows=[SimpleNamespace(place_id="rg", estimated_cost=None), SimpleNamespace(place_id="unk", estimated_cost=None)],
        places_by_id={"rg": p_rg, "unk": p_u},
        logistics={"transportation": [], "accommodations": []},
    )
    assert res_e["estimated_min_total"] == 100000.0
    assert res_e["estimated_max_total"] is None
    assert res_e["unknown_cost_items_count"] == 1
    assert res_e["within_budget_certain"] is None
    assert "1 khoản chưa có thông tin giá" in res_e["budget_status_message"]

    # F. Lower-bound + exact -> min correct, max=None
    p_lb = _lower_place("lb", 150000, ">")
    res_f = compute_trip_budget_summary(
        total_budget=1000000,
        party_size=1,
        itinerary_rows=[SimpleNamespace(place_id="ex", estimated_cost=200000.0), SimpleNamespace(place_id="lb", estimated_cost=None)],
        places_by_id={"ex": p_ex, "lb": p_lb},
        logistics={"transportation": [], "accommodations": []},
    )
    assert res_f["estimated_min_total"] == 350000.0
    assert res_f["estimated_max_total"] is None
    assert res_f["has_lower_bound_costs"] is True
    assert res_f["unknown_cost_items_count"] == 0
    assert res_f["within_budget_certain"] is None

    # G. Strict '>' 300k with budget 300k -> definitely over budget!
    p_gt = _lower_place("gt", 300000, ">")
    res_g = compute_trip_budget_summary(
        total_budget=300000,
        party_size=1,
        itinerary_rows=[SimpleNamespace(place_id="gt", estimated_cost=None)],
        places_by_id={"gt": p_gt},
        logistics={"transportation": [], "accommodations": []},
    )
    assert res_g["estimated_min_total"] == 300000.0
    assert res_g["estimated_max_total"] is None
    assert res_g["within_budget_certain"] is False
    assert "vượt" in res_g["budget_status_message"]

    # H. Non-strict '>=' 300k with budget 300k -> equal boundary, NOT strictly over!
    p_ge = _lower_place("ge", 300000, ">=")
    res_h = compute_trip_budget_summary(
        total_budget=300000,
        party_size=1,
        itinerary_rows=[SimpleNamespace(place_id="ge", estimated_cost=None)],
        places_by_id={"ge": p_ge},
        logistics={"transportation": [], "accommodations": []},
    )
    assert res_h["estimated_min_total"] == 300000.0
    assert res_h["estimated_max_total"] is None
    assert res_h["within_budget_certain"] is None
    assert "đúng bằng ngân sách" in res_h["budget_status_message"]

    # Feasibility check matches G vs H boundary as well
    async def ok_route(a, b, mode="driving"):
        return {"distance_km": 1.0, "duration_mins": 5, "source": "tomtom_routes", "verified": True, "traffic_status": "NORMAL"}

    p_gt_f = {"id": "gt", "name": "GT", "latitude": 11.94, "longitude": 108.44, "open_time": "08:00", "close_time": "18:00", "is_indoor": True, "verification_status": "verified", "price_metadata": {"price_min": 300000, "price_max": None, "unit": "unknown", "price_type": "lower_bound", "operator": ">"}}
    p_ge_f = {**p_gt_f, "id": "ge", "name": "GE", "price_metadata": {"price_min": 300000, "price_max": None, "unit": "unknown", "price_type": "lower_bound", "operator": ">="}}
    rep_gt = asyncio.run(check_plan_feasibility([[{"place_id": "gt", "start_time": "09:00", "end_time": "10:00"}]], {"gt": p_gt_f}, start_date=date(2026, 6, 1), total_budget=300000, party_size=1, route_provider=ok_route))
    rep_ge = asyncio.run(check_plan_feasibility([[{"place_id": "ge", "start_time": "09:00", "end_time": "10:00"}]], {"ge": p_ge_f}, start_date=date(2026, 6, 1), total_budget=300000, party_size=1, route_provider=ok_route))
    assert rep_gt.feasible is False
    assert rep_ge.feasible is True

    # I. Direct check on build_budget_status_message for range + unknown exceeding budget
    msg_i, cert_i = build_budget_status_message(
        total_budget=Decimal("300000"),
        known_total=Decimal("0"),
        unknown_count=1,
        uncertain_min_extra=Decimal("400000"),
        uncertain_max_extra=None,
    )
    assert cert_i is False
    assert "400.000đ" in msg_i
    assert "100.000đ" in msg_i
    assert " 0đ" not in msg_i


# ==============================================================================
# R04 — HARDENED SMART NOTICE + FULL FINANCIAL/LOGISTICS/CHECKLIST PRESERVATION
# ==============================================================================

def _mock_rain_and_route(monkeypatch, visit_day: date, rain_prob: float = 85.0):
    async def fake_route(origin, dest, mode="driving"):
        return {
            "distance_km": 1.2,
            "duration_mins": 6,
            "source": "tomtom_routes",
            "verified": True,
            "traffic_status": "NORMAL",
            "traffic_delay_mins": 0,
        }

    async def fake_weather(lat, lng, start_d, end_d):
        return [{
            "date": visit_day.isoformat(),
            "available": True,
            "rain_probability_percent": rain_prob,
            "min_temperature_c": 16.0,
            "max_temperature_c": 22.0,
            "summary": "mưa lớn",
        }]

    monkeypatch.setattr(trip_routes, "get_route", fake_route)
    monkeypatch.setattr(trip_routes, "get_daily_forecast", fake_weather)


def test_r04_smart_notice_replacement_preserves_expenses_settlements_bookings_and_checklist(client, db_session, monkeypatch):
    """Unconditional assertion of Smart Notice rain replacement with full financial & checklist invariance."""
    wednesday = _future_weekday(2)
    _mock_rain_and_route(monkeypatch, wednesday, rain_prob=85.0)

    # 1. Create 4 members + ACTIVE trip with CONFIRMED bookings & checked custom checklist
    u1, h1 = _create_user(db_session, "r04_1@example.com", "Owner 1")
    u2, h2 = _create_user(db_session, "r04_2@example.com", "Member 2")
    u3, h3 = _create_user(db_session, "r04_3@example.com", "Member 3")
    u4, h4 = _create_user(db_session, "r04_4@example.com", "Member 4")

    outdoor = Place(
        id="r04_out", name="Đồi Hoa Ngoại Ô", city="Đà Lạt", category="Nature",
        latitude=11.9400, longitude=108.4400, open_time="07:00", close_time="18:00",
        ticket_price=50000.0, is_indoor=False, weather_suitability="Ngoài trời", verification_status="verified",
    )
    indoor_alt = Place(
        id="r04_in", name="Bảo Tàng Trong Nhà", city="Đà Lạt", category="Culture",
        latitude=11.9410, longitude=108.4410, open_time="08:00", close_time="17:00",
        ticket_price=40000.0, is_indoor=True, weather_suitability="Trong nhà", verification_status="verified",
    )
    db_session.add_all([outdoor, indoor_alt])

    trip = Trip(
        owner_id=u1.id,
        title="R04 Full Preservation Trip",
        destination_city="Đà Lạt",
        start_date=datetime.combine(wednesday, datetime.min.time()),
        end_date=datetime.combine(wednesday, datetime.min.time()),
        total_budget=8000000.0,
        status="ACTIVE",
        invite_code="R04SN001",
        budget_breakdown={
            "_party_size": 4,
            "_revision": 1,
            LOGISTICS_META_KEY: {
                "version": 1,
                "transportation": [{
                    "transport_id": "t-out",
                    "direction": "OUTBOUND",
                    "transport_mode": "BUS",
                    "booking_status": "CONFIRMED",
                    "total_cost": "1200000.00",
                }],
                "accommodations": [{
                    "accommodation_id": "a-stay",
                    "name": "Homestay R04",
                    "room_count": 2,
                    "nights": 2,
                    "total_cost": "2000000.00",
                    "booking_status": "CONFIRMED",
                }],
                "accommodation_required": True,
            },
        },
        checklist_items=[
            {"checklist_id": "chk_1", "label": "Giấy tờ tùy thân", "category": "Chuẩn bị", "checked": True, "source": "SYSTEM"},
            {"checklist_id": "chk_custom_r04", "label": "Mang máy ảnh", "category": "Tự thêm", "checked": True, "source": "USER", "is_custom": True},
        ],
    )
    db_session.add(trip)
    db_session.flush()
    for uid, role in ((u1.id, "OWNER"), (u2.id, "MEMBER"), (u3.id, "MEMBER"), (u4.id, "MEMBER")):
        db_session.add(TripMember(trip_id=trip.id, user_id=uid, role=role))
    item = Itinerary(
        trip_id=trip.id,
        place_id="r04_out",
        day_number=1,
        order_index=0,
        start_time="09:00",
        end_time="11:00",
        status="PENDING",
        estimated_cost=200000.0,
    )
    db_session.add(item)
    db_session.commit()

    # 3. Create expense 1,200,000 split equally across 4 members
    exp_resp = client.post(
        f"/api/v1/trips/{trip.id}/expenses",
        headers=h1,
        json={
            "title": "Ăn tối nhóm 4 người",
            "amount": 1200000,
            "category": "food",
            "split_type": "EQUAL",
            "participant_ids": [u1.id, u2.id, u3.id, u4.id],
        },
    )
    assert exp_resp.status_code == 201, exp_resp.text

    # 4. Confirm 300,000 settlement of Member 2
    before_settle = client.get(f"/api/v1/trips/{trip.id}/expenses", headers=h1).json()
    m2_transfer = next(t for t in before_settle["transfers"] if t["from_user_id"] == u2.id and t["to_user_id"] == u1.id)
    assert m2_transfer["amount"] == 300000.0
    settle_resp = client.patch(
        f"/api/v1/trips/{trip.id}/settlements/{m2_transfer['settlement_id']}",
        headers=h1,
        json={
            "is_settled": True,
            "amount": 300000,
            "from_user_id": u2.id,
            "to_user_id": u1.id,
            "expected_ledger_version": before_settle["ledger_version"],
        },
    )
    assert settle_resp.status_code == 200, settle_resp.text

    # 5. Save full GET /expenses snapshot BEFORE Smart Notice replacement
    expenses_snapshot_before = client.get(f"/api/v1/trips/{trip.id}/expenses", headers=h1).json()
    assert expenses_snapshot_before["total_expenses"] == 1200000.0
    assert len(expenses_snapshot_before["settlements"]) == 1

    # 6 & 7. Refresh Smart Notice under mocked 85% rain
    ref_resp = client.post(f"/api/v1/trips/{trip.id}/notices/refresh", headers=h1)
    assert ref_resp.status_code == 200, ref_resp.text
    assert ref_resp.json()["created"] >= 1

    # 8. UNCONDITIONAL assertion: action_required MUST be True (no `if` guard!)
    notifs = client.get(f"/api/v1/notifications?trip_id={trip.id}", headers=h1).json()["notifications"]
    rain_notice = next(n for n in notifs if n["type"] == "WEATHER_ALERT")
    assert rain_notice["action_required"] is True
    assert rain_notice["conflict_payload"]["verified"] is True
    assert rain_notice["conflict_payload"]["suggested_place"]["place_id"] == "r04_in"

    # 9. Owner accepts replacement
    res_resp = client.post(
        f"/api/v1/trips/{trip.id}/resolve-conflict",
        headers=h1,
        json={
            "notification_id": int(rain_notice["notification_id"]),
            "item_id": item.id,
            "accept_alternative": True,
        },
    )
    assert res_resp.status_code == 200, res_resp.text
    assert res_resp.json()["resolved"] is True

    # 10. Verify itinerary place actually changed in DB
    db_session.expire_all()
    assert db_session.get(Itinerary, item.id).place_id == "r04_in"

    # 11. Verify ALL financial, booking, and checklist data preserved identically
    expenses_snapshot_after = client.get(f"/api/v1/trips/{trip.id}/expenses", headers=h1).json()
    assert expenses_snapshot_after["expenses"] == expenses_snapshot_before["expenses"]
    assert expenses_snapshot_after["settlements"] == expenses_snapshot_before["settlements"]
    assert expenses_snapshot_after["balances"] == expenses_snapshot_before["balances"]
    assert expenses_snapshot_after["transfers"] == expenses_snapshot_before["transfers"]
    assert expenses_snapshot_after["ledger_version"] == expenses_snapshot_before["ledger_version"]
    assert expenses_snapshot_after["total_expenses"] == expenses_snapshot_before["total_expenses"]

    trip_after = client.get(f"/api/v1/trips/{trip.id}", headers=h1).json()
    assert trip_after["total_budget"] == 8000000.0
    assert trip_after["logistics"]["transportation"][0]["booking_status"] == "CONFIRMED"
    assert trip_after["logistics"]["accommodations"][0]["booking_status"] == "CONFIRMED"
    chk_by_id = {c["checklist_id"]: c for c in trip_after["checklist"]}
    assert chk_by_id["chk_1"]["checked"] is True
    assert chk_by_id["chk_custom_r04"]["checked"] is True
    assert chk_by_id["chk_custom_r04"]["label"] == "Mang máy ảnh"


def test_r04_replacement_closes_after_proposal_before_confirm_returns_409(client, db_session, monkeypatch):
    """If the suggested replacement place becomes CLOSED on the visit day before confirmation,
    POST /resolve-conflict MUST return HTTP 409 and leave itinerary unchanged."""
    wednesday = _future_weekday(2)
    _mock_rain_and_route(monkeypatch, wednesday, rain_prob=85.0)
    owner, headers = _create_user(db_session, "r04_close@example.com", "Owner Close")

    outdoor = Place(
        id="r04c_out", name="Công Viên", city="Đà Lạt", category="Nature",
        latitude=11.9400, longitude=108.4400, open_time="07:00", close_time="18:00",
        ticket_price=50000.0, is_indoor=False, weather_suitability="Ngoài trời", verification_status="verified",
    )
    indoor_alt = Place(
        id="r04c_in", name="Nhà Trưng Bày", city="Đà Lạt", category="Culture",
        latitude=11.9405, longitude=108.4405, open_time="08:00", close_time="17:00",
        ticket_price=40000.0, is_indoor=True, weather_suitability="Trong nhà", verification_status="verified",
    )
    db_session.add_all([outdoor, indoor_alt])
    trip = Trip(
        owner_id=owner.id,
        title="R04 Post-Proposal Closure",
        destination_city="Đà Lạt",
        start_date=datetime.combine(wednesday, datetime.min.time()),
        end_date=datetime.combine(wednesday, datetime.min.time()),
        total_budget=3000000.0,
        status="ACTIVE",
        invite_code="R04CL001",
        budget_breakdown={"_party_size": 2, "_revision": 1},
    )
    db_session.add(trip)
    db_session.flush()
    db_session.add(TripMember(trip_id=trip.id, user_id=owner.id, role="OWNER"))
    item = Itinerary(
        trip_id=trip.id, place_id="r04c_out", day_number=1, order_index=0,
        start_time="09:00", end_time="11:00", status="PENDING", estimated_cost=100000.0,
    )
    db_session.add(item)
    db_session.commit()

    # Step 1: Refresh Smart Notice while indoor_alt is OPEN on Wednesday
    assert client.post(f"/api/v1/trips/{trip.id}/notices/refresh", headers=headers).status_code == 200
    notifs = client.get(f"/api/v1/notifications?trip_id={trip.id}", headers=headers).json()["notifications"]
    rain_notice = next(n for n in notifs if n["type"] == "WEATHER_ALERT")
    assert rain_notice["action_required"] is True
    assert rain_notice["conflict_payload"]["suggested_place"]["place_id"] == "r04c_in"

    # Step 2: Replacement place updates its schedule to CLOSED on Wednesday BEFORE owner confirms!
    live_alt = db_session.get(Place, "r04c_in")
    live_alt.opening_schedule = {
        "status": "weekly_variable",
        "days": {"wed": {"state": "CLOSED", "closed": True, "shifts": []}},
    }
    db_session.commit()

    # Step 3: Owner tries to confirm -> MUST return HTTP 409 and leave itinerary unchanged!
    resp = client.post(
        f"/api/v1/trips/{trip.id}/resolve-conflict",
        headers=headers,
        json={
            "notification_id": int(rain_notice["notification_id"]),
            "item_id": item.id,
            "accept_alternative": True,
        },
    )
    assert resp.status_code == 409
    db_session.expire_all()
    assert db_session.get(Itinerary, item.id).place_id == "r04c_out"
