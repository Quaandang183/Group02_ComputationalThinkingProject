"""BE05.3 Budget (B01–B06) and Full-Journey API/DB Integration Tests (I01–I16)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.api import trip_routes
from app.core.security import create_access_token, get_password_hash
from app.database.models import Itinerary, Place, Trip, User
from app.database.seed import map_place_record
from app.modules.planning.assistant_context import build_authorized_trip_snapshot
from app.modules.planning.logistics_service import (
    compute_trip_budget_summary,
    normalize_accommodations,
    normalize_transport_legs,
)
from app.modules.planning.prompts import PlanningResponse

RAW_CATALOG_PATH = Path(__file__).resolve().parents[1] / "app" / "database" / "raw_data" / "dalat_places_cleaned.json"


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


def _mock_offline_services(
    monkeypatch,
    *,
    rain_by_date: dict[str, float] | None = None,
    plan_factory=None,
    captured_contexts: list[dict[str, Any]] | None = None,
):
    rain_map = rain_by_date or {}

    async def fake_route(origin, dest, mode="driving"):
        return {
            "distance_km": 2.5,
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
        async def fake_generate_plan(
            context,
            *,
            allowed_place_ids,
            expected_days,
            required_place_ids=None,
            excluded_place_ids=None,
        ):
            if captured_contexts is not None:
                captured_contexts.append(context)
            return plan_factory(context, allowed_place_ids, expected_days, required_place_ids, excluded_place_ids)

        monkeypatch.setattr(trip_routes, "generate_plan", fake_generate_plan)


def _pick_sightseeing_ids(places: dict[str, Place], count: int = 4) -> list[str]:
    """Select verified Dalat sightseeing places that are open all-day/morning for deterministic schedules."""
    chosen: list[str] = []
    for pid, p in sorted(places.items()):
        if p.verification_status != "verified":
            continue
        cat = (p.category or "").lower()
        if any(tok in cat for tok in ("homestay", "hotel", "khách sạn", "lưu trú", "resort", "villa", "stay")):
            continue
        if p.latitude is None or p.longitude is None:
            continue
        sched = p.opening_schedule or {}
        if sched.get("status") == "open_24h" or (p.open_time == "07:00" and p.close_time in ("17:00", "18:00", "21:00", "22:00")):
            chosen.append(pid)
        if len(chosen) >= count:
            break
    # Fallback to any verified non-lodging places with GPS
    if len(chosen) < count:
        for pid, p in sorted(places.items()):
            if pid in chosen or p.verification_status != "verified":
                continue
            cat = (p.category or "").lower()
            if any(tok in cat for tok in ("homestay", "hotel", "khách sạn", "lưu trú", "resort", "villa", "stay")):
                continue
            if p.latitude is not None and p.longitude is not None:
                chosen.append(pid)
            if len(chosen) >= count:
                break
    return chosen


def _window_aware_plan_factory(sightseeing_ids: list[str]):
    """Build a valid PlanningResponse strictly inside every sightseeing day's activity_windows."""
    def factory(context, allowed_place_ids, expected_days, required_place_ids, excluded_place_ids):
        windows_by_day: dict[int, list[dict[str, str]]] = {}
        for w in context.get("activity_windows") or []:
            windows_by_day.setdefault(int(w["day_number"]), []).append(w)
        transport_days = set(context.get("transport_only_days") or [])

        days_out = []
        idx = 0
        for d in range(1, expected_days + 1):
            if d in transport_days:
                days_out.append({"day_number": d, "stops": []})
                continue
            day_wins = windows_by_day.get(d, [{"start_time": "08:30", "end_time": "17:00"}])
            # Pick a 60-minute slot inside the first window that fits at least 60 minutes.
            stops = []
            for w in day_wins:
                sh, sm = map(int, w["start_time"].split(":"))
                eh, em = map(int, w["end_time"].split(":"))
                s_min = sh * 60 + sm
                e_min = eh * 60 + em
                if e_min - s_min >= 60 and sightseeing_ids:
                    start_m = max(s_min, 9 * 60) if s_min <= 9 * 60 and e_min >= 10 * 60 else s_min
                    end_m = start_m + 60
                    if end_m <= e_min:
                        pid = sightseeing_ids[idx % len(sightseeing_ids)]
                        idx += 1
                        stops.append({
                            "place_id": pid,
                            "start_time": f"{start_m // 60:02d}:{start_m % 60:02d}",
                            "end_time": f"{end_m // 60:02d}:{end_m % 60:02d}",
                            "ai_reason": f"Điểm tham quan hợp lệ ngày {d}.",
                        })
                        break
            days_out.append({"day_number": d, "stops": stops})
        return PlanningResponse.model_validate(
            {"status": "draft", "plan": {"days": days_out}, "failure": None},
            context={"transport_only_days": transport_days},
        )
    return factory


