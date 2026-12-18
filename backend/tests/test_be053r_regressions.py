"""BE05.3-R Independent Review Regression Tests (R01-01..09, R02-01..08, R03-01..08).

Uses real FastAPI TestClient + isolated SQLite DB seeded offline with real dalat_places_cleaned.json
and mocked Gemini/OpenWeather/Maps (zero external API calls).
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.api import trip_routes
from app.core.security import create_access_token, get_password_hash
from app.database.models import Place, Trip, User
from app.database.seed import map_place_record
from app.modules.planning.accommodation_recommender import evaluate_stay_window
from app.modules.planning.assistant_context import build_authorized_trip_snapshot
from app.modules.planning.prompts import PlanningResponse
from app.modules.planning.transport_recommender import recommend_roundtrip_transport

LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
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


def _pick_sightseeing_ids(places: dict[str, Place], count: int = 4) -> list[str]:
    chosen: list[str] = []
    for pid, p in sorted(places.items()):
        if p.verification_status != "verified" or p.latitude is None or p.longitude is None:
            continue
        cat = (p.category or "").lower()
        if any(tok in cat for tok in ("homestay", "hotel", "khách sạn", "lưu trú", "resort", "villa", "stay")):
            continue
        if (p.opening_schedule or {}).get("status") == "open_24h":
            chosen.append(pid)
        if len(chosen) >= count:
            break
    return chosen


def _mock_offline(monkeypatch, sightseeing_ids: list[str]):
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
        out, cur = [], start_d
        while cur <= end_d:
            out.append({
                "date": cur.isoformat(),
                "available": True,
                "rain_probability_percent": 15.0,
                "min_temperature_c": 16.0,
                "max_temperature_c": 24.0,
                "summary": "nắng nhẹ",
            })
            cur += timedelta(days=1)
        return out

    async def fake_generate_plan(context, *, allowed_place_ids, expected_days, required_place_ids=None, excluded_place_ids=None):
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
            stops = []
            for w in day_wins:
                sh, sm = map(int, w["start_time"].split(":"))
                eh, em = map(int, w["end_time"].split(":"))
                s_min, e_min = sh * 60 + sm, eh * 60 + em
                if e_min - s_min >= 60 and sightseeing_ids:
                    start_m = max(s_min, 9 * 60) if s_min <= 9 * 60 and e_min >= 10 * 60 else s_min
                    end_m = start_m + 60
                    if end_m <= e_min:
                        stops.append({
                            "place_id": sightseeing_ids[idx % len(sightseeing_ids)],
                            "start_time": f"{start_m // 60:02d}:{start_m % 60:02d}",
                            "end_time": f"{end_m // 60:02d}:{end_m % 60:02d}",
                            "ai_reason": f"Điểm hợp lệ ngày {d}.",
                        })
                        idx += 1
                        break
            days_out.append({"day_number": d, "stops": stops})
        return PlanningResponse.model_validate(
            {"status": "draft", "plan": {"days": days_out}, "failure": None},
            context={"transport_only_days": transport_days},
        )

    monkeypatch.setattr(trip_routes, "get_route", fake_route)
    monkeypatch.setattr(trip_routes, "get_daily_forecast", fake_weather)
    monkeypatch.setattr(trip_routes, "generate_plan", fake_generate_plan)


# ==============================================================================
# R01 — PARTY SIZE CHANGE ON REGENERATION (R01-01 .. R01-09)
# ==============================================================================

def test_r01_01_02_06_07_08_party_size_increase_decrease_idempotent_db_and_assistant(client, db_session, monkeypatch):
    """Covers R01-01 (4->6), R01-02 (6->3), R01-06 (same party idempotent),
    R01-07 (GET readback from DB), R01-08 (assistant context, checklist, budget, fixed_events)."""
    places = _seed_real_dalat_catalog(db_session)
    sightseeing = _pick_sightseeing_ids(places)
    owner, owner_h = _create_user(db_session, "r01_main@example.com", "Chủ R01")
    _mock_offline(monkeypatch, sightseeing)

    # Step 1: POST /trips/generate for 4 guests
    res4 = client.post(
        "/api/v1/trips/generate",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-12",
            "budget": 6_000_000,
            "num_people": 4,
            "logistics_preferences": {
                "preferred_transport_mode": "BUS",
                "preferred_accommodation_type": "HOMESTAY",
            },
        },
        headers=owner_h,
    )
    assert res4.status_code == 201, res4.text
    d4 = res4.json()
    tid = d4["trip_id"]
    assert d4["num_people"] == 4
    assert [l["passenger_count"] for l in d4["logistics"]["transportation"]] == [4, 4]
    assert d4["logistics"]["accommodations"][0]["guest_count"] == 4
    assert d4["logistics"]["accommodations"][0]["room_count"] == 2
    assert d4["budget_summary"]["transport_min_total"] == 2_320_000.0
    assert d4["budget_summary"]["transport_max_total"] == 2_800_000.0

    # R01-01: Regenerate with party_size=6 -> 6 tickets each way (3.48M-4.20M), guest_count=6, room_count=3
    res6 = client.post(
        f"/api/v1/trips/{tid}/generate",
        json={"party_size": 6, "notes": "6 guests"},
        headers=owner_h,
    )
    assert res6.status_code == 200, res6.text

    # R01-07: Re-read from DB via GET /trips/{trip_id}
    got6 = client.get(f"/api/v1/trips/{tid}", headers=owner_h)
    assert got6.status_code == 200
    d6 = got6.json()
    assert d6["num_people"] == 6
    assert len(d6["logistics"]["transportation"]) == 2
    assert [l["passenger_count"] for l in d6["logistics"]["transportation"]] == [6, 6]
    assert d6["budget_summary"]["transport_min_total"] == 3_480_000.0
    assert d6["budget_summary"]["transport_max_total"] == 4_200_000.0

    stay6 = d6["logistics"]["accommodations"][0]
    assert stay6["guest_count"] == 6
    assert stay6["room_capacity"] == 2
    assert stay6["room_count"] == 3
    assert stay6["room_count_source"] == "DERIVED_FROM_CAPACITY"
    # Củi Homestay 300k-650k * 3 rooms * 1 night = 900k-1.95M
    assert stay6["total_cost_min"] == 900_000.0
    assert stay6["total_cost_max"] == 1_950_000.0
    assert d6["budget_summary"]["accommodation_min_total"] == 900_000.0
    assert d6["budget_summary"]["accommodation_max_total"] == 1_950_000.0

    # R01-08: Verify Assistant Context, checklist, budget, fixed_events have no duplicates and reflect 6 guests
    cl_ids6 = [c["checklist_id"] for c in d6["checklist"]]
    assert len(cl_ids6) == len(set(cl_ids6))
    fe_ids6 = [e["event_id"] for e in d6["fixed_events"]]
    assert len(fe_ids6) == len(set(fe_ids6))
    snap6 = build_authorized_trip_snapshot(db_session, trip_id=tid, user_id=owner.id)
    assert snap6["transportation"][0]["passenger_count"] == 6
    assert snap6["accommodations"][0]["guest_count"] == 6
    assert snap6["accommodations"][0]["room_count"] == 3
    assert snap6["budget_summary"]["transport_min_total"] == 3_480_000.0

    # R01-06: Regenerating again with the SAME party_size=6 does NOT duplicate resources or change totals
    res6_again = client.post(
        f"/api/v1/trips/{tid}/generate",
        json={"party_size": 6, "notes": "repeat 6 guests"},
        headers=owner_h,
    )
    assert res6_again.status_code == 200, res6_again.text
    d6_rep = res6_again.json()
    assert len(d6_rep["logistics"]["transportation"]) == 2
    assert len(d6_rep["logistics"]["accommodations"]) == 1
    assert d6_rep["budget_summary"]["transport_min_total"] == 3_480_000.0
    assert d6_rep["budget_summary"]["accommodation_min_total"] == 900_000.0
    assert len(d6_rep["checklist"]) == len(d6["checklist"])

    # R01-02: Reduce party_size from 6 -> 3 -> 3 tickets each way (1.74M-2.10M), ceil(3/2)=2 rooms
    res3 = client.post(
        f"/api/v1/trips/{tid}/generate",
        json={"party_size": 3, "notes": "3 guests"},
        headers=owner_h,
    )
    assert res3.status_code == 200, res3.text
    d3 = client.get(f"/api/v1/trips/{tid}", headers=owner_h).json()
    assert d3["num_people"] == 3
    assert [l["passenger_count"] for l in d3["logistics"]["transportation"]] == [3, 3]
    assert d3["budget_summary"]["transport_min_total"] == 1_740_000.0
    assert d3["budget_summary"]["transport_max_total"] == 2_100_000.0
    assert d3["logistics"]["accommodations"][0]["guest_count"] == 3
    assert d3["logistics"]["accommodations"][0]["room_count"] == 2
    assert d3["budget_summary"]["accommodation_min_total"] == 600_000.0


def test_r01_03_04_05_09_confirmed_and_manual_bookings_preserved_with_uncovered_warnings(client, db_session, monkeypatch):
    """Covers R01-03 (confirmed transport), R01-04 (confirmed stay), R01-05 (manual prices preserved),
    and R01-09 (mixed: outbound CONFIRMED + return SUGGESTED -> only return recalculated)."""
    places = _seed_real_dalat_catalog(db_session)
    sightseeing = _pick_sightseeing_ids(places)
    _, owner_h = _create_user(db_session, "r01_conf@example.com", "Chủ Confirmed")
    _mock_offline(monkeypatch, sightseeing)

    # Create trip for 4 guests with auto-suggested transport + stay
    created = client.post(
        "/api/v1/trips/generate",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-12",
            "budget": 10_000_000,
            "num_people": 4,
            "logistics_preferences": {
                "preferred_transport_mode": "BUS",
                "preferred_accommodation_type": "HOMESTAY",
            },
        },
        headers=owner_h,
    )
    assert created.status_code == 201, created.text
    d = created.json()
    tid = d["trip_id"]
    out_id = next(l["transport_id"] for l in d["logistics"]["transportation"] if l["direction"] == "OUTBOUND")
    stay_id = d["logistics"]["accommodations"][0]["accommodation_id"]

    # Confirm ONLY outbound transport (leave return SUGGESTED + NOT_BOOKED for R01-09!) and confirm stay (R01-04)
    p1 = client.patch(
        f"/api/v1/trips/{tid}/bookings/{out_id}",
        json={"booking_status": "CONFIRMED", "expected_revision": d["revision"]},
        headers=owner_h,
    )
    assert p1.status_code == 200
    p2 = client.patch(
        f"/api/v1/trips/{tid}/bookings/{stay_id}",
        json={"booking_status": "CONFIRMED", "expected_revision": p1.json()["revision"]},
        headers=owner_h,
    )
    assert p2.status_code == 200

    # Regenerate with party_size=6 -> outbound (CONFIRMED) stays 4 pax; return (SUGGESTED) updates to 6 pax; stay (CONFIRMED) stays 4 guests / 2 rooms!
    regen = client.post(
        f"/api/v1/trips/{tid}/generate",
        json={"party_size": 6, "notes": "6 người sau khi đặt 1 chiều và phòng"},
        headers=owner_h,
    )
    assert regen.status_code == 200, regen.text
    after = client.get(f"/api/v1/trips/{tid}", headers=owner_h).json()

    out_leg = next(l for l in after["logistics"]["transportation"] if l["direction"] == "OUTBOUND")
    ret_leg = next(l for l in after["logistics"]["transportation"] if l["direction"] == "RETURN")
    stay = after["logistics"]["accommodations"][0]

    # R01-03 & R01-09: Confirmed outbound NOT mutated; suggested return IS recalculated to 6!
    assert out_leg["booking_status"] == "CONFIRMED"
    assert out_leg["passenger_count"] == 4
    assert out_leg["total_cost_min"] == 1_160_000.0

    assert ret_leg["booking_status"] == "NOT_BOOKED"
    assert ret_leg["selection_state"] == "SUGGESTED"
    assert ret_leg["passenger_count"] == 6
    assert ret_leg["total_cost_min"] == 1_740_000.0
    assert ret_leg["total_cost_max"] == 2_100_000.0

    # R01-04: Confirmed stay NOT mutated
    assert stay["booking_status"] == "CONFIRMED"
    assert stay["guest_count"] == 4
    assert stay["room_count"] == 2

    # Uncovered guest warnings & budget MUST NOT claim within_budget_certain=True!
    bs = after["budget_summary"]
    assert bs["has_unknown_costs"] is True
    assert bs["within_budget_certain"] is not True
    all_warnings = " ".join(bs["budget_warnings"] + after["logistics"]["completeness"]["warnings"])
    assert "4/6" in all_warnings
    assert "thiếu 2" in all_warnings or "cho 2 khách" in all_warnings

    # R01-05: Manual booking with manual total_cost preserved across party_size increase
    manual = client.post(
        "/api/v1/trips/generate",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-12",
            "budget": 10_000_000,
            "num_people": 4,
            "transportation": [
                {
                    "transport_id": "m-out",
                    "direction": "OUTBOUND",
                    "transport_mode": "BUS",
                    "provider_name": "Nhà Xe Riêng",
                    "departure_at": "2027-03-10T23:00:00+07:00",
                    "arrival_at": "2027-03-11T06:00:00+07:00",
                    "passenger_count": 4,
                    "total_cost": 1_250_000,
                    "booking_status": "CONFIRMED",
                },
                {
                    "transport_id": "m-ret",
                    "direction": "RETURN",
                    "transport_mode": "BUS",
                    "provider_name": "Nhà Xe Riêng",
                    "departure_at": "2027-03-12T14:00:00+07:00",
                    "arrival_at": "2027-03-12T21:00:00+07:00",
                    "passenger_count": 4,
                    "total_cost": 1_250_000,
                    "booking_status": "CONFIRMED",
                },
            ],
            "accommodations": [
                {
                    "accommodation_id": "m-stay",
                    "place_id": "homestay_dalat_001",
                    "name": "Nhà Gió Homestay",
                    "checkin_at": "2027-03-11T14:00:00+07:00",
                    "checkout_at": "2027-03-12T12:00:00+07:00",
                    "guest_count": 4,
                    "room_count": 2,
                    "room_capacity": 2,
                    "total_cost": 1_111_000,
                    "booking_status": "CONFIRMED",
                }
            ],
        },
        headers=owner_h,
    )
    assert manual.status_code == 201, manual.text
    mtid = manual.json()["trip_id"]
    m_regen = client.post(f"/api/v1/trips/{mtid}/generate", json={"party_size": 6, "notes": "tăng lên 6"}, headers=owner_h)
    assert m_regen.status_code == 200, m_regen.text
    md = m_regen.json()
    assert md["logistics"]["transportation"][0]["total_cost"] == 1_250_000.0
    assert md["logistics"]["transportation"][0]["passenger_count"] == 4
    assert md["logistics"]["accommodations"][0]["total_cost"] == 1_111_000.0
    assert md["logistics"]["accommodations"][0]["room_count"] == 2
    assert md["budget_summary"]["within_budget_certain"] is not True


# ==============================================================================
# R02 — TRANSPORT SCHEDULE INTEGRITY (R02-01 .. R02-08)
# ==============================================================================

def test_r02_01_02_03_unmatched_preferences_never_fabricate_catalog_times_via_api(client, db_session, monkeypatch):
    """R02-01 (02:17) & R02-02 (23:00 return) via HTTP API: NEVER produce FUTA 02:17 or shifted 17:00->00:00!
    R02-03 (matching 23:00 / 14:00): matches catalog cleanly without mismatch warning."""
    places = _seed_real_dalat_catalog(db_session)
    sightseeing = _pick_sightseeing_ids(places)
    _, owner_h = _create_user(db_session, "r02_api@example.com", "Chủ R02")
    _mock_offline(monkeypatch, sightseeing)

    # R02-01 + R02-02: Reviewer's exact repro payload!
    res = client.post(
        "/api/v1/trips/generate",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-12",
            "budget": 6_000_000,
            "num_people": 4,
            "logistics_preferences": {
                "preferred_transport_mode": "BUS",
                "preferred_departure_time": "02:17",
                "preferred_return_time": "23:00",
            },
        },
        headers=owner_h,
    )
    assert res.status_code == 201, res.text
    data = res.json()
    outbound = next(l for l in data["logistics"]["transportation"] if l["direction"] == "OUTBOUND")
    ret = next(l for l in data["logistics"]["transportation"] if l["direction"] == "RETURN")

    # MUST NOT fabricate 02:17 outbound or 17:00->00:00 return! Keeps genuine catalog times 23:00 and 14:00.
    assert "02:17" not in outbound["departure_at"]
    assert outbound["departure_at"] == "2027-03-10T23:00:00+07:00"
    assert "17:00" not in ret["departure_at"]
    assert "23:00" not in ret["departure_at"]
    assert ret["departure_at"] == "2027-03-12T14:00:00+07:00"
    assert ret["arrival_at"] == "2027-03-12T21:00:00+07:00"

    warns = " ".join(data["logistics"]["recommendations"]["transport"]["warnings"])
    assert "02:17" in warns
    assert "23:00" in warns
    assert "nhà xe" in warns.lower()

    # R02-03: Matching catalog preferences (23:00 outbound, 14:00 return) -> no mismatch warnings!
    matched = client.post(
        "/api/v1/trips/generate",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-12",
            "budget": 6_000_000,
            "num_people": 4,
            "logistics_preferences": {
                "preferred_transport_mode": "BUS",
                "preferred_departure_time": "23:00",
                "preferred_return_time": "14:00",
            },
        },
        headers=owner_h,
    )
    assert matched.status_code == 201, matched.text
    m_warns = " ".join(matched.json()["logistics"]["recommendations"]["transport"]["warnings"])
    assert "chưa có chuyến" not in m_warns.lower()


def test_r02_04_05_06_07_08_missing_timetable_frequency_only_unidirectional_crossyear_and_user_confirmed():
    """Covers R02-04 (catalog missing departure_time), R02-05 (Nha Trang discrete vs frequency-only),
    R02-06 (unidirectional route never fabricates return), R02-07 (cross-month/year), R02-08 (confirmed custom time kept)."""
    # R02-04: Primary catalog route missing departure_time -> SCHEDULE_UNAVAILABLE, NEVER hardcoded 23:00/14:00!
    missing_time_ref = {
        "routes": [
            {
                "route_id": "broken_out",
                "direction": "outbound",
                "origin_city": "TP.HCM",
                "destination_city": "Đà Lạt",
                "operator_name": "Test Bus",
                "departure_time": None,
                "duration_mins": 420,
                "price_min": 290000,
                "price_max": 350000,
            }
        ]
    }
    res_missing = recommend_roundtrip_transport(
        origin_city="TP.HCM",
        destination_city="Đà Lạt",
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        party_size=2,
        reference_data=missing_time_ref,
        bus_routes_data=[],
    )
    assert res_missing.status == "SCHEDULE_UNAVAILABLE"
    assert res_missing.transportation == []
    assert res_missing.needs_user_confirmation is True

    # R02-05a: Frequency-only secondary bus route ("05:00 – 23:30 (tần suất 30–60 phút/chuyến)") -> NEVER fabricates exact catalog times!
    freq_only_routes = [
        {
            "route_id": "bus_freq_only",
            "route_type": "intercity_bus",
            "operator_name": "Tần Suất Bus",
            "route_name": "TP.HCM ↔ Đà Lạt",
            "origin": "TP.HCM",
            "destination": "Đà Lạt",
            "departure_schedule": "05:00 – 23:30 (tần suất 30–60 phút/chuyến)",
            "duration_mins": 420,
            "price_vnd_min": 290000,
            "price_vnd_max": 350000,
        }
    ]
    res_freq = recommend_roundtrip_transport(
        origin_city="TP.HCM",
        destination_city="Đà Lạt",
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        party_size=2,
        reference_data={"routes": []},
        bus_routes_data=freq_only_routes,
    )
    assert res_freq.status == "SCHEDULE_UNAVAILABLE"
    assert res_freq.transportation == []
    assert len(res_freq.alternatives) == 1

    # R02-05b: Nha Trang ↔ Đà Lạt from real dalat_bus_routes.json uses ONLY real discrete times (07:00, 09:00, 11:00, 13:30, 16:00)
    res_nt = recommend_roundtrip_transport(
        origin_city="Nha Trang",
        destination_city="Đà Lạt",
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        party_size=2,
        reference_data={"routes": []},
    )
    assert res_nt.status == "RECOMMENDED"
    nt_out = next(l for l in res_nt.transportation if l["direction"] == "OUTBOUND")
    nt_ret = next(l for l in res_nt.transportation if l["direction"] == "RETURN")
    assert nt_out["departure_at"].endswith("T07:00:00+07:00")
    assert nt_ret["departure_at"].endswith("T13:30:00+07:00")  # Genuine discrete slot, NOT fabricated 14:00!

    # R02-06: Unidirectional route (no ↔, no reverse route) MUST NOT fabricate return leg!
    one_way_routes = [
        {
            "route_id": "bus_oneway_ct_dl",
            "route_type": "intercity_bus",
            "operator_name": "Một Chiều Bus",
            "route_name": "Cần Thơ → Đà Lạt",
            "origin": "Cần Thơ",
            "destination": "Đà Lạt",
            "departure_schedule": "08:00, 13:00",
            "duration_mins": 360,
            "price_vnd_min": 350000,
            "price_vnd_max": 400000,
        }
    ]
    res_oneway = recommend_roundtrip_transport(
        origin_city="Cần Thơ",
        destination_city="Đà Lạt",
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        party_size=2,
        reference_data={"routes": []},
        bus_routes_data=one_way_routes,
    )
    assert res_oneway.status == "RECOMMENDED"
    assert [l["direction"] for l in res_oneway.transportation] == ["OUTBOUND"]
    assert any("chiều ngược lại" in w.lower() or "chiều về" in w.lower() for w in res_oneway.warnings)

    # R02-07: Cross-month & cross-year rollover with genuine catalog times
    res_ny = recommend_roundtrip_transport(
        origin_city="TP.HCM",
        destination_city="Đà Lạt",
        start_date=date(2026, 12, 31),
        end_date=date(2027, 1, 2),
        party_size=2,
    )
    assert res_ny.status == "RECOMMENDED"
    assert res_ny.transportation[0]["departure_at"] == "2026-12-31T23:00:00+07:00"
    assert res_ny.transportation[0]["arrival_at"] == "2027-01-01T06:00:00+07:00"
    assert res_ny.transportation[1]["departure_at"] == "2027-01-02T14:00:00+07:00"

    # R02-08: User-confirmed custom transport time (e.g. 02:17) is preserved untouched!
    confirmed_custom = [
        {
            "transport_id": "u-out",
            "direction": "OUTBOUND",
            "transport_mode": "BUS",
            "departure_at": "2027-03-10T02:17:00+07:00",
            "arrival_at": "2027-03-10T09:17:00+07:00",
            "passenger_count": 2,
            "booking_status": "CONFIRMED",
        },
        {
            "transport_id": "u-ret",
            "direction": "RETURN",
            "transport_mode": "BUS",
            "departure_at": "2027-03-12T15:30:00+07:00",
            "arrival_at": "2027-03-12T22:30:00+07:00",
            "passenger_count": 2,
            "booking_status": "CONFIRMED",
        },
    ]
    res_conf = recommend_roundtrip_transport(
        origin_city="TP.HCM",
        destination_city="Đà Lạt",
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        party_size=2,
        existing_transportation=confirmed_custom,
    )
    assert res_conf.status == "USER_PROVIDED_KEPT"
    assert res_conf.transportation[0]["departure_at"] == "2027-03-10T02:17:00+07:00"
    assert res_conf.transportation[1]["departure_at"] == "2027-03-12T15:30:00+07:00"


# ==============================================================================
# R03 — CHECK-IN / CHECK-OUT TIME CONFLICT (R03-01 .. R03-08)
# ==============================================================================

def test_r03_01_02_03_04_05_06_stay_window_boundaries_unit():
    """Unit verification of evaluate_stay_window for R03-01..R03-06."""
    # R03-01: Return 05:00 -> conflict (never pushed forward to 06:00!)
    e1 = evaluate_stay_window(
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        outbound_arrival_at=datetime(2027, 3, 11, 6, 0, tzinfo=LOCAL_TZ),
        return_departure_at=datetime(2027, 3, 12, 5, 0, tzinfo=LOCAL_TZ),
    )
    assert e1.conflict_reason is not None and e1.nights == 0
    assert "logi:" not in e1.conflict_reason

    # R03-02: Return 06:00 -> conflict (checkout + 45m + 30m transfer requires < 06:00!)
    e2 = evaluate_stay_window(
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        outbound_arrival_at=datetime(2027, 3, 11, 6, 0, tzinfo=LOCAL_TZ),
        return_departure_at=datetime(2027, 3, 12, 6, 0, tzinfo=LOCAL_TZ),
    )
    assert e2.conflict_reason is not None and e2.nights == 0

    # R03-03: Normal return 14:00 (meeting 13:30) -> valid 14:00..12:00 (1 night)
    e3 = evaluate_stay_window(
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        outbound_arrival_at=datetime(2027, 3, 11, 6, 0, tzinfo=LOCAL_TZ),
        return_departure_at=datetime(2027, 3, 12, 14, 0, tzinfo=LOCAL_TZ),
        return_meeting_at=datetime(2027, 3, 12, 13, 30, tzinfo=LOCAL_TZ),
    )
    assert e3.conflict_reason is None
    assert e3.nights == 1
    assert e3.checkin_at == datetime(2027, 3, 11, 14, 0, tzinfo=LOCAL_TZ)
    assert e3.checkout_at == datetime(2027, 3, 12, 12, 0, tzinfo=LOCAL_TZ)

    # R03-04a: Arrival 23:30 on Day 1 (3-day trip) -> NEVER check-in at 23:00 before arrival!
    arr_late = datetime(2027, 3, 10, 23, 30, tzinfo=LOCAL_TZ)
    e4_3d = evaluate_stay_window(
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        outbound_arrival_at=arr_late,
        return_departure_at=datetime(2027, 3, 12, 14, 0, tzinfo=LOCAL_TZ),
    )
    assert e4_3d.conflict_reason is None
    assert e4_3d.checkin_at is not None and e4_3d.checkin_at >= arr_late + timedelta(minutes=30)
    assert e4_3d.nights == 1
    assert any("23:30" in w and "22:00" in w for w in e4_3d.warnings)

    # R03-04b: Arrival 23:30 on Day 1 (2-day trip leaving Day 2 14:00) -> conflict (no midnight check-in assumed)
    e4_2d = evaluate_stay_window(
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 11),
        outbound_arrival_at=arr_late,
        return_departure_at=datetime(2027, 3, 11, 14, 0, tzinfo=LOCAL_TZ),
    )
    assert e4_2d.conflict_reason is not None and e4_2d.nights == 0

    # R03-05: Arrival after midnight (Day 2 00:30, return Day 3 14:00) -> Day 2 14:00 check-in (1 night), warns no early check-in
    arr_midnight = datetime(2027, 3, 11, 0, 30, tzinfo=LOCAL_TZ)
    e5 = evaluate_stay_window(
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        outbound_arrival_at=arr_midnight,
        return_departure_at=datetime(2027, 3, 12, 14, 0, tzinfo=LOCAL_TZ),
    )
    assert e5.conflict_reason is None
    assert e5.checkin_at == datetime(2027, 3, 11, 14, 0, tzinfo=LOCAL_TZ)
    assert e5.nights == 1
    assert any("00:30" in w and "nhận phòng sớm" in w.lower() for w in e5.warnings)

    # R03-06: Return 07:00 with meeting 06:30 -> latest_co_end = 06:00, co_start = 05:15 < 06:00 -> conflict!
    e6 = evaluate_stay_window(
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 12),
        outbound_arrival_at=datetime(2027, 3, 11, 6, 0, tzinfo=LOCAL_TZ),
        return_departure_at=datetime(2027, 3, 12, 7, 0, tzinfo=LOCAL_TZ),
        return_meeting_at=datetime(2027, 3, 12, 6, 30, tzinfo=LOCAL_TZ),
    )
    assert e6.conflict_reason is not None and e6.nights == 0


def test_r03_01_02_04_07_08_http_api_no_logi_leak_confirmed_preserved_and_no_partial_db(client, db_session, monkeypatch):
    """End-to-end HTTP + SQLite DB tests for R03-01 (05:00 return), R03-02 (06:00 return),
    R03-04 (23:30 arrival), R03-07 (CONFIRMED booking preserved), R03-08 (no partial DB write on error)."""
    places = _seed_real_dalat_catalog(db_session)
    sightseeing = _pick_sightseeing_ids(places)
    _, owner_h = _create_user(db_session, "r03_api@example.com", "Chủ R03")
    _mock_offline(monkeypatch, sightseeing)

    trips_before = db_session.query(Trip).count()

    # R03-01 & R03-08: Return bus at 05:00 -> HTTP 422 friendly error, ZERO 'logi:' IDs, ZERO partial Trip in DB!
    for ret_hour in ("05:00", "06:00"):
        res_early = client.post(
            "/api/v1/trips/generate",
            json={
                "origin_city": "TP.HCM",
                "destination": "Đà Lạt",
                "start_date": "2027-03-10",
                "end_date": "2027-03-12",
                "budget": 6_000_000,
                "num_people": 4,
                "transportation": [
                    {
                        "transport_id": "u-out",
                        "direction": "OUTBOUND",
                        "transport_mode": "BUS",
                        "departure_at": "2027-03-10T23:00:00+07:00",
                        "arrival_at": "2027-03-11T06:00:00+07:00",
                        "passenger_count": 4,
                    },
                    {
                        "transport_id": "u-ret",
                        "direction": "RETURN",
                        "transport_mode": "BUS",
                        "departure_at": f"2027-03-12T{ret_hour}:00+07:00",
                        "arrival_at": "2027-03-12T13:00:00+07:00",
                        "passenger_count": 4,
                    },
                ],
            },
            headers=owner_h,
        )
        assert res_early.status_code == 422, res_early.text
        assert "logi:" not in res_early.text
        assert "trả phòng" in res_early.text.lower()
        assert db_session.query(Trip).count() == trips_before  # R03-08: zero partial DB write!

    # R03-04 via HTTP API: Arrival 23:30 on Day 1 (3-day trip) -> succeeds with Day 2 check-in >= arrival + 30m!
    res_late = client.post(
        "/api/v1/trips/generate",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-12",
            "budget": 6_000_000,
            "num_people": 4,
            "transportation": [
                {
                    "transport_id": "late-out",
                    "direction": "OUTBOUND",
                    "transport_mode": "BUS",
                    "departure_at": "2027-03-10T16:30:00+07:00",
                    "arrival_at": "2027-03-10T23:30:00+07:00",
                    "buffer_after_mins": 30,
                    "passenger_count": 4,
                },
                {
                    "transport_id": "norm-ret",
                    "direction": "RETURN",
                    "transport_mode": "BUS",
                    "departure_at": "2027-03-12T14:00:00+07:00",
                    "arrival_at": "2027-03-12T21:00:00+07:00",
                    "passenger_count": 4,
                },
            ],
        },
        headers=owner_h,
    )
    assert res_late.status_code == 201, res_late.text
    late_stay = res_late.json()["logistics"]["accommodations"][0]
    assert late_stay["checkin_at"] == "2027-03-11T14:00:00+07:00"
    assert late_stay["nights"] == 1

    # R03-07: CONFIRMED stay (checkout 12:00) is preserved when user tries to set conflicting return 11:30 via PUT /logistics!
    tid = res_late.json()["trip_id"]
    stay_id = late_stay["accommodation_id"]
    p_conf = client.patch(
        f"/api/v1/trips/{tid}/bookings/{stay_id}",
        json={"booking_status": "CONFIRMED", "expected_revision": res_late.json()["revision"]},
        headers=owner_h,
    )
    assert p_conf.status_code == 200
    rev_before = p_conf.json()["revision"]

    conflict_put = client.put(
        f"/api/v1/trips/{tid}/logistics",
        json={
            "expected_revision": rev_before,
            "transportation": [
                {
                    "transport_id": "late-out",
                    "direction": "OUTBOUND",
                    "transport_mode": "BUS",
                    "departure_at": "2027-03-10T16:30:00+07:00",
                    "arrival_at": "2027-03-10T23:30:00+07:00",
                    "buffer_after_mins": 30,
                    "passenger_count": 4,
                },
                {
                    "transport_id": "bad-ret",
                    "direction": "RETURN",
                    "transport_mode": "BUS",
                    "departure_at": "2027-03-12T11:30:00+07:00",
                    "arrival_at": "2027-03-12T18:30:00+07:00",
                    "passenger_count": 4,
                },
            ],
            "accommodations": [
                {
                    "accommodation_id": stay_id,
                    "place_id": late_stay["place_id"],
                    "name": late_stay["name"],
                    "checkin_at": "2027-03-11T14:00:00+07:00",
                    "checkout_at": "2027-03-12T12:00:00+07:00",
                    "guest_count": 4,
                    "room_count": 2,
                    "room_capacity": 2,
                    "booking_status": "CONFIRMED",
                }
            ],
        },
        headers=owner_h,
    )
    assert conflict_put.status_code == 422, conflict_put.text
    assert "logi:" not in conflict_put.text

    # Verify DB rolled back and CONFIRMED stay is completely intact!
    db_session.expire_all()
    check = client.get(f"/api/v1/trips/{tid}", headers=owner_h).json()
    assert check["revision"] == rev_before
    assert check["logistics"]["accommodations"][0]["booking_status"] == "CONFIRMED"
    assert check["logistics"]["accommodations"][0]["checkout_at"] == "2027-03-12T12:00:00+07:00"
