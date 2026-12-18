"""BE05.2-R2 Regression Tests — Catalog Room Price Fallback (R05: T01–T10)."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from app.core.security import create_access_token, get_password_hash
from app.database.models import Itinerary, Place, Trip, User
from app.database.seed import map_place_record

RAW_CATALOG_PATH = Path(__file__).resolve().parents[1] / "app" / "database" / "raw_data" / "dalat_places_cleaned.json"
CENT = Decimal("0.01")


def _future_dates(nights: int = 2) -> tuple[date, date]:
    start_d = date.today() + timedelta(days=10)
    return start_d, start_d + timedelta(days=nights)


def _create_user(db_session, email: str, name: str = "R05 Tester") -> tuple[User, dict[str, str]]:
    user = User(email=email, full_name=name, hashed_password=get_password_hash("PassR05!123"))
    db_session.add(user)
    db_session.commit()
    return user, {"Authorization": f"Bearer {create_access_token({'sub': user.id})}"}


def _seed_real_dalat_catalog(db_session) -> dict[str, Place]:
    raw = json.loads(RAW_CATALOG_PATH.read_text(encoding="utf-8"))
    now = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
    places: dict[str, Place] = {}
    for rec in raw:
        mapped = map_place_record(rec, now)
        row = Place(**{k: v for k, v in mapped.items() if hasattr(Place, k)})
        db_session.add(row)
        places[row.id] = row
    db_session.commit()
    return places


def _seed_single_real_place(db_session, place_id: str) -> Place:
    raw = json.loads(RAW_CATALOG_PATH.read_text(encoding="utf-8"))
    now = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
    mapped = next(m for r in raw if (m := map_place_record(r, now))["id"] == place_id)
    row = Place(**{k: v for k, v in mapped.items() if hasattr(Place, k)})
    db_session.add(row)
    db_session.commit()
    return row


# T01 & T02: Catalog room pricing (homestay_dalat_001) + budget integration (budget=2,500,000)
def test_t01_t02_catalog_room_pricing_and_budget_integration(client, db_session):
    _seed_single_real_place(db_session, "homestay_dalat_001")
    _, headers = _create_user(db_session, "t01_r05@example.com")
    start_d, end_d = _future_dates(nights=2)

    resp = client.post(
        "/api/v1/trips",
        headers=headers,
        json={
            "title": "R05 Catalog Room Pricing",
            "destination": "Đà Lạt",
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "budget": 2500000,
            "num_people": 6,
            "accommodations": [
                {
                    "accommodation_id": "acc-01",
                    "place_id": "homestay_dalat_001",
                    "name": "Nhà Gió Homestay",
                    "guest_count": 6,
                    "room_capacity": 2,
                    "booking_status": "NOT_BOOKED",
                }
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()

    # T01 assertions
    stay = body["logistics"]["accommodations"][0]
    assert stay["room_count"] == 3
    assert stay["room_count_source"] == "DERIVED_FROM_CAPACITY"
    assert stay["nights"] == 2
    assert stay["total_cost"] is None
    assert stay["total_cost_min"] == 2700000.0
    assert stay["total_cost_max"] == 5100000.0
    assert stay["cost_status"] == "RANGE"
    assert stay["booking_status"] == "NOT_BOOKED"
    assert stay["price_verified"] is False
    assert stay["availability_verified"] is False

    # T02 assertions (budget = 2,500,000)
    bs = body["budget_summary"]
    assert bs["estimated_min_total"] == 2700000.0
    assert bs["estimated_max_total"] == 5100000.0
    assert bs["within_budget_certain"] is False
    assert bs["unknown_cost_items_count"] == 0
    assert bs["has_unknown_costs"] is False
    assert bs["range_cost_items_count"] == 1
    assert "200.000đ" in bs["budget_status_message"]
    assert "vượt ngân sách" in bs["budget_status_message"]
    assert "chưa có thông tin giá" not in bs["budget_status_message"]
    assert "chưa biết giá" not in bs["budget_status_message"]


# T03: Missing room_count and room_capacity even when catalog has room price
def test_t03_catalog_room_price_missing_capacity_returns_insufficient_data(client, db_session):
    _seed_single_real_place(db_session, "homestay_dalat_001")
    _, headers = _create_user(db_session, "t03_r05@example.com")
    start_d, end_d = _future_dates(nights=2)

    resp = client.post(
        "/api/v1/trips",
        headers=headers,
        json={
            "title": "R05 Missing Capacity",
            "destination": "Đà Lạt",
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "budget": 5000000,
            "num_people": 6,
            "accommodations": [
                {
                    "accommodation_id": "acc-nocap",
                    "place_id": "homestay_dalat_001",
                    "name": "Nhà Gió Homestay",
                    "guest_count": 6,
                    "booking_status": "NOT_BOOKED",
                }
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    stay = resp.json()["logistics"]["accommodations"][0]
    assert stay["room_count"] is None
    assert stay["room_count_source"] == "UNKNOWN"
    assert stay["total_cost"] is None
    assert stay["total_cost_min"] is None
    assert stay["total_cost_max"] is None
    assert stay["cost_status"] == "INSUFFICIENT_DATA"
    assert any("số phòng" in w.lower() or "sức chứa" in w.lower() for w in stay["cost_warnings"])


# T04: Manual unit price priority over catalog range
def test_t04_manual_room_rate_overrides_catalog_range(client, db_session):
    _seed_single_real_place(db_session, "homestay_dalat_001")
    _, headers = _create_user(db_session, "t04_r05@example.com")
    start_d, end_d = _future_dates(nights=2)

    resp = client.post(
        "/api/v1/trips",
        headers=headers,
        json={
            "title": "R05 Manual Rate",
            "destination": "Đà Lạt",
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "budget": 5000000,
            "num_people": 6,
            "accommodations": [
                {
                    "accommodation_id": "acc-man-rate",
                    "place_id": "homestay_dalat_001",
                    "name": "Nhà Gió Homestay",
                    "guest_count": 6,
                    "room_count": 3,
                    "nights": 2,
                    "price_per_room_per_night": 500000,
                    "booking_status": "NOT_BOOKED",
                }
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    stay = resp.json()["logistics"]["accommodations"][0]
    assert stay["room_count"] == 3
    assert stay["total_cost"] == 3000000.0
    assert stay["cost_status"] == "EXACT"
    assert resp.json()["budget_summary"]["known_accommodation_total"] == 3000000.0


# T05: Manual confirmed total priority over catalog & preserves booking_status
def test_t05_manual_confirmed_total_preserved_over_catalog(client, db_session):
    _seed_single_real_place(db_session, "homestay_dalat_001")
    _, headers = _create_user(db_session, "t05_r05@example.com")
    start_d, end_d = _future_dates(nights=2)

    resp = client.post(
        "/api/v1/trips",
        headers=headers,
        json={
            "title": "R05 Confirmed Total",
            "destination": "Đà Lạt",
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "budget": 5000000,
            "num_people": 6,
            "accommodations": [
                {
                    "accommodation_id": "acc-conf",
                    "place_id": "homestay_dalat_001",
                    "name": "Nhà Gió Homestay",
                    "guest_count": 6,
                    "room_capacity": 2,
                    "total_cost": 2800000,
                    "booking_status": "CONFIRMED",
                }
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    stay = resp.json()["logistics"]["accommodations"][0]
    assert stay["total_cost"] == 2800000.0
    assert stay["total_cost_min"] == 2800000.0
    assert stay["total_cost_max"] == 2800000.0
    assert stay["cost_status"] == "CONFIRMED_MANUAL"
    assert stay["booking_status"] == "CONFIRMED"
    assert resp.json()["budget_summary"]["known_accommodation_total"] == 2800000.0


# T06: Whole-unit regression (homestay_dalat_006: 1 unit, 6 guests, 2 nights -> 1.4M-3.2M)
def test_t06_whole_unit_catalog_regression(client, db_session):
    whole_place = _seed_single_real_place(db_session, "homestay_dalat_006")
    _, headers = _create_user(db_session, "t06_r05@example.com")
    start_d, end_d = _future_dates(nights=2)

    resp = client.post(
        "/api/v1/trips",
        headers=headers,
        json={
            "title": "R05 Whole Unit",
            "destination": "Đà Lạt",
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "budget": 5000000,
            "num_people": 6,
            "accommodations": [
                {
                    "accommodation_id": "acc-whole",
                    "place_id": "homestay_dalat_006",
                    "name": whole_place.name,
                    "guest_count": 6,
                    "unit_count": 1,
                    "booking_status": "NOT_BOOKED",
                }
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    stay = resp.json()["logistics"]["accommodations"][0]
    assert stay["pricing_mode"] == "PER_WHOLE_UNIT_PER_NIGHT"
    assert stay["unit_count"] == 1
    assert stay["total_cost"] is None
    assert stay["total_cost_min"] == 1400000.0
    assert stay["total_cost_max"] == 3200000.0
    assert stay["cost_status"] == "RANGE"
    assert resp.json()["budget_summary"]["estimated_min_total"] == 1400000.0
    assert resp.json()["budget_summary"]["estimated_max_total"] == 3200000.0


# T07: Full real catalog regression across ALL 11 per_room_per_night places (no hardcoded prices!)
def test_t07_full_real_catalog_all_11_per_room_per_night_places(client, db_session):
    places = _seed_real_dalat_catalog(db_session)
    room_places = [
        p for p in places.values()
        if p.verification_status == "verified"
        and (p.price_metadata or {}).get("unit") == "per_room_per_night"
    ]
    assert len(room_places) == 11

    _, headers = _create_user(db_session, "t07_r05@example.com")
    start_d, end_d = _future_dates(nights=2)
    guest_count = 6
    room_capacity = 2
    expected_rooms = 3  # ceil(6 / 2)
    nights = 2
    factor = Decimal(expected_rooms * nights)

    checked = 0
    for idx, place in enumerate(sorted(room_places, key=lambda x: x.id), start=1):
        pm = place.price_metadata or {}
        p_min = Decimal(str(pm["price_min"])).quantize(CENT, rounding=ROUND_HALF_UP)
        p_max = Decimal(str(pm["price_max"])).quantize(CENT, rounding=ROUND_HALF_UP) if pm.get("price_max") is not None else p_min
        exp_min = float((p_min * factor).quantize(CENT, rounding=ROUND_HALF_UP))
        exp_max = float((p_max * factor).quantize(CENT, rounding=ROUND_HALF_UP))

        resp = client.post(
            "/api/v1/trips",
            headers=headers,
            json={
                "title": f"R05 Catalog Room #{idx}",
                "destination": "Đà Lạt",
                "start_date": start_d.isoformat(),
                "end_date": end_d.isoformat(),
                "budget": 50000000,
                "num_people": guest_count,
                "accommodations": [
                    {
                        "accommodation_id": f"acc-cat-{idx}",
                        "place_id": place.id,
                        "name": place.name,
                        "guest_count": guest_count,
                        "room_capacity": room_capacity,
                        "booking_status": "NOT_BOOKED",
                    }
                ],
            },
        )
        assert resp.status_code == 201, f"{place.id}: {resp.text}"
        body = resp.json()
        stay = body["logistics"]["accommodations"][0]
        bs = body["budget_summary"]

        assert stay["room_count"] == expected_rooms, f"{place.id}: wrong room_count"
        assert stay["room_count_source"] == "DERIVED_FROM_CAPACITY"
        assert stay["booking_status"] == "NOT_BOOKED"
        assert stay["price_verified"] is False
        assert stay["availability_verified"] is False

        if p_max > p_min:
            assert stay["cost_status"] == "RANGE", f"{place.id}: expected RANGE"
            assert stay["total_cost"] is None
            assert stay["total_cost_min"] == exp_min
            assert stay["total_cost_max"] == exp_max
            assert bs["estimated_min_total"] == exp_min
            assert bs["estimated_max_total"] == exp_max
            assert bs["unknown_cost_items_count"] == 0
        else:
            assert stay["cost_status"] == "EXACT", f"{place.id}: expected EXACT"
            assert stay["total_cost"] == exp_min
            assert stay["total_cost_min"] == exp_min
            assert stay["total_cost_max"] == exp_min
            assert bs["known_accommodation_total"] == exp_min
            assert bs["estimated_min_total"] == exp_min
            assert bs["estimated_max_total"] == exp_min
            assert bs["unknown_cost_items_count"] == 0
        checked += 1

    assert checked == 11


# T08: API lifecycle (POST /trips -> GET /trips/{id} -> PUT /logistics -> GET /trips/{id})
def test_t08_api_lifecycle_preserves_catalog_room_range(client, db_session):
    p1 = _seed_single_real_place(db_session, "homestay_dalat_001")
    p2 = _seed_single_real_place(db_session, "homestay_dalat_002")
    _, headers = _create_user(db_session, "t08_r05@example.com")
    start_d, end_d = _future_dates(nights=2)

    # 1. POST /api/v1/trips
    post_resp = client.post(
        "/api/v1/trips",
        headers=headers,
        json={
            "title": "R05 Lifecycle",
            "destination": "Đà Lạt",
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "budget": 6000000,
            "num_people": 6,
            "accommodations": [
                {
                    "accommodation_id": "acc-life",
                    "place_id": "homestay_dalat_001",
                    "name": p1.name,
                    "guest_count": 6,
                    "room_capacity": 2,
                    "booking_status": "NOT_BOOKED",
                }
            ],
        },
    )
    assert post_resp.status_code == 201, post_resp.text
    trip_id = post_resp.json()["trip_id"]
    rev1 = post_resp.json()["revision"]

    # 2. GET /api/v1/trips/{trip_id} reads persisted range
    get1 = client.get(f"/api/v1/trips/{trip_id}", headers=headers).json()
    assert get1["logistics"]["accommodations"][0]["total_cost_min"] == 2700000.0
    assert get1["logistics"]["accommodations"][0]["total_cost_max"] == 5100000.0
    assert get1["budget_summary"]["estimated_min_total"] == 2700000.0
    assert get1["budget_summary"]["estimated_max_total"] == 5100000.0

    # 3. PUT /api/v1/trips/{trip_id}/logistics switches to homestay_dalat_002 (550k-1.2M x 3 rooms x 2 nights = 3.3M-7.2M)
    put_resp = client.put(
        f"/api/v1/trips/{trip_id}/logistics",
        headers=headers,
        json={
            "expected_revision": rev1,
            "accommodations": [
                {
                    "accommodation_id": "acc-life",
                    "place_id": "homestay_dalat_002",
                    "name": p2.name,
                    "guest_count": 6,
                    "room_capacity": 2,
                    "booking_status": "NOT_BOOKED",
                }
            ],
        },
    )
    assert put_resp.status_code == 200, put_resp.text
    assert put_resp.json()["logistics"]["accommodations"][0]["total_cost_min"] == 3300000.0
    assert put_resp.json()["logistics"]["accommodations"][0]["total_cost_max"] == 7200000.0

    # 4. GET /api/v1/trips/{trip_id} again verifies persistence after PUT
    get2 = client.get(f"/api/v1/trips/{trip_id}", headers=headers).json()
    assert get2["logistics"]["accommodations"][0]["cost_status"] == "RANGE"
    assert get2["logistics"]["accommodations"][0]["total_cost_min"] == 3300000.0
    assert get2["logistics"]["accommodations"][0]["total_cost_max"] == 7200000.0
    assert get2["budget_summary"]["estimated_min_total"] == 3300000.0
    assert get2["budget_summary"]["estimated_max_total"] == 7200000.0


# T09: Homestay appearing in BOTH itinerary and accommodations is counted ONCE (no double counting)
def test_t09_no_double_counting_between_itinerary_and_accommodations(client, db_session):
    p1 = _seed_single_real_place(db_session, "homestay_dalat_001")
    _, headers = _create_user(db_session, "t09_r05@example.com")
    start_d, end_d = _future_dates(nights=2)

    resp = client.post(
        "/api/v1/trips",
        headers=headers,
        json={
            "title": "R05 No Double Count",
            "destination": "Đà Lạt",
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "budget": 6000000,
            "num_people": 6,
            "accommodations": [
                {
                    "accommodation_id": "acc-nodbl",
                    "place_id": "homestay_dalat_001",
                    "name": p1.name,
                    "guest_count": 6,
                    "room_capacity": 2,
                    "booking_status": "NOT_BOOKED",
                }
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    trip_id = resp.json()["trip_id"]

    # Insert repeated homestay_dalat_001 stops into Itinerary across Day 1 and Day 2
    db_session.add_all([
        Itinerary(trip_id=trip_id, place_id="homestay_dalat_001", day_number=1, order_index=0, start_time="14:00", end_time="15:00", status="PENDING"),
        Itinerary(trip_id=trip_id, place_id="homestay_dalat_001", day_number=2, order_index=0, start_time="08:00", end_time="09:00", status="PENDING"),
    ])
    db_session.commit()

    detail = client.get(f"/api/v1/trips/{trip_id}", headers=headers).json()
    bs = detail["budget_summary"]
    assert bs["estimated_min_total"] == 2700000.0
    assert bs["estimated_max_total"] == 5100000.0
    assert bs["unknown_cost_items_count"] == 0
    assert bs["range_cost_items_count"] == 1


# T10: Incomplete explicit price range (only price_min_per_night OR only price_max_per_night) returns 422
def test_t10_incomplete_explicit_price_range_returns_422(client, db_session):
    _seed_single_real_place(db_session, "homestay_dalat_001")
    _, headers = _create_user(db_session, "t10_r05@example.com")
    start_d, end_d = _future_dates(nights=2)

    # Only price_min_per_night on POST /trips -> 422 (NOT silently ignored!)
    resp_min_only = client.post(
        "/api/v1/trips",
        headers=headers,
        json={
            "title": "R05 Min Only",
            "destination": "Đà Lạt",
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "budget": 5000000,
            "num_people": 6,
            "accommodations": [
                {
                    "accommodation_id": "acc-min",
                    "name": "Homestay Thiếu Max",
                    "guest_count": 6,
                    "room_capacity": 2,
                    "price_min_per_night": 450000,
                }
            ],
        },
    )
    assert resp_min_only.status_code == 422
    assert "price_min_per_night" in resp_min_only.text

    # Only price_max_per_night on POST /trips -> 422 (NOT silently ignored!)
    resp_max_only = client.post(
        "/api/v1/trips",
        headers=headers,
        json={
            "title": "R05 Max Only",
            "destination": "Đà Lạt",
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "budget": 5000000,
            "num_people": 6,
            "accommodations": [
                {
                    "accommodation_id": "acc-max",
                    "name": "Homestay Thiếu Min",
                    "guest_count": 6,
                    "room_capacity": 2,
                    "price_max_per_night": 850000,
                }
            ],
        },
    )
    assert resp_max_only.status_code == 422
    assert "price_max_per_night" in resp_max_only.text


# T11: Accommodation LOWER_BOUND strict '>' vs non-strict '>=' boundary persisted & re-read
def test_t11_accommodation_lower_bound_operator_strict_vs_nonstrict_persisted(client, db_session):
    """Preserve lower_bound_operator ('>' vs '>=') in logistics metadata and distinguish budget boundary."""
    _, headers = _create_user(db_session, "t11_lb@example.com")
    start_d, end_d = _future_dates(nights=2)

    place_gt = Place(
        id="lb_room_gt",
        name="Homestay Cận Dưới Nghiêm Ngặt",
        city="Đà Lạt",
        category="Homestay",
        latitude=11.94,
        longitude=108.44,
        ticket_price=None,
        price_metadata={
            "currency": "VND",
            "price_min": 450000.0,
            "price_max": None,
            "unit": "per_room_per_night",
            "price_type": "room_rate",
            "operator": ">",
            "raw_text": "> 450.000 VNĐ/phòng/đêm",
        },
        verification_status="verified",
    )
    place_ge = Place(
        id="lb_room_ge",
        name="Homestay Cận Dưới Không Nghiêm Ngặt",
        city="Đà Lạt",
        category="Homestay",
        latitude=11.941,
        longitude=108.441,
        ticket_price=None,
        price_metadata={
            "currency": "VND",
            "price_min": 450000.0,
            "price_max": None,
            "unit": "per_room_per_night",
            "price_type": "room_rate",
            "operator": ">=",
            "raw_text": ">= 450.000 VNĐ/phòng/đêm",
        },
        verification_status="verified",
    )
    db_session.add_all([place_gt, place_ge])
    db_session.commit()

    # Case A: room price > 450,000 -> 3 rooms x 2 nights = > 2,700,000 vs budget 2,700,000 => definitely over budget!
    resp_a = client.post(
        "/api/v1/trips",
        headers=headers,
        json={
            "title": "R05 Lower Bound Strict >",
            "destination": "Đà Lạt",
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "budget": 2700000,
            "num_people": 6,
            "accommodations": [
                {
                    "accommodation_id": "acc-lb-gt",
                    "place_id": "lb_room_gt",
                    "name": place_gt.name,
                    "guest_count": 6,
                    "room_capacity": 2,
                    "booking_status": "NOT_BOOKED",
                }
            ],
        },
    )
    assert resp_a.status_code == 201, resp_a.text
    trip_a_id = resp_a.json()["trip_id"]
    detail_a = client.get(f"/api/v1/trips/{trip_a_id}", headers=headers).json()
    stay_a = detail_a["logistics"]["accommodations"][0]
    bs_a = detail_a["budget_summary"]

    assert stay_a["room_count"] == 3
    assert stay_a["cost_status"] == "LOWER_BOUND"
    assert stay_a["lower_bound_operator"] == ">"
    assert stay_a["total_cost"] is None
    assert stay_a["total_cost_min"] == 2700000.0
    assert stay_a["total_cost_max"] is None
    assert bs_a["estimated_min_total"] == 2700000.0
    assert bs_a["estimated_max_total"] is None
    assert bs_a["within_budget_certain"] is False
    assert "chắc chắn vượt ngân sách" in bs_a["budget_status_message"]

    # Case B: room price >= 450,000 -> 3 rooms x 2 nights = >= 2,700,000 vs budget 2,700,000 => may exceed budget!
    resp_b = client.post(
        "/api/v1/trips",
        headers=headers,
        json={
            "title": "R05 Lower Bound Non-Strict >=",
            "destination": "Đà Lạt",
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "budget": 2700000,
            "num_people": 6,
            "accommodations": [
                {
                    "accommodation_id": "acc-lb-ge",
                    "place_id": "lb_room_ge",
                    "name": place_ge.name,
                    "guest_count": 6,
                    "room_capacity": 2,
                    "booking_status": "NOT_BOOKED",
                }
            ],
        },
    )
    assert resp_b.status_code == 201, resp_b.text
    trip_b_id = resp_b.json()["trip_id"]
    detail_b = client.get(f"/api/v1/trips/{trip_b_id}", headers=headers).json()
    stay_b = detail_b["logistics"]["accommodations"][0]
    bs_b = detail_b["budget_summary"]

    assert stay_b["room_count"] == 3
    assert stay_b["cost_status"] == "LOWER_BOUND"
    assert stay_b["lower_bound_operator"] == ">="
    assert stay_b["total_cost"] is None
    assert stay_b["total_cost_min"] == 2700000.0
    assert stay_b["total_cost_max"] is None
    assert bs_b["estimated_min_total"] == 2700000.0
    assert bs_b["estimated_max_total"] is None
    assert bs_b["within_budget_certain"] is None
    assert "có khả năng vượt" in bs_b["budget_status_message"]