# ==============================================================================
# GROUP B — BUDGET RANGE INTEGRATION (B01–B06)
# ==============================================================================

def test_b01_b02_four_person_roundtrip_bus_plus_nha_gio_homestay_exact_ranges():
    """B01 & B02: 4 pax roundtrip 290k–350k = 2.32M–2.80M; Nhà Gió 2 rooms x 1 night 450k–850k = 0.90M–1.70M -> total 3.22M–4.50M."""
    start_d = date(2027, 3, 10)
    end_d = date(2027, 3, 12)
    legs = normalize_transport_legs(
        [
            {
                "transport_id": "t-out",
                "direction": "OUTBOUND",
                "transport_mode": "BUS",
                "departure_at": "2027-03-10T23:00:00+07:00",
                "arrival_at": "2027-03-11T06:00:00+07:00",
                "passenger_count": 4,
                "price_min_per_person": 290000,
                "price_max_per_person": 350000,
            },
            {
                "transport_id": "t-ret",
                "direction": "RETURN",
                "transport_mode": "BUS",
                "departure_at": "2027-03-12T14:00:00+07:00",
                "arrival_at": "2027-03-12T21:00:00+07:00",
                "passenger_count": 4,
                "price_min_per_person": 290000,
                "price_max_per_person": 350000,
            },
        ],
        start_date=start_d,
        end_date=end_d,
        default_party_size=4,
    )

    @dataclass
    class _PlaceStub:
        id: str
        name: str
        category: str
        ticket_price: float | None = None
        price_metadata: dict[str, Any] | None = None

    nha_gio = _PlaceStub(
        id="homestay_dalat_001",
        name="Nhà Gió Homestay",
        category="Homestay",
        price_metadata={
            "price_min": 450000,
            "price_max": 850000,
            "unit": "per_room_per_night",
            "price_type": "room_rate",
            "operator": "range",
        },
    )
    stays = normalize_accommodations(
        [
            {
                "accommodation_id": "s-1",
                "place_id": "homestay_dalat_001",
                "name": "Nhà Gió Homestay",
                "checkin_at": "2027-03-11T14:00:00+07:00",
                "checkout_at": "2027-03-12T12:00:00+07:00",
                "room_capacity": 2,
                "guest_count": 4,
            }
        ],
        start_date=start_d,
        end_date=end_d,
        default_party_size=4,
        catalog_places={"homestay_dalat_001": nha_gio},
    )

    # B01 + B02
    summary = compute_trip_budget_summary(
        total_budget=5_000_000,
        party_size=4,
        itinerary_rows=[],
        places_by_id={"homestay_dalat_001": nha_gio},
        logistics={"transportation": legs, "accommodations": stays},
    )
    assert summary["transport_min_total"] == 2_320_000.0
    assert summary["transport_max_total"] == 2_800_000.0
    assert summary["accommodation_min_total"] == 900_000.0
    assert summary["accommodation_max_total"] == 1_700_000.0
    assert summary["logistics_min_total"] == 3_220_000.0
    assert summary["logistics_max_total"] == 4_500_000.0
    assert summary["estimated_min_total"] == 3_220_000.0
    assert summary["estimated_max_total"] == 4_500_000.0
    assert summary["within_budget_certain"] is True
    assert summary["unknown_cost_items_count"] == 0

    # B03: Homestay appearing in itinerary must NOT be double counted!
    @dataclass
    class _RowStub:
        place_id: str
        estimated_cost: float | None = None

    summary_dup = compute_trip_budget_summary(
        total_budget=5_000_000,
        party_size=4,
        itinerary_rows=[_RowStub(place_id="homestay_dalat_001", estimated_cost=None)],
        places_by_id={"homestay_dalat_001": nha_gio},
        logistics={"transportation": legs, "accommodations": stays},
    )
    assert summary_dup["estimated_min_total"] == 3_220_000.0
    assert summary_dup["estimated_max_total"] == 4_500_000.0
    assert summary_dup["unknown_cost_items_count"] == 0


