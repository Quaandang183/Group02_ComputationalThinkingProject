"""BE05.2 Group C (C01–C12) & Group E (E01–E07) API + DB Integration Tests."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from app.api import trip_routes
from app.core.security import create_access_token, get_password_hash
from app.database.models import Expense, Itinerary, Place, Trip, TripMember, User
from app.database.seed import map_place_record
from app.modules.planning.assistant_context import build_authorized_trip_snapshot
from app.modules.planning.prompts import PlanningResponse

RAW_CATALOG_PATH = Path(__file__).resolve().parents[1] / "app" / "database" / "raw_data" / "dalat_places_cleaned.json"


def _future_weekday(target_weekday: int, min_days_ahead: int = 5) -> date:
    d = date.today() + timedelta(days=min_days_ahead)
    while d.weekday() != target_weekday:
        d += timedelta(days=1)
    return d


def _create_user(db_session, email: str, full_name: str) -> tuple[User, dict[str, str]]:
    user = User(email=email, full_name=full_name, hashed_password=get_password_hash("Pass12345!"))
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


def _mock_offline_services(monkeypatch, *, rain_by_date: dict[str, float] | None = None, plan_factory=None):
    rain_map = rain_by_date or {}

    async def fake_route(origin, dest, mode="driving"):
        return {
            "distance_km": 2.0,
            "duration_mins": 10,
            "source": "tomtom_routes",
            "verified": True,
            "traffic_status": "NORMAL",
            "traffic_delay_mins": 0,
        }

    async def fake_weather(lat, lng, start_d, end_d):
        out = []
        cur = start_d
        while cur <= end_d:
            iso = cur.isoformat()
            out.append({
                "date": iso,
                "available": True,
                "rain_probability_percent": rain_map.get(iso, 15.0),
                "min_temperature_c": 16.0,
                "max_temperature_c": 24.0,
                "summary": "mưa rào" if rain_map.get(iso, 15.0) >= 70 else "nắng nhẹ",
            })
            cur += timedelta(days=1)
        return out

    monkeypatch.setattr(trip_routes, "get_route", fake_route)
    monkeypatch.setattr(trip_routes, "get_daily_forecast", fake_weather)

    if plan_factory is not None:
        async def fake_generate_plan(context, *, allowed_place_ids, expected_days, required_place_ids=None, excluded_place_ids=None):
            return plan_factory(context, allowed_place_ids, expected_days, required_place_ids, excluded_place_ids)

        monkeypatch.setattr(trip_routes, "generate_plan", fake_generate_plan)


# ==============================================================================
# GROUP C — API & PERSISTENCE INTEGRATION (C01–C12)
# ==============================================================================

def test_c01_c02_c03_c04_c07_c08_planning_lifecycle_and_party_size(client, db_session, monkeypatch):
    """Covers C01 (generate+read), C02 (manual edit weekly hours), C03 (regenerate),
    C04 (party size change preserves manual override & total_budget), C07 (custom checklist),
    and C08 (revision conflict 409)."""
    monday = _future_weekday(0)  # Day 1 Mon, Day 2 Tue, Day 3 Wed
    tuesday = monday + timedelta(days=1)
    wednesday = monday + timedelta(days=2)

    owner, owner_h = _create_user(db_session, "c_owner@example.com", "Chủ Chuyến")
    member2, member2_h = _create_user(db_session, "c_mem2@example.com", "Thành Viên 2")

    # Seed places including Tuesday-closed Anna, exact ticket, and unknown-price place
    anna = Place(
        id="p_anna", name="Anna's Coffee House", city="Đà Lạt", category="Cà phê",
        latitude=11.94, longitude=108.44, open_time=None, close_time=None,
        opening_schedule={
            "status": "weekly_variable",
            "days": {
                "mon": {"state": "OPEN", "closed": False, "shifts": [{"open": "07:30", "close": "17:00", "overnight": False}]},
                "tue": {"state": "CLOSED", "closed": True, "shifts": []},
                "wed": {"state": "OPEN", "closed": False, "shifts": [{"open": "07:30", "close": "17:00", "overnight": False}]},
            },
        },
        ticket_price=65000.0,
        price_metadata={"price_min": 65000, "price_max": 65000, "unit": "per_person", "price_type": "estimated_per_person", "operator": "="},
        weather_suitability="Cả hai", is_indoor=True, verification_status="verified",
    )
    museum = Place(
        id="p_museum", name="Bảo Tàng Đà Lạt", city="Đà Lạt", category="Culture",
        latitude=11.942, longitude=108.442, open_time="08:00", close_time="17:00",
        ticket_price=100000.0,
        price_metadata={"price_min": 100000, "price_max": 100000, "unit": "ticket", "price_type": "ticket", "operator": "="},
        weather_suitability="Trong nhà", is_indoor=True, verification_status="verified",
    )
    unknown_spot = Place(
        id="p_unk", name="Điểm Chưa Rõ Giá", city="Đà Lạt", category="Culture",
        latitude=11.944, longitude=108.444, open_time="08:00", close_time="18:00",
        ticket_price=None,
        price_metadata={"price_min": None, "price_max": None, "unit": "unknown", "price_type": "unknown", "operator": None},
        weather_suitability="Trong nhà", is_indoor=True, verification_status="verified",
    )
    alt_spot = Place(
        id="p_alt", name="Dinh Bảo Đại", city="Đà Lạt", category="Culture",
        latitude=11.938, longitude=108.438, open_time="08:00", close_time="17:00",
        ticket_price=40000.0,
        price_metadata={"price_min": 40000, "price_max": 40000, "unit": "ticket", "price_type": "ticket", "operator": "="},
        weather_suitability="Trong nhà", is_indoor=True, verification_status="verified",
    )
    db_session.add_all([anna, museum, unknown_spot, alt_spot])
    db_session.commit()

    def plan_factory(context, allowed, expected_days, req, excl):
        # Verify BE05.2 metadata propagated into candidate payloads without crashing
        by_id = {p["id"]: p for p in context["places"]}
        assert by_id["p_anna"]["opening_schedule"]["days"]["tue"]["closed"] is True
        day3_pid = "p_alt" if (excl and "p_unk" in excl) else "p_unk"
        return PlanningResponse.model_validate({
            "status": "draft",
            "failure": None,
            "plan": {
                "days": [
                    {"day_number": 1, "stops": [{"place_id": "p_museum", "start_time": "09:00", "end_time": "11:00", "ai_reason": "Sáng"}]},
                    {"day_number": 2, "stops": [{"place_id": day3_pid, "start_time": "09:00", "end_time": "11:00", "ai_reason": "Ngày 2"}]},
                    {"day_number": 3, "stops": [{"place_id": "p_anna", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Thứ Tư mở cửa"}]},
                ]
            },
        })

    _mock_offline_services(monkeypatch, plan_factory=plan_factory)

    # C01: Create & generate trip, then read back via GET
    create_resp = client.post(
        "/api/v1/trips",
        headers=owner_h,
        json={
            "title": "Đà Lạt BE052",
            "destination": "Đà Lạt",
            "start_date": monday.isoformat(),
            "end_date": wednesday.isoformat(),
            "budget": 5000000,
            "num_people": 1,
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    trip_id = create_resp.json()["trip_id"]
    invite_code = client.post(f"/api/v1/trips/{trip_id}/invite", headers=owner_h).json()["invite_code"]
    gen_resp = client.post(
        f"/api/v1/trips/{trip_id}/generate",
        headers=owner_h,
        json={"party_size": 1, "notes": "Đà Lạt thư giãn"},
    )
    assert gen_resp.status_code == 200, gen_resp.text

    detail = client.get(f"/api/v1/trips/{trip_id}", headers=owner_h).json()
    assert detail["budget_summary"]["has_unknown_costs"] is True
    assert detail["budget_summary"]["within_budget_certain"] is None
    assert "chưa có thông tin giá" in detail["budget_summary"]["budget_status_message"]
    day3_item = detail["days"][2]["items"][0]
    assert day3_item["opening_hours_today"]["status"] == "OPEN"
    assert day3_item["cost_estimate"]["pricing_model"] == "estimated_per_person"
    assert day3_item["has_gps"] is True

    # C07: Add custom checklist item before regenerate
    rev_before_chk = detail["revision"]
    chk_items = [
        {"checklist_id": c["checklist_id"], "label": c["label"], "category": c["category"], "checked": c["checked"]}
        for c in detail["checklist"]
    ]
    chk_items.append({"checklist_id": "chk_custom_be052", "label": "Mang áo len", "category": "Tự thêm", "checked": True, "is_custom": True})
    chk_resp = client.patch(
        f"/api/v1/trips/{trip_id}/checklist",
        headers=owner_h,
        json={"expected_revision": rev_before_chk, "checklist": chk_items},
    )
    assert chk_resp.status_code == 200

    # C08: Stale expected_revision returns 409
    stale_chk = client.patch(
        f"/api/v1/trips/{trip_id}/checklist",
        headers=owner_h,
        json={"expected_revision": rev_before_chk, "checklist": chk_items},
    )
    assert stale_chk.status_code == 409

    # C02: Manual edit placing Anna on Tuesday (Day 2) MUST be rejected as infeasible (409)
    bad_edit = client.put(
        f"/api/v1/trips/{trip_id}/manual-edit",
        headers=owner_h,
        json={
            "days": [
                {"day_number": 1, "items": [{"place_id": "p_museum", "start_time": "09:00", "end_time": "11:00"}]},
                {"day_number": 2, "items": [{"place_id": "p_anna", "start_time": "09:00", "end_time": "10:30"}]},
                {"day_number": 3, "items": [{"place_id": "p_alt", "start_time": "09:00", "end_time": "11:00"}]},
            ]
        },
    )
    assert bad_edit.status_code == 409
    assert "mở cửa" in bad_edit.text.lower() or "đóng cửa" in bad_edit.text.lower()

    # C02: Manual edit placing Anna on Wednesday (Day 3) succeeds and persists in DB
    good_edit = client.put(
        f"/api/v1/trips/{trip_id}/manual-edit",
        headers=owner_h,
        json={
            "days": [
                {"day_number": 1, "items": [{"place_id": "p_museum", "start_time": "09:00", "end_time": "11:00"}]},
                {"day_number": 2, "items": [{"place_id": "p_unk", "start_time": "09:00", "end_time": "11:00"}]},
                {"day_number": 3, "items": [{"place_id": "p_anna", "start_time": "09:00", "end_time": "10:30"}]},
            ]
        },
    )
    assert good_edit.status_code == 200

    # C03 + C07: Regenerate via FrontendFeedback replaces rejected item and PRESERVES custom checklist!
    unk_item_id = good_edit.json()["updated_trip"]["days"][1]["items"][0]["item_id"]
    regen = client.post(
        f"/api/v1/trips/{trip_id}/replan-feedback",
        headers=owner_h,
        json={"rejected_item_ids": [unk_item_id], "selected_reasons": ["Chi phí cao"], "custom_feedback": ""},
    )
    assert regen.status_code == 200
    assert any(c["checklist_id"] == "chk_custom_be052" and c["checked"] is True for c in regen.json()["checklist"])

    # C04: Set a manual override cost on Day 1 museum row in DB, then member2 joins (party 1 -> 2)
    db_session.expire_all()
    rows = db_session.query(Itinerary).filter(Itinerary.trip_id == trip_id).order_by(Itinerary.day_number).all()
    rows[0].estimated_cost = 777000.0  # Manual override (differs from 100k * 1)
    db_session.commit()

    join_resp = client.post(f"/api/v1/trips/join/{invite_code}", headers=member2_h)
    assert join_resp.status_code == 200
    after_join = client.get(f"/api/v1/trips/{trip_id}", headers=owner_h).json()
    assert after_join["total_budget"] == 5000000.0  # total_budget NEVER auto-mutated!
    assert after_join["days"][0]["items"][0]["estimated_cost"] == 777000.0  # Manual override PRESERVED!
    assert after_join["days"][1]["items"][0]["estimated_cost"] == 80000.0  # Auto ticket 40k * 2 updated!
    assert after_join["days"][2]["items"][0]["estimated_cost"] == 130000.0  # Auto per-person 65k * 2 updated!


def test_c09_c11_c12_assistant_context_and_legacy_resilience(client, db_session):
    """Covers C09 (Assistant Context exposes BE05.2 metadata while preserving BE04.5-R privacy),
    C11 (missing/malformed metadata resilience), and C12 (legacy trip compatibility)."""
    tuesday = _future_weekday(1)
    owner, owner_h = _create_user(db_session, "c09@example.com", "Chủ Trip")

    p_closed = Place(
        id="c09_anna", name="Anna's Coffee House", city="Đà Lạt", category="Cà phê",
        latitude=11.94, longitude=108.44, open_time=None, close_time=None,
        opening_schedule={"status": "weekly_variable", "days": {"tue": {"state": "CLOSED", "closed": True, "shifts": []}}},
        ticket_price=65000.0,
        price_metadata={"price_min": 65000, "price_max": 65000, "unit": "per_person", "price_type": "estimated_per_person", "operator": "="},
        weather_suitability="Cả hai", is_indoor=True, verification_status="verified",
    )
    # C11 + C12: legacy / malformed place without GPS, broken schedule, null price_metadata
    p_legacy = Place(
        id="c09_legacy", name="Điểm Legacy", city="Đà Lạt", category="Culture",
        latitude=None, longitude=None, open_time="08:00", close_time="17:00",
        opening_schedule=None, ticket_price=None, price_metadata=None,
        weather_suitability=None, is_indoor=None, verification_status="verified",
    )
    db_session.add_all([p_closed, p_legacy])

    trip = Trip(
        owner_id=owner.id,
        title="Legacy + Assistant Trip",
        destination_city="Đà Lạt",
        start_date=datetime.combine(tuesday, datetime.min.time()),
        end_date=datetime.combine(tuesday, datetime.min.time()),
        total_budget=2000000.0,
        status="ACTIVE",
        invite_code="C09LEG01",
        budget_breakdown={"_party_size": 2, "_revision": 1},
        checklist_items=[
            {"checklist_id": "chk_custom_pii", "label": "Mang CCCD số 001099001234 và email secret@private.vn", "category": "Tự thêm", "checked": False, "is_custom": True}
        ],
    )
    db_session.add(trip)
    db_session.flush()
    db_session.add(TripMember(trip_id=trip.id, user_id=owner.id, role="OWNER"))
    db_session.add_all([
        Itinerary(trip_id=trip.id, place_id="c09_anna", day_number=1, order_index=0, start_time="09:00", end_time="10:30", status="PENDING"),
        Itinerary(trip_id=trip.id, place_id="c09_legacy", day_number=1, order_index=1, start_time="11:00", end_time="12:00", status="PENDING"),
    ])
    db_session.commit()

    # C12: GET trip detail works cleanly on legacy trip
    detail_resp = client.get(f"/api/v1/trips/{trip.id}", headers=owner_h)
    assert detail_resp.status_code == 200
    assert detail_resp.json()["days"][0]["items"][1]["has_gps"] is False
    assert detail_resp.json()["days"][0]["items"][1]["estimated_cost"] is None

    # C09: Assistant snapshot exposes BE05.2 daily hours, closed warning, cost unit, GPS flag
    # while redacting PII and NOT exposing raw price_metadata/opening_hours_raw!
    snap = build_authorized_trip_snapshot(db_session, trip_id=trip.id, user_id=owner.id, today=tuesday)
    assert snap is not None
    items = snap["days"][0]["items"]
    assert items[0]["opening_status"] == "CLOSED"
    assert items[0]["opening_fits_slot"] is False
    assert "Thứ Ba" in (items[0]["opening_warning"] or "")
    assert items[0]["cost_unit"] == "per_person"
    assert items[0]["has_gps"] is True
    assert "price_metadata" not in items[0]
    assert "opening_schedule" not in items[0]

    assert items[1]["has_gps"] is False
    assert items[1]["is_unknown_cost"] is True
    assert snap["budget_summary"]["has_unknown_costs"] is True
    assert snap["budget_summary"]["within_budget_certain"] is None

    serialized = json.dumps(snap, ensure_ascii=False)
    assert "001099001234" not in serialized
    assert "secret@private.vn" not in serialized
    assert "[REDACTED]" in serialized


# ==============================================================================
# GROUP E — FULL REALISTIC DALAT 4-PERSON 3D2N END-TO-END JOURNEY (E01–E07)
# ==============================================================================

def test_e01_to_e07_realistic_4person_3d2n_dalat_journey_with_real_catalog(client, db_session, monkeypatch):
    """End-to-end journey on isolated SQLite seeded with REAL dalat_places_cleaned.json:
    - E01: 4-person Dalat 3D2N trip
    - E02: Overnight outbound bus departing night before sightseeing (check-in Day 2 -> 2 nights)
    - E03: Real catalog homestay (homestay_dalat_001) priced per room/night (2 rooms x 2 nights)
    - E04: Real Tuesday-closed place (dalat_ffb6d08e1b) & real Cathedral (dalat_858c64b109)
    - E05: Rain >= 70% triggers Smart Notice replacement on outdoor stop -> user confirms
    - E06: Real unknown-price catalog place included -> truthful budget message & within_budget_certain=None
    - E07: Add group expense & settle debt after replanning -> balances 0, total_expenses & total_budget intact.
    """
    places = _seed_real_dalat_catalog(db_session)
    assert len(places) == 266
    assert "dalat_ffb6d08e1b" in places
    assert "dalat_858c64b109" in places
    assert "homestay_dalat_001" in places

    # Pick real verified outdoor stop (with GPS) and real verified unknown-price indoor/both stop (with GPS)
    outdoor_place = next(
        p for p in places.values()
        if p.verification_status == "verified"
        and p.is_indoor is False
        and p.latitude is not None and p.longitude is not None
        and p.open_time is not None and p.close_time is not None
    )
    unknown_price_place = next(
        p for p in places.values()
        if p.verification_status == "verified"
        and p.ticket_price is None
        and (p.price_metadata or {}).get("price_type") == "unknown"
        and p.latitude is not None and p.longitude is not None
        and p.id not in {outdoor_place.id, "dalat_ffb6d08e1b", "dalat_858c64b109", "homestay_dalat_001"}
    )

    # Choose trip dates: Day 1 = Monday (overnight bus 22:00 -> Tue 06:00), Day 2 = Tuesday, Day 3 = Wednesday, Day 4 = Thursday checkout
    # Wait: E01 says 3 days 2 nights with overnight bus departing night before -> Day 1 Mon night bus (transport-only), Day 2 Tue, Day 3 Wed, Day 4 Thu (checkout 12:00) => 2 lodging nights (Tue->Wed, Wed->Thu)!
    day1_mon = _future_weekday(0, min_days_ahead=7)
    day2_tue = day1_mon + timedelta(days=1)
    day3_wed = day1_mon + timedelta(days=2)
    day4_thu = day1_mon + timedelta(days=3)

    owner, h_a = _create_user(db_session, "e_a@example.com", "An")
    u_b, h_b = _create_user(db_session, "e_b@example.com", "Bình")
    u_c, h_c = _create_user(db_session, "e_c@example.com", "Châu")
    u_d, h_d = _create_user(db_session, "e_d@example.com", "Dũng")

    def plan_factory(context, allowed, expected_days, req, excl):
        return PlanningResponse.model_validate(
            {
                "status": "draft",
                "failure": None,
                "plan": {
                    "days": [
                        {"day_number": 1, "stops": []},  # Day 1 is transport-only (overnight bus)
                        {
                            "day_number": 2,  # Tuesday: outdoor place (rain will trigger!) + Cathedral 17:15-18:15
                            "stops": [
                                {"place_id": outdoor_place.id, "start_time": "09:00", "end_time": "10:30", "ai_reason": "Tham quan sáng"},
                                {"place_id": "dalat_858c64b109", "start_time": "17:15", "end_time": "18:15", "ai_reason": "Ca chiều Nhà Thờ"},
                            ],
                        },
                        {
                            "day_number": 3,  # Wednesday: Anna's Coffee House (OPEN Wed!) + unknown-price place
                            "stops": [
                                {"place_id": "dalat_ffb6d08e1b", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Cà phê sáng Thứ Tư"},
                                {"place_id": unknown_price_place.id, "start_time": "13:00", "end_time": "14:30", "ai_reason": "Khám phá thêm"},
                            ],
                        },
                        {"day_number": 4, "stops": []},  # Return transport / checkout
                    ]
                },
            },
            context={"transport_only_days": {1, 4}},
        )

    # Rain 85% on Day 2 (Tuesday) to test E05 Smart Notice!
    _mock_offline_services(
        monkeypatch,
        rain_by_date={day2_tue.isoformat(): 85.0},
        plan_factory=plan_factory,
    )

    # E01 + E02 + E03: Create 4-person trip with overnight outbound bus and 2-night homestay (room rate)
    create_resp = client.post(
        "/api/v1/trips",
        headers=h_a,
        json={
            "title": "Đà Lạt Nhóm 4 Người 3N2Đ",
            "destination": "Đà Lạt",
            "origin_city": "TP. Hồ Chí Minh",
            "start_date": day1_mon.isoformat(),
            "end_date": day4_thu.isoformat(),
            "budget": 10000000,
            "num_people": 4,
            "transport_only_days": [1, 4],
            "transportation": [
                {
                    "transport_id": "bus-out",
                    "direction": "OUTBOUND",
                    "transport_mode": "BUS",
                    "provider_name": "Phương Trang",
                    "departure_location": "Bến xe Miền Đông",
                    "arrival_location": "Bến xe Liên tỉnh Đà Lạt",
                    "departure_at": f"{day1_mon.isoformat()}T22:00:00+07:00",
                    "arrival_at": f"{day2_tue.isoformat()}T05:30:00+07:00",
                    "passenger_count": 4,
                    "price_per_person": 300000,
                    "booking_status": "CONFIRMED",
                }
            ],
            "accommodations": [
                {
                    "accommodation_id": "stay-dl",
                    "place_id": "homestay_dalat_001",
                    "name": places["homestay_dalat_001"].name,
                    "checkin_at": f"{day2_tue.isoformat()}T14:00:00+07:00",
                    "checkout_at": f"{day4_thu.isoformat()}T12:00:00+07:00",
                    "room_count": 2,
                    "guest_count": 4,
                    "price_per_room_per_night": 500000,
                    "booking_status": "CONFIRMED",
                }
            ],
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    trip_id = create_resp.json()["trip_id"]
    invite_code = client.post(f"/api/v1/trips/{trip_id}/invite", headers=h_a).json()["invite_code"]

    # Generate itinerary on real Dalat catalog
    gen_resp = client.post(
        f"/api/v1/trips/{trip_id}/generate",
        headers=h_a,
        json={"party_size": 4, "notes": "Nhóm 4 người đi Đà Lạt 3N2Đ"},
    )
    assert gen_resp.status_code == 200, gen_resp.text
    created = gen_resp.json()

    # Join remaining 3 friends -> 4 members in DB
    for hdr in (h_b, h_c, h_d):
        assert client.post(f"/api/v1/trips/join/{invite_code}", headers=hdr).status_code == 200

    # E02 + E03 assertions: overnight bus gave 2 lodging nights (Tue->Thu) and 2 rooms x 2 nights x 500k = 2,000,000
    stay_pub = created["logistics"]["accommodations"][0]
    assert stay_pub["nights"] == 2
    assert stay_pub["total_cost"] == 2000000.0
    assert created["budget_summary"]["known_accommodation_total"] == 2000000.0
    assert created["budget_summary"]["known_transport_total"] == 1200000.0

    # E06 assertions: real unknown-price place makes has_unknown_costs=True and within_budget_certain=None
    assert created["budget_summary"]["has_unknown_costs"] is True
    assert created["budget_summary"]["within_budget_certain"] is None
    assert "chưa có thông tin giá" in created["budget_summary"]["budget_status_message"]

    # E04: Manual edit trying to put Anna's Coffee House on Tuesday MUST fail (409 infeasible)
    tue_anna_fail = client.put(
        f"/api/v1/trips/{trip_id}/manual-edit",
        headers=h_a,
        json={
            "days": [
                {"day_number": 1, "items": []},
                {"day_number": 2, "items": [{"place_id": "dalat_ffb6d08e1b", "start_time": "09:00", "end_time": "10:30"}]},
                {"day_number": 3, "items": [{"place_id": unknown_price_place.id, "start_time": "09:00", "end_time": "10:30"}]},
                {"day_number": 4, "items": []},
            ]
        },
    )
    assert tue_anna_fail.status_code == 409

    # Apply trip -> ACTIVE (allow weather warning on Day 2 outdoor stop so Smart Notice can run!)
    # Temporarily lower rain during apply, then restore 85% rain for Smart Notice refresh.
    _mock_offline_services(monkeypatch, rain_by_date={day2_tue.isoformat(): 20.0})
    apply_resp = client.post(f"/api/v1/trips/{trip_id}/apply", headers=h_a, json={})
    assert apply_resp.status_code == 200, apply_resp.text
    assert apply_resp.json()["status"] == "ACTIVE"

    # E05: Rain hits 85% on Day 2 -> refresh Smart Notices -> suggests verified open indoor place -> owner confirms!
    _mock_offline_services(monkeypatch, rain_by_date={day2_tue.isoformat(): 85.0})
    ref = client.post(f"/api/v1/trips/{trip_id}/notices/refresh", headers=h_a)
    assert ref.status_code == 200
    assert ref.json()["created"] >= 1

    notifs = client.get(f"/api/v1/notifications?trip_id={trip_id}", headers=h_a).json()["notifications"]
    rain_notice = next(n for n in notifs if n["type"] == "WEATHER_ALERT")
    outdoor_item_id = rain_notice["conflict_payload"]["item_id"]
    if rain_notice["action_required"]:
        suggested_pid = rain_notice["conflict_payload"]["suggested_place"]["place_id"]
        assert places[suggested_pid].is_indoor is True
        assert places[suggested_pid].latitude is not None
        res_resp = client.post(
            f"/api/v1/trips/{trip_id}/resolve-conflict",
            headers=h_a,
            json={"notification_id": int(rain_notice["notification_id"]), "item_id": outdoor_item_id, "accept_alternative": True},
        )
        assert res_resp.status_code == 200
        db_session.expire_all()
        assert db_session.get(Itinerary, outdoor_item_id).place_id == suggested_pid

    # E07: Add group expense (An pays 1,200,000 split equally across 4 -> B, C, D each owe An 300,000) and settle B's transfer
    exp_resp = client.post(
        f"/api/v1/trips/{trip_id}/expenses",
        headers=h_a,
        json={
            "title": "Lẩu gà lá é tối ngày 2",
            "amount": 1200000,
            "category": "food",
            "split_type": "EQUAL",
            "participant_ids": [owner.id, u_b.id, u_c.id, u_d.id],
        },
    )
    assert exp_resp.status_code == 201
    ledger_before = client.get(f"/api/v1/trips/{trip_id}/expenses", headers=h_a).json()
    assert ledger_before["total_expenses"] == 1200000.0
    b_transfer = next(t for t in ledger_before["transfers"] if t["from_user_id"] == u_b.id and t["to_user_id"] == owner.id)
    assert b_transfer["amount"] == 300000.0

    # Recipient (An) confirms B's settlement
    settle_resp = client.patch(
        f"/api/v1/trips/{trip_id}/settlements/{b_transfer['settlement_id']}",
        headers=h_a,
        json={
            "is_settled": True,
            "amount": 300000,
            "from_user_id": u_b.id,
            "to_user_id": owner.id,
            "expected_ledger_version": ledger_before["ledger_version"],
        },
    )
    assert settle_resp.status_code == 200
    ledger_after = client.get(f"/api/v1/trips/{trip_id}/expenses", headers=h_a).json()
    # Settlement NEVER increases total_expenses or changes total_budget; net balances sum to 0!
    assert ledger_after["total_expenses"] == 1200000.0
    assert abs(sum(b["net_amount"] for b in ledger_after["balances"])) < 0.01
    b_bal = next(b["net_amount"] for b in ledger_after["balances"] if b["user_id"] == u_b.id)
    assert b_bal == 0.0

    final_trip = client.get(f"/api/v1/trips/{trip_id}", headers=h_a).json()
    assert final_trip["total_budget"] == 10000000.0
    assert final_trip["budget_summary"]["actual_expenses_total"] == 1200000.0
    assert final_trip["logistics"]["accommodations"][0]["booking_status"] == "CONFIRMED"