def test_b04_b05_b06_tight_budget_unknown_item_and_lower_bound_operator():
    """B04: tight budget warns without dropping return/stay; B05: unknown cost keeps within_budget_certain=None; B06: > vs >= preserved."""
    start_d = date(2027, 3, 10)
    end_d = date(2027, 3, 12)
    legs = normalize_transport_legs(
        [
            {
                "transport_id": "t-out",
                "direction": "OUTBOUND",
                "transport_mode": "BUS",
                "passenger_count": 4,
                "price_min_per_person": 290000,
                "price_max_per_person": 350000,
            },
            {
                "transport_id": "t-ret",
                "direction": "RETURN",
                "transport_mode": "BUS",
                "passenger_count": 4,
                "price_min_per_person": 290000,
                "price_max_per_person": 350000,
            },
        ],
        start_date=start_d,
        end_date=end_d,
        default_party_size=4,
    )

    # B04: Tight budget 2,000,000 < min 2,320,000 -> certain over budget!
    tight = compute_trip_budget_summary(
        total_budget=2_000_000,
        party_size=4,
        itinerary_rows=[],
        places_by_id={},
        logistics={"transportation": legs, "accommodations": []},
    )
    assert tight["within_budget_certain"] is False
    assert "vượt ngân sách" in tight["budget_status_message"].lower()
    assert "320.000" in tight["budget_status_message"]

    # B05: Unknown itinerary item -> within_budget_certain is None, max is None
    @dataclass
    class _UnknownPlace:
        id: str
        name: str
        category: str = "Tham quan"
        ticket_price: float | None = None
        price_metadata: dict[str, Any] | None = None

    @dataclass
    class _RowStub:
        place_id: str
        estimated_cost: float | None = None

    with_unknown = compute_trip_budget_summary(
        total_budget=10_000_000,
        party_size=4,
        itinerary_rows=[_RowStub(place_id="p_unk")],
        places_by_id={"p_unk": _UnknownPlace(id="p_unk", name="Quán Chưa Rõ Giá")},
        logistics={"transportation": legs, "accommodations": []},
    )
    assert with_unknown["within_budget_certain"] is None
    assert with_unknown["estimated_max_total"] is None
    assert with_unknown["unknown_cost_items_count"] == 1

    # B06: Strict '>' vs '>=' lower bound on accommodation
    @dataclass
    class _LBPlace:
        id: str
        name: str
        category: str
        ticket_price: float | None
        price_metadata: dict[str, Any]

    for op, expected_certain in ((">", False), (">=", None)):
        lb_p = _LBPlace(
            id="lb_stay",
            name="Villa LB",
            category="Homestay",
            ticket_price=None,
            price_metadata={
                "price_min": 500000,
                "price_max": None,
                "unit": "per_room_per_night",
                "price_type": "room_rate",
                "operator": op,
            },
        )
        stays = normalize_accommodations(
            [{
                "accommodation_id": "s-lb",
                "place_id": "lb_stay",
                "name": "Villa LB",
                "checkin_at": "2027-03-11T14:00:00+07:00",
                "checkout_at": "2027-03-12T12:00:00+07:00",
                "room_capacity": 2,
                "guest_count": 4,
            }],
            start_date=start_d,
            end_date=end_d,
            default_party_size=4,
            catalog_places={"lb_stay": lb_p},
        )
        assert stays[0]["lower_bound_operator"] == op
        lb_sum = compute_trip_budget_summary(
            total_budget=1_000_000,  # exactly equal to 2 rooms * 1 night * 500,000
            party_size=4,
            itinerary_rows=[],
            places_by_id={"lb_stay": lb_p},
            logistics={"transportation": [], "accommodations": stays},
        )
        assert lb_sum["estimated_min_total"] == 1_000_000.0
        assert lb_sum["estimated_max_total"] is None
        assert lb_sum["within_budget_certain"] is expected_certain


# ==============================================================================
# GROUP I — FULL JOURNEY API, PERSISTENCE, CHECKLIST, ASSISTANT & SAFETY (I01–I16)
# ==============================================================================

def test_i01_i03_i04_i05_i06_i07_i10_i11_full_3day_dalat_journey_and_assistant(client, db_session, monkeypatch):
    """Covers I01 (3-day full journey TP.HCM->Đà Lạt), I03 (no stop before arrival),
    I04 (no stop after return departure), I05 (no overlap check-in/check-out),
    I06 (Day 1 TRANSPORT_ONLY), I07 (idempotent regenerate), I10 (PATCH booking->CONFIRMED + checklist),
    and I11 (Assistant Context answers all logistics questions while redacting PII)."""
    places = _seed_real_dalat_catalog(db_session)
    sightseeing_ids = _pick_sightseeing_ids(places, 4)
    owner, owner_h = _create_user(db_session, "be053_owner@example.com", "Nguyễn Văn Chủ")

    captured_contexts: list[dict[str, Any]] = []
    _mock_offline_services(
        monkeypatch,
        plan_factory=_window_aware_plan_factory(sightseeing_ids),
        captured_contexts=captured_contexts,
    )

    payload = {
        "title": "Đà Lạt 3N2Đ nhóm 4 người",
        "origin_city": "TP.HCM",
        "destination": "Đà Lạt",
        "start_date": "2027-03-10",
        "end_date": "2027-03-12",
        "budget": 6_000_000,
        "num_people": 4,
        "travel_style": ["Chill", "Khám phá"],
        "preferences": ["Cà phê", "Thiên nhiên"],
        "notes": "Đi tối thứ 4, về chiều thứ 6",
        "logistics_preferences": {
            "preferred_transport_mode": "BUS",
            "preferred_accommodation_type": "HOMESTAY",
        },
    }
    res = client.post("/api/v1/trips/generate", json=payload, headers=owner_h)
    assert res.status_code == 201, res.text
    created = res.json()
    trip_id = created["trip_id"]

    # I01 & I06: Day 1 is TRANSPORT_ONLY with empty items; transport & stay auto-recommended
    assert created["origin_city"] == "TP.HCM"
    assert created["transport_only_days"] == [1]
    assert created["days"][0]["day_type"] == "TRANSPORT_ONLY"
    assert created["days"][0]["items"] == []
    assert len(created["days"][1]["items"]) >= 1
    assert len(created["days"][2]["items"]) >= 1

    # Transport & accommodation persisted and returned cleanly
    t_legs = created["logistics"]["transportation"]
    stays = created["logistics"]["accommodations"]
    assert len(t_legs) == 2
    assert len(stays) == 1
    assert stays[0]["nights"] == 1
    assert stays[0]["booking_status"] == "NOT_BOOKED"
    assert stays[0]["selection_state"] == "SUGGESTED"
    assert created["logistics"]["recommendations"]["transport"]["status"] == "RECOMMENDED"
    assert created["logistics"]["recommendations"]["accommodation"]["status"] == "RECOMMENDED"

    # AI context received remaining_budget_for_activities_vnd & activity_windows
    assert len(captured_contexts) == 1
    assert "remaining_budget_for_activities_vnd" in captured_contexts[0]
    assert captured_contexts[0]["remaining_budget_for_activities_vnd"] < 6_000_000

    # I03, I04, I05: Sightseeing items strictly obey arrival (06:00 + 30m), check-in (14:00-14:45), check-out (11:15-12:00), return (13:30 meeting)
    for item in created["days"][1]["items"]:
        assert item["start_time"] >= "06:30"
        assert not (item["start_time"] < "14:45" and item["end_time"] > "14:00")
    for item in created["days"][2]["items"]:
        assert item["end_time"] <= "11:15" or (item["start_time"] >= "12:00" and item["end_time"] <= "13:30")

    # Verify DB persistence via GET /api/v1/trips/{trip_id}
    reopened = client.get(f"/api/v1/trips/{trip_id}", headers=owner_h)
    assert reopened.status_code == 200
    re_data = reopened.json()
    assert len(re_data["logistics"]["transportation"]) == 2
    assert len(re_data["logistics"]["accommodations"]) == 1
    assert re_data["budget_summary"]["transport_min_total"] == 2_320_000.0
    assert re_data["budget_summary"]["transport_max_total"] == 2_800_000.0
    assert re_data["budget_summary"]["logistics_min_total"] >= 2_320_000.0

    # Add custom checklist item containing synthetic PII marker for I11 privacy check + check it off
    cl_update = client.patch(
        f"/api/v1/trips/{trip_id}/checklist",
        json={
            "expected_revision": re_data["revision"],
            "checklist": [
                *re_data["checklist"],
                {
                    "checklist_id": "chk_custom_be053_1",
                    "label": "Gọi tài xế 0901234567 mang CCCD 012345678901",
                    "category": "Tự thêm",
                    "checked": True,
                    "is_custom": True,
                },
            ],
        },
        headers=owner_h,
    )
    assert cl_update.status_code == 200, cl_update.text
    rev_after_cl = cl_update.json()["revision"]

    # I07: Regenerating DRAFT trip multiple times is idempotent (no duplicate legs/stays/events/checklist)
    regen1 = client.post(f"/api/v1/trips/{trip_id}/generate", json={"notes": "Tạo lại lần 1", "party_size": 4}, headers=owner_h)
    assert regen1.status_code == 200, regen1.text
    regen2 = client.post(f"/api/v1/trips/{trip_id}/generate", json={"notes": "Tạo lại lần 2", "party_size": 4}, headers=owner_h)
    assert regen2.status_code == 200, regen2.text
    r2 = regen2.json()
    assert len(r2["logistics"]["transportation"]) == 2
    assert len(r2["logistics"]["accommodations"]) == 1
    fe_ids = [ev["event_id"] for ev in r2["fixed_events"]]
    assert len(fe_ids) == len(set(fe_ids))
    cl_ids = [c["checklist_id"] for c in r2["checklist"]]
    assert len(cl_ids) == len(set(cl_ids))
    assert any(c["checklist_id"] == "chk_custom_be053_1" and c["checked"] is True for c in r2["checklist"])

    # I10: PATCH outbound bus booking to CONFIRMED removes outbound booking task & preserves custom checklist
    out_id = r2["logistics"]["transportation"][0]["transport_id"]
    p_book = client.patch(
        f"/api/v1/trips/{trip_id}/bookings/{out_id}",
        json={"booking_status": "CONFIRMED", "expected_revision": r2["revision"]},
        headers=owner_h,
    )
    assert p_book.status_code == 200, p_book.text
    assert p_book.json()["booking"]["booking_status"] == "CONFIRMED"
    assert not any(c["checklist_id"] == f"logi_book_transport_{out_id}" for c in p_book.json()["checklist"])
    assert any(c["checklist_id"] == "chk_custom_be053_1" and c["checked"] is True for c in p_book.json()["checklist"])
    # Return leg and stay still NOT_BOOKED -> still in checklist
    assert any(c["checklist_id"].startswith("logi_book_transport_") for c in p_book.json()["checklist"])
    assert any(c["checklist_id"].startswith("logi_book_stay_") for c in p_book.json()["checklist"])

    # I11: Assistant Context has all safe logistics/budget/checklist fields and redacts PII!
    snap = build_authorized_trip_snapshot(db_session, trip_id=trip_id, user_id=owner.id)
    serialized = json.dumps(snap, ensure_ascii=False)
    assert "Phương Trang" in serialized
    assert "Bến xe Miền Đông Mới" in serialized
    assert "2027-03-10T22:30:00+07:00" in serialized
    assert "2027-03-11T06:00:00+07:00" in serialized
    assert "2320000" in serialized
    assert snap["transportation"][0]["booking_status"] == "CONFIRMED"
    assert snap["accommodations"][0]["booking_status"] == "NOT_BOOKED"
    assert snap["accommodations"][0]["nights"] == 1
    # PII markers must be redacted in Assistant Context (but preserved in DB/checklist API!)
    assert "0901234567" not in serialized
    assert "012345678901" not in serialized
    assert "[REDACTED]" in serialized


def test_i02_five_day_journey_return_day5_and_three_nights(client, db_session, monkeypatch):
    """I02: 5-day trip TP.HCM -> Đà Lạt has return on Day 5 and 3 lodging nights (Day 2->Day 5)."""
    places = _seed_real_dalat_catalog(db_session)
    sightseeing_ids = _pick_sightseeing_ids(places, 6)
    _, owner_h = _create_user(db_session, "be053_5d@example.com", "Chủ 5 Ngày")
    _mock_offline_services(monkeypatch, plan_factory=_window_aware_plan_factory(sightseeing_ids))

    res = client.post(
        "/api/v1/trips/generate",
        json={
            "origin_city": "Sài Gòn",
            "destination": "Đà Lạt, Lâm Đồng",
            "start_date": "2027-04-10",
            "end_date": "2027-04-14",
            "budget": 10_000_000,
            "num_people": 4,
        },
        headers=owner_h,
    )
    assert res.status_code == 201, res.text
    data = res.json()
    assert len(data["days"]) == 5
    ret_leg = next(l for l in data["logistics"]["transportation"] if l["direction"] == "RETURN")
    assert ret_leg["departure_at"].startswith("2027-04-14T14:00:00")
    assert data["logistics"]["accommodations"][0]["nights"] == 3


def test_i08_i09_replan_and_smart_notice_preserve_bookings_settlements_and_checklist(client, db_session, monkeypatch):
    """I08 & I09: Replan and Smart Notice replacement preserve CONFIRMED bookings, expenses, settlements, ledger_version, and custom checklist."""
    places = _seed_real_dalat_catalog(db_session)
    # Pick an outdoor place for Day 2 so rain triggers Smart Notice, and indoor places for replacement
    outdoor = next(
        p for p in places.values()
        if p.verification_status == "verified"
        and p.is_indoor is False
        and p.latitude is not None
        and (p.opening_schedule or {}).get("status") == "open_24h"
        and not any(tok in (p.category or "").lower() for tok in ("homestay", "hotel", "lưu trú", "stay"))
    )
    indoor = next(
        p for p in places.values()
        if p.verification_status == "verified"
        and p.is_indoor is True
        and p.latitude is not None
        and not any(tok in (p.category or "").lower() for tok in ("homestay", "hotel", "lưu trú", "stay"))
    )

    owner, owner_h = _create_user(db_session, "be053_sn_owner@example.com", "Chủ SN")
    member, member_h = _create_user(db_session, "be053_sn_mem@example.com", "Thành Viên SN")

    def plan_fn(context, allowed_place_ids, expected_days, req, excl):
        return PlanningResponse.model_validate(
            {
                "status": "draft",
                "plan": {
                    "days": [
                        {"day_number": 1, "stops": []},
                        {"day_number": 2, "stops": [{"place_id": outdoor.id, "start_time": "09:00", "end_time": "10:30", "ai_reason": "Ngoài trời."}]},
                        {"day_number": 3, "stops": [{"place_id": indoor.id, "start_time": "09:00", "end_time": "10:00", "ai_reason": "Trong nhà."}]},
                    ]
                },
                "failure": None,
            },
            context={"transport_only_days": {1}},
        )

    _mock_offline_services(
        monkeypatch,
        rain_by_date={"2027-05-11": 15.0, "2027-05-12": 15.0},
        plan_factory=plan_fn,
    )

    created = client.post(
        "/api/v1/trips/generate",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-05-10",
            "end_date": "2027-05-12",
            "budget": 8_000_000,
            "num_people": 2,
        },
        headers=owner_h,
    )
    assert created.status_code == 201, created.text
    tid = created.json()["trip_id"]

    # Member joins
    inv = client.post(f"/api/v1/trips/{tid}/invite", json={}, headers=owner_h).json()["invite_code"]
    assert client.post(f"/api/v1/trips/join/{inv}", json={}, headers=member_h).status_code == 200

    # Confirm stay booking & add custom checklist item
    det = client.get(f"/api/v1/trips/{tid}", headers=owner_h).json()
    stay_id = det["logistics"]["accommodations"][0]["accommodation_id"]
    p_stay = client.patch(
        f"/api/v1/trips/{tid}/bookings/{stay_id}",
        json={"booking_status": "CONFIRMED", "expected_revision": det["revision"]},
        headers=owner_h,
    )
    assert p_stay.status_code == 200
    cl_res = client.patch(
        f"/api/v1/trips/{tid}/checklist",
        json={
            "expected_revision": p_stay.json()["revision"],
            "checklist": [
                *p_stay.json()["checklist"],
                {"checklist_id": "chk_custom_keep", "label": "Mang máy ảnh", "category": "Tự thêm", "checked": True, "is_custom": True},
            ],
        },
        headers=owner_h,
    )
    assert cl_res.status_code == 200

    # I08: Replan feedback on DRAFT preserves CONFIRMED stay booking and transport!
    replan_res = client.post(
        f"/api/v1/trips/{tid}/replan-feedback",
        json={"selected_reasons": ["Quá đông đúc"]},
        headers=owner_h,
    )
    assert replan_res.status_code == 200, replan_res.text
    after_replan = client.get(f"/api/v1/trips/{tid}", headers=owner_h).json()
    assert after_replan["logistics"]["accommodations"][0]["booking_status"] == "CONFIRMED"
    assert len(after_replan["logistics"]["transportation"]) == 2
    assert any(c["checklist_id"] == "chk_custom_keep" and c["checked"] is True for c in after_replan["checklist"])

    # Activate trip, add expense + confirm settlement, then trigger Smart Notice rain conflict
    act = client.post(f"/api/v1/trips/{tid}/apply", json={}, headers=owner_h)
    assert act.status_code == 200, act.text

    exp = client.post(
        f"/api/v1/trips/{tid}/expenses",
        json={"title": "Tiền cọc homestay", "amount": 1_000_000, "category": "accommodation", "split_type": "EQUAL"},
        headers=owner_h,
    )
    assert exp.status_code == 201, exp.text
    ledger_before = client.get(f"/api/v1/trips/{tid}/expenses", headers=owner_h).json()
    tr = ledger_before["transfers"][0]
    settled = client.patch(
        f"/api/v1/trips/{tid}/settlements/{tr['settlement_id']}",
        json={
            "is_settled": True,
            "amount": tr["amount"],
            "from_user_id": tr["from_user_id"],
            "to_user_id": tr["to_user_id"],
            "expected_ledger_version": ledger_before["ledger_version"],
        },
        headers=owner_h,
    )
    assert settled.status_code == 200, settled.text
    snap_before = client.get(f"/api/v1/trips/{tid}/expenses", headers=owner_h).json()

    # Mock heavy rain on Day 2 (2027-05-11) and refresh Smart Notice
    _mock_offline_services(monkeypatch, rain_by_date={"2027-05-11": 90.0, "2027-05-12": 15.0})
    refreshed = client.post(f"/api/v1/trips/{tid}/notices/refresh", json={}, headers=owner_h)
    assert refreshed.status_code == 200, refreshed.text
    notifs = client.get(f"/api/v1/notifications?trip_id={tid}", headers=owner_h).json()["notifications"]
    actionable = [n for n in notifs if n.get("action_required") is True]
    assert actionable, f"Expected actionable weather notice, got: {notifs}"
    day2_item_id = after_replan["days"][1]["items"][0]["item_id"]

    resolved = client.post(
        f"/api/v1/trips/{tid}/resolve-conflict",
        json={
            "notification_id": int(actionable[0]["notification_id"]),
            "item_id": day2_item_id,
            "accept_alternative": True,
        },
        headers=owner_h,
    )
    assert resolved.status_code == 200, resolved.text

    # I09: Settlements, ledger_version, expenses, CONFIRMED booking, and custom checklist all preserved!
    snap_after = client.get(f"/api/v1/trips/{tid}/expenses", headers=owner_h).json()
    assert snap_after["ledger_version"] == snap_before["ledger_version"]
    assert snap_after["settlements"] == snap_before["settlements"]
    assert snap_after["expenses"] == snap_before["expenses"]
    final_trip = client.get(f"/api/v1/trips/{tid}", headers=owner_h).json()
    assert final_trip["logistics"]["accommodations"][0]["booking_status"] == "CONFIRMED"
    assert any(c["checklist_id"] == "chk_custom_keep" and c["checked"] is True for c in final_trip["checklist"])


def test_i12_i13_legacy_trip_and_legacy_create_request_without_origin_city(client, db_session, monkeypatch):
    """I12 & I13: Legacy trips without _logistics/_schedule and CreateTripRequest without origin_city/preferences work cleanly."""
    places = _seed_real_dalat_catalog(db_session)
    sightseeing_ids = _pick_sightseeing_ids(places, 2)
    owner, owner_h = _create_user(db_session, "be053_legacy@example.com", "Chủ Legacy")
    _mock_offline_services(monkeypatch, plan_factory=_window_aware_plan_factory(sightseeing_ids))

    # I13: Legacy 1-day CreateTripRequest without origin_city or logistics_preferences
    res = client.post(
        "/api/v1/trips/generate",
        json={
            "destination": "Đà Lạt",
            "start_date": "2027-06-10",
            "end_date": "2027-06-10",
            "budget": 1_500_000,
            "num_people": 2,
        },
        headers=owner_h,
    )
    assert res.status_code == 201, res.text
    data = res.json()
    assert data["origin_city"] is None
    assert data["logistics"]["transportation"] == []
    assert data["logistics"]["accommodations"] == []
    assert data["logistics"]["recommendations"]["transport"]["status"] == "MISSING_ORIGIN"

    # I12: Legacy DB trip row with empty budget_breakdown (no _logistics or _schedule)
    legacy = Trip(
        owner_id=owner.id,
        title="Legacy Trip",
        destination_city="Đà Lạt",
        start_date=datetime(2027, 6, 15, 0, 0),
        end_date=datetime(2027, 6, 16, 0, 0),
        total_budget=Decimal("2000000"),
        status="DRAFT",
        budget_breakdown={"_party_size": 2, "_revision": 1},
        checklist_items=["Giấy tờ tùy thân"],
    )
    db_session.add(legacy)
    db_session.commit()
    got = client.get(f"/api/v1/trips/{legacy.id}", headers=owner_h)
    assert got.status_code == 200
    assert got.json()["logistics"]["transportation"] == []
    assert got.json()["logistics"]["accommodations"] == []


def test_i14_i15_i16_permissions_occ_stale_revision_and_trip_too_short(client, db_session, monkeypatch):
    """I14: non-owner member 403 on booking/logistics; I15: stale revision 409; I16: 1-day TP.HCM->Đà Lạt -> 422 TRIP_TOO_SHORT."""
    places = _seed_real_dalat_catalog(db_session)
    sightseeing_ids = _pick_sightseeing_ids(places, 3)
    _, owner_h = _create_user(db_session, "be053_perm_o@example.com", "Owner Perm")
    _, member_h = _create_user(db_session, "be053_perm_m@example.com", "Member Perm")
    _mock_offline_services(monkeypatch, plan_factory=_window_aware_plan_factory(sightseeing_ids))

    # I16: 1-day trip TP.HCM -> Đà Lạt overnight bus arrives Day 2 > end_date -> 422 TRIP_TOO_SHORT (never extends dates!)
    too_short = client.post(
        "/api/v1/trips/generate",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-07-10",
            "end_date": "2027-07-10",
            "budget": 3_000_000,
            "num_people": 2,
        },
        headers=owner_h,
    )
    assert too_short.status_code == 422, too_short.text
    assert too_short.json()["error"]["code"] == "TRIP_TOO_SHORT" or "ngắn" in too_short.text.lower()

    # Valid 3-day trip for I14 & I15
    ok = client.post(
        "/api/v1/trips/generate",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-07-10",
            "end_date": "2027-07-12",
            "budget": 6_000_000,
            "num_people": 2,
        },
        headers=owner_h,
    )
    assert ok.status_code == 201, ok.text
    tid = ok.json()["trip_id"]
    out_id = ok.json()["logistics"]["transportation"][0]["transport_id"]
    rev = ok.json()["revision"]

    # Member joins
    inv = client.post(f"/api/v1/trips/{tid}/invite", json={}, headers=owner_h).json()["invite_code"]
    assert client.post(f"/api/v1/trips/join/{inv}", json={}, headers=member_h).status_code == 200

    # I14: Non-owner member gets 403 on PATCH /bookings and PUT /logistics
    assert client.patch(
        f"/api/v1/trips/{tid}/bookings/{out_id}",
        json={"booking_status": "CONFIRMED", "expected_revision": rev},
        headers=member_h,
    ).status_code == 403
    assert client.put(
        f"/api/v1/trips/{tid}/logistics",
        json={"transportation": [], "accommodations": [], "expected_revision": rev},
        headers=member_h,
    ).status_code == 403

    # I15: Stale expected_revision returns 409
    first_patch = client.patch(
        f"/api/v1/trips/{tid}/bookings/{out_id}",
        json={"booking_status": "CONFIRMED", "expected_revision": rev},
        headers=owner_h,
    )
    assert first_patch.status_code == 200
    stale_patch = client.patch(
        f"/api/v1/trips/{tid}/bookings/{out_id}",
        json={"booking_status": "PENDING", "expected_revision": rev},
        headers=owner_h,
    )
    assert stale_patch.status_code == 409


def test_i17_flight_unavailable_via_api_keeps_empty_transport_and_returns_alternatives(client, db_session, monkeypatch):
    """Mode unavailable via POST /trips/generate: never fabricates flight, never silently switches to bus, surfaces alternatives."""
    places = _seed_real_dalat_catalog(db_session)
    sightseeing_ids = _pick_sightseeing_ids(places, 3)
    _, owner_h = _create_user(db_session, "be053_flight@example.com", "Chủ Máy Bay")
    _mock_offline_services(monkeypatch, plan_factory=_window_aware_plan_factory(sightseeing_ids))

    res = client.post(
        "/api/v1/trips/generate",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-08-10",
            "end_date": "2027-08-12",
            "budget": 10_000_000,
            "num_people": 4,
            "logistics_preferences": {"preferred_transport_mode": "FLIGHT"},
        },
        headers=owner_h,
    )
    assert res.status_code == 201, res.text
    data = res.json()
    assert data["logistics"]["transportation"] == []
    t_rec = data["logistics"]["recommendations"]["transport"]
    assert t_rec["status"] == "MODE_UNAVAILABLE"
    assert t_rec["needs_user_confirmation"] is True
    assert len(t_rec["alternatives"]) >= 1
    assert any("xác nhận" in w.lower() for w in data["logistics"]["completeness"]["warnings"])
