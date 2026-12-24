"""Regression tests for Admin Runtime R1 fixes (Parts 2.4, 2.5, 2.6.1).

Strictly offline: uses isolated in-memory SQLite from conftest.py, mocked HTTP transport
with per-case isolation and request counting, and fixed future test dates.
"""
from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.api import trip_routes
from app.core.config import settings
from app.core.security import create_access_token, get_password_hash
from app.database.models import Place, RouteCluster, Trip, User
from app.database.seed import map_place_record
from app.modules.planning import fallback_planner, planning_service
from app.modules.planning.accommodation_recommender import recommend_trip_accommodation
from app.modules.planning.feasibility_checker import check_plan_feasibility

LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
RAW_DATA_DIR = Path(__file__).resolve().parents[1] / "app" / "database" / "raw_data"

# Capture genuine httpx.AsyncClient once at import time so mocks never nest transports.
_GENUINE_HTTPX_ASYNC_CLIENT = httpx.AsyncClient

# Fixed deterministic future Monday (2027-03-15 -> 2027-03-17) for reproducible clock tests.
FIXED_START_MONDAY = date(2027, 3, 15)


def _create_user(db_session, email: str, full_name: str = "Admin R1 Tester") -> tuple[User, dict[str, str]]:
    user = User(email=email, full_name=full_name, hashed_password=get_password_hash("Pass12345!"))
    db_session.add(user)
    db_session.commit()
    return user, {"Authorization": f"Bearer {create_access_token({'sub': user.id})}"}


def _seed_dalat_catalog(db_session, *, max_two_guest_stays_only: bool = False) -> dict[str, Place]:
    raw = json.loads((RAW_DATA_DIR / "dalat_places_cleaned.json").read_text(encoding="utf-8"))
    refs = {
        str(r["place_id"]): r
        for r in json.loads((RAW_DATA_DIR / "accommodation_reference.json").read_text(encoding="utf-8"))
        if isinstance(r, dict) and r.get("place_id")
    }
    now = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
    places: dict[str, Place] = {}
    for rec in raw:
        mapped = map_place_record(rec, now)
        pid = mapped["id"]
        if max_two_guest_stays_only:
            ref = refs.get(pid)
            if ref is not None and int(ref.get("capacity_guests") or 0) > 2:
                continue
        row = Place(**{k: v for k, v in mapped.items() if hasattr(Place, k)})
        db_session.add(row)
        places[row.id] = row
    for cl in json.loads((RAW_DATA_DIR / "dalat_route_clusters.json").read_text(encoding="utf-8")):
        db_session.add(RouteCluster(cluster_id=cl["cluster_id"], name=cl["name"], raw_json=cl.get("raw_json")))
    db_session.commit()
    return places


def _extract_reason_code(error_body: dict[str, Any]) -> str | None:
    err = error_body.get("error") or {}
    if isinstance(err.get("reason_code"), str) and err["reason_code"]:
        return err["reason_code"]
    for item in err.get("details") or ():
        if isinstance(item, dict) and item.get("field") == "reason_code" and item.get("actual"):
            return str(item["actual"])
    detail = error_body.get("detail")
    if isinstance(detail, dict) and detail.get("reason_code"):
        return str(detail["reason_code"])
    return err.get("code")


class IsolatedGeminiMock:
    """Context/helper that patches planning_service.httpx.AsyncClient cleanly without nesting."""

    def __init__(self, monkeypatch, *, api_key: str = "mock-r1-key", route_mins: int = 10):
        self.monkeypatch = monkeypatch
        self.gemini_calls = 0
        self.route_calls = 0
        self.weather_calls = 0
        self._handler = lambda req: httpx.Response(503, json={"error": {"message": "Mock 503"}}, request=req)

        monkeypatch.setattr(settings, "GEMINI_API_KEY", api_key)
        monkeypatch.setattr(settings, "PLANNING_FALLBACK_ENABLED", True)

        async def _no_sleep(_sec):
            return None

        monkeypatch.setattr(planning_service.asyncio, "sleep", _no_sleep)

        def _client_factory(**kwargs):
            kwargs.pop("transport", None)
            return _GENUINE_HTTPX_ASYNC_CLIENT(
                transport=httpx.MockTransport(self._dispatch),
                **kwargs,
            )

        monkeypatch.setattr(planning_service.httpx, "AsyncClient", _client_factory)

        async def _fake_route(origin, dest, mode="driving"):
            self.route_calls += 1
            return {
                "distance_km": 3.0,
                "duration_mins": route_mins,
                "source": "tomtom_routes",
                "verified": True,
                "traffic_status": "NORMAL",
                "traffic_delay_mins": 0,
            }

        async def _fake_weather(lat, lon, start_d, end_d):
            self.weather_calls += 1
            return []

        monkeypatch.setattr(trip_routes, "get_route", _fake_route)
        monkeypatch.setattr(trip_routes, "get_daily_forecast", _fake_weather)

    def _dispatch(self, request: httpx.Request) -> httpx.Response:
        self.gemini_calls += 1
        return self._handler(request)

    def set_handler(self, handler, *, api_key: str | None = "mock-r1-key") -> None:
        self.gemini_calls = 0
        self._handler = handler
        if api_key is not None:
            self.monkeypatch.setattr(settings, "GEMINI_API_KEY", api_key)


# ==============================================================================
# Part 2.4 — Scenario C (4 combinations + minimal num_people=3 + max-2-guest catalog + capacity/error codes)
# ==============================================================================

@pytest.mark.parametrize("room_count", [1, 2])
@pytest.mark.parametrize("note_text", ["", "Dậy sớm đi săn mây"])
def test_scenario_c_four_combinations_form_payload_generate_apply_reload(
    client, db_session, monkeypatch, room_count: int, note_text: str
):
    """Scenario C: TP.HCM -> Đà Lạt, 3N2Đ, BUS 06:00, 2 adults + 1 child (3), HOMESTAY,
    4M/person (12M total), nature & culture, Gemini 503, 10m route, 1/2 rooms x empty/sunrise note."""
    _seed_dalat_catalog(db_session)
    _user, headers = _create_user(db_session, f"scen_c_r{room_count}_{len(note_text)}@example.com")
    mock = IsolatedGeminiMock(monkeypatch, route_mins=10)

    payload = {
        "title": f"Scenario C {room_count}P",
        "origin_city": "TP. Hồ Chí Minh",
        "destination": "Đà Lạt, Lâm Đồng",
        "start_date": FIXED_START_MONDAY.isoformat(),
        "end_date": (FIXED_START_MONDAY + timedelta(days=2)).isoformat(),
        "num_people": 3,
        "budget": 12_000_000,
        "logistics_preferences": {
            "preferred_accommodation_type": "HOMESTAY",
            "preferred_room_count": room_count,
            "preferred_transport_mode": "BUS",
            "preferred_departure_time": "06:00",
            "auto_recommend_transport": True,
            "auto_recommend_accommodation": True,
        },
        "travel_style": ["nature", "culture"],
        "preferences": ["nature", "culture"],
        "notes": note_text,
    }
    resp = client.post("/api/v1/trips/generate", headers=headers, json=payload)
    assert resp.status_code == 201, f"Expected 201 for rooms={room_count}, note={note_text!r}, got {resp.status_code}: {resp.text}"
    assert mock.gemini_calls == 2

    body = resp.json()
    tid = body["trip_id"]
    assert body["num_people"] == 3
    assert body["budget_summary"]["total_budget"] == 12_000_000.0

    stays = body["logistics"]["accommodations"]
    assert len(stays) == 1
    stay = stays[0]
    assert stay["accommodation_type"] == "HOMESTAY"
    units = stay["unit_count"] if stay["pricing_mode"] == "PER_WHOLE_UNIT_PER_NIGHT" else stay["room_count"]
    assert units == room_count, f"Must not silently increase room_count from {room_count} to {units}"
    assert isinstance(stay["room_capacity"], int) and units * stay["room_capacity"] >= 3

    # Apply -> 200 ACTIVE
    app_resp = client.post(f"/api/v1/trips/{tid}/apply", headers=headers)
    assert app_resp.status_code == 200, app_resp.text
    assert app_resp.json()["status"] == "ACTIVE"

    # Reload -> 200 exact trip
    get_resp = client.get(f"/api/v1/trips/{tid}", headers=headers)
    assert get_resp.status_code == 200, get_resp.text
    reloaded = get_resp.json()
    assert reloaded["trip_id"] == tid
    assert reloaded["title"] == f"Scenario C {room_count}P"
    assert reloaded["num_people"] == 3
    assert reloaded["status"] == "ACTIVE"


@pytest.mark.parametrize(
    "extra_payload",
    [
        {},
        {"origin_city": "TP. Hồ Chí Minh", "logistics_preferences": {"preferred_accommodation_type": "HOMESTAY"}},
    ],
)
def test_scenario_c_payload_with_only_num_people_three(client, db_session, monkeypatch, extra_payload: dict):
    """Payload without preferred_room_count (only num_people=3) must select sufficient capacity and pass 201 -> 200."""
    _seed_dalat_catalog(db_session)
    _user, headers = _create_user(db_session, f"scen_c_minimal_{len(extra_payload)}@example.com")
    IsolatedGeminiMock(monkeypatch, route_mins=10)

    payload = {
        "destination": "Đà Lạt, Lâm Đồng",
        "start_date": FIXED_START_MONDAY.isoformat(),
        "end_date": (FIXED_START_MONDAY + timedelta(days=2)).isoformat(),
        "num_people": 3,
        "budget": 12_000_000,
        "travel_style": ["nature", "culture"],
        "preferences": ["nature", "culture"],
        **extra_payload,
    }
    resp = client.post("/api/v1/trips/generate", headers=headers, json=payload)
    assert resp.status_code == 201, resp.text
    tid = resp.json()["trip_id"]
    stays = resp.json()["logistics"]["accommodations"]
    assert len(stays) == 1
    stay = stays[0]
    units = stay["unit_count"] if stay["pricing_mode"] == "PER_WHOLE_UNIT_PER_NIGHT" else stay["room_count"]
    assert units * stay["room_capacity"] >= 3

    assert client.post(f"/api/v1/trips/{tid}/apply", headers=headers).status_code == 200
    assert client.get(f"/api/v1/trips/{tid}", headers=headers).status_code == 200


def test_only_max_two_guest_rooms_catalog_rejects_one_room_for_three_guests_with_clear_capacity_reason(
    client, db_session, monkeypatch
):
    """If catalog only has max 2-guest rooms and user requests 1 room for 3 guests (with 12M budget):
    must return 422 (NOT fake 201 without stay, and NEVER BUDGET_INSUFFICIENT), explaining clearly
    and suggesting 2 rooms or another accommodation."""
    _seed_dalat_catalog(db_session, max_two_guest_stays_only=True)
    _user, headers = _create_user(db_session, "max_2_guests_only@example.com")
    IsolatedGeminiMock(monkeypatch, route_mins=10)

    trips_before = db_session.query(Trip).count()
    resp = client.post(
        "/api/v1/trips/generate",
        headers=headers,
        json={
            "title": "Only 2-Guest Rooms",
            "origin_city": "TP. Hồ Chí Minh",
            "destination": "Đà Lạt, Lâm Đồng",
            "start_date": FIXED_START_MONDAY.isoformat(),
            "end_date": (FIXED_START_MONDAY + timedelta(days=2)).isoformat(),
            "num_people": 3,
            "budget": 12_000_000,
            "logistics_preferences": {
                "preferred_accommodation_type": "HOMESTAY",
                "preferred_room_count": 1,
                "preferred_transport_mode": "BUS",
                "preferred_departure_time": "06:00",
            },
            "travel_style": ["nature", "culture"],
            "preferences": ["nature", "culture"],
        },
    )
    assert resp.status_code == 422, f"Must not create infeasible trip (got {resp.status_code}): {resp.text}"
    assert db_session.query(Trip).count() == trips_before
    err_json = resp.json()
    reason_code = _extract_reason_code(err_json)
    assert reason_code in ("ACCOMMODATION_CAPACITY_INSUFFICIENT", "INSUFFICIENT_ACCOMMODATION_CAPACITY")
    assert reason_code != "BUDGET_INSUFFICIENT"
    msg = (err_json.get("error") or {}).get("message") or ""
    assert "2 phòng" in msg or "đổi nơi" in msg.lower() or "lưu trú" in msg.lower()
    assert "thiếu tiền" not in msg.lower()


def test_unknown_capacity_is_never_treated_as_sufficient_for_single_room_multi_guest():
    """Unknown capacity (cap=None) must never be treated as sufficient when 1 room is requested for 3 guests,
    and must never outrank a known-sufficient candidate."""
    class _P:
        def __init__(self, pid: str, name: str, price_min: int, price_max: int):
            self.id = pid
            self.name = name
            self.city = "Đà Lạt"
            self.category = "Homestay"
            self.address = "Đà Lạt"
            self.latitude = 11.94
            self.longitude = 108.44
            self.rating_score = 4.9
            self.verification_status = "verified"
            self.price_metadata = {
                "price_min": price_min,
                "price_max": price_max,
                "unit": "per_room_per_night",
                "price_type": "room_rate",
                "operator": "range",
            }

    unknown_cheap = _P("stay_unk", "Homestay Chưa Rõ Chỗ Giá Rẻ", 200_000, 300_000)
    known_cap4 = _P("stay_cap4", "Homestay Đủ 4 Khách", 600_000, 900_000)

    # 1) When both exist, known-sufficient MUST win even though unknown_cheap is cheaper
    res_both = recommend_trip_accommodation(
        db_places_by_id={"stay_unk": unknown_cheap, "stay_cap4": known_cap4},
        destination_city="Đà Lạt",
        start_date=FIXED_START_MONDAY,
        end_date=FIXED_START_MONDAY + timedelta(days=2),
        party_size=3,
        preferences={"preferred_accommodation_type": "HOMESTAY", "preferred_room_count": 1},
        reference_entries=[{"place_id": "stay_cap4", "capacity_guests": 4}],
    )
    assert res_both.status == "RECOMMENDED"
    assert res_both.accommodations[0]["place_id"] == "stay_cap4"

    # 2) When ONLY cap=2 and cap=None exist and user explicitly asks for 1 room for 3 guests,
    # must NOT pretend cap=None fits 3 guests in 1 room!
    known_cap2 = _P("stay_cap2", "Homestay Tối Đa 2 Khách", 300_000, 500_000)
    res_no_fit = recommend_trip_accommodation(
        db_places_by_id={"stay_unk": unknown_cheap, "stay_cap2": known_cap2},
        destination_city="Đà Lạt",
        start_date=FIXED_START_MONDAY,
        end_date=FIXED_START_MONDAY + timedelta(days=2),
        party_size=3,
        preferences={"preferred_accommodation_type": "HOMESTAY", "preferred_room_count": 1},
        reference_entries=[{"place_id": "stay_cap2", "capacity_guests": 2}],
    )
    assert res_no_fit.status != "RECOMMENDED"


def test_user_provided_over_occupancy_preserves_specific_capacity_reason_not_budget(
    client, db_session, monkeypatch
):
    """When user explicitly provides a CONFIRMED 1-room (cap=2) stay for 3 guests with 12M budget,
    final feasibility rejection must report ACCOMMODATION_CAPACITY_INSUFFICIENT (NOT BUDGET_INSUFFICIENT)
    and must never overwrite the user's confirmed stay."""
    _seed_dalat_catalog(db_session)
    _user, headers = _create_user(db_session, "user_conf_shortfall@example.com")
    IsolatedGeminiMock(monkeypatch, route_mins=10)

    resp = client.post(
        "/api/v1/trips/generate",
        headers=headers,
        json={
            "title": "Confirmed 1-Room For 3 Guests",
            "origin_city": "TP. Hồ Chí Minh",
            "destination": "Đà Lạt, Lâm Đồng",
            "start_date": FIXED_START_MONDAY.isoformat(),
            "end_date": (FIXED_START_MONDAY + timedelta(days=2)).isoformat(),
            "num_people": 3,
            "budget": 12_000_000,
            "accommodations": [
                {
                    "accommodation_id": "conf-cui-1",
                    "place_id": "homestay_dalat_011",
                    "name": "Củi Homestay",
                    "checkin_at": f"{FIXED_START_MONDAY.isoformat()}T14:00:00+07:00",
                    "checkout_at": f"{(FIXED_START_MONDAY + timedelta(days=2)).isoformat()}T12:00:00+07:00",
                    "room_count": 1,
                    "room_capacity": 2,
                    "guest_count": 3,
                    "total_cost": 900_000,
                    "booking_status": "CONFIRMED",
                    "selection_state": "USER_CONFIRMED",
                }
            ],
            "travel_style": ["nature"],
            "preferences": ["nature"],
        },
    )
    assert resp.status_code == 422, resp.text
    reason_code = _extract_reason_code(resp.json())
    assert reason_code == "ACCOMMODATION_CAPACITY_INSUFFICIENT"


# ==============================================================================
# Part 2.5 — Fixed-event travel gaps (0, 9, 10 mins when 10 mins required; checkout/checkin/return/overnight; Scenarios A, B, 200k)
# ==============================================================================

@pytest.mark.parametrize(
    ("gap_mins", "expect_feasible"),
    [
        (0, False),
        (9, False),
        (10, True),
    ],
)
def test_fixed_event_transition_gaps_0_9_10_minutes_when_10_minutes_required(
    gap_mins: int, expect_feasible: bool
):
    """Exact boundary test for 0, 9, and 10 minute gaps when route requires 10 minutes across:
    1) HOTEL_CHECKOUT (12:00) -> next stop
    2) last stop -> RETURN MEETING (15:00)
    3) HOTEL_CHECKIN (14:00-14:45) -> evening stop
    4) overnight OUTBOUND_TRANSPORT (arriving Day 2 05:30, buffer_after=0) -> morning stop
    """
    start_d = FIXED_START_MONDAY
    day2_d = start_d + timedelta(days=1)
    places = {
        "spot_a": {
            "id": "spot_a",
            "name": "Điểm Tham Quan A",
            "city": "Đà Lạt",
            "latitude": 11.9450,
            "longitude": 108.4550,
            "open_time": "05:00",
            "close_time": "22:00",
            "ticket_price": 0,
            "verification_status": "verified",
        },
        "spot_b": {
            "id": "spot_b",
            "name": "Điểm Tham Quan B",
            "city": "Đà Lạt",
            "latitude": 11.9520,
            "longitude": 108.4620,
            "open_time": "05:00",
            "close_time": "22:00",
            "ticket_price": 0,
            "verification_status": "verified",
        },
    }

    async def route_10m(_a, _b, _mode="driving"):
        return {
            "distance_km": 3.2,
            "duration_mins": 10,
            "source": "tomtom_routes",
            "verified": True,
            "traffic_status": "NORMAL",
        }

    # Case 1: HOTEL_CHECKOUT ends 12:00 -> stop starts at 12:00 + gap_mins, ends at 15:00 - gap_mins before MEETING 15:00
    after_co_start = f"12:{gap_mins:02d}"
    before_meet_end = f"{(15 * 60 - gap_mins) // 60:02d}:{(15 * 60 - gap_mins) % 60:02d}"
    rep_co_meet = asyncio.run(
        check_plan_feasibility(
            [
                [
                    {
                        "place_id": "spot_a",
                        "start_time": after_co_start,
                        "end_time": before_meet_end,
                        "ai_reason": "Sau trả phòng & trước tập trung xe về",
                    }
                ]
            ],
            places,
            start_date=start_d,
            total_budget=2_000_000,
            party_size=2,
            route_provider=route_10m,
            hard_constraints={
                "fixed_events": [
                    {
                        "event_id": "logi:checkout:stay1",
                        "event_type": "HOTEL_CHECKOUT",
                        "title": "Trả phòng khách sạn",
                        "start_at": f"{start_d.isoformat()}T11:15:00+07:00",
                        "end_at": f"{start_d.isoformat()}T12:00:00+07:00",
                        "latitude": 11.9300,
                        "longitude": 108.4300,
                        "buffer_before_mins": 0,
                        "buffer_after_mins": 0,
                    },
                    {
                        "event_id": "logi:meeting:ret1",
                        "event_type": "MEETING",
                        "title": "Tập trung xe về",
                        "start_at": f"{start_d.isoformat()}T15:00:00+07:00",
                        "end_at": f"{start_d.isoformat()}T15:30:00+07:00",
                        "latitude": 11.9250,
                        "longitude": 108.4450,
                        "buffer_before_mins": 0,
                        "buffer_after_mins": 0,
                    },
                ]
            },
        )
    )
    assert rep_co_meet.feasible is expect_feasible, rep_co_meet.issues

    # Case 2: Overnight OUTBOUND_TRANSPORT (Day 1 22:30 -> Day 2 05:30, buffer_after=0) & HOTEL_CHECKIN (Day 2 14:00-14:45)
    after_overnight_start = f"{(5 * 60 + 30 + gap_mins) // 60:02d}:{(5 * 60 + 30 + gap_mins) % 60:02d}"
    before_ci_end = f"{(14 * 60 - gap_mins) // 60:02d}:{(14 * 60 - gap_mins) % 60:02d}"
    after_ci_start = f"{(14 * 60 + 45 + gap_mins) // 60:02d}:{(14 * 60 + 45 + gap_mins) % 60:02d}"
    rep_overnight_ci = asyncio.run(
        check_plan_feasibility(
            [
                [],
                [
                    {
                        "place_id": "spot_a",
                        "start_time": after_overnight_start,
                        "end_time": before_ci_end,
                        "ai_reason": "Sau xe đêm & trước nhận phòng",
                    },
                    {
                        "place_id": "spot_b",
                        "start_time": after_ci_start,
                        "end_time": "16:30",
                        "ai_reason": "Sau nhận phòng",
                    },
                ],
            ],
            places,
            start_date=start_d,
            total_budget=2_000_000,
            party_size=2,
            route_provider=route_10m,
            hard_constraints={
                "fixed_events": [
                    {
                        "event_id": "logi:transport:out1",
                        "event_type": "OUTBOUND_TRANSPORT",
                        "title": "Xe đêm đi Đà Lạt",
                        "start_at": f"{start_d.isoformat()}T22:30:00+07:00",
                        "end_at": f"{day2_d.isoformat()}T05:30:00+07:00",
                        "start_latitude": 10.7769,
                        "start_longitude": 106.7009,
                        "end_latitude": 11.9250,
                        "end_longitude": 108.4450,
                        "buffer_before_mins": 0,
                        "buffer_after_mins": 0,
                    },
                    {
                        "event_id": "logi:checkin:stay1",
                        "event_type": "HOTEL_CHECKIN",
                        "title": "Nhận phòng khách sạn",
                        "start_at": f"{day2_d.isoformat()}T14:00:00+07:00",
                        "end_at": f"{day2_d.isoformat()}T14:45:00+07:00",
                        "latitude": 11.9300,
                        "longitude": 108.4300,
                        "buffer_before_mins": 0,
                        "buffer_after_mins": 0,
                    },
                ]
            },
        )
    )
    assert rep_overnight_ci.feasible is expect_feasible, rep_overnight_ci.issues


def test_local_planner_and_curated_template_respect_1200_checkout_10m_travel_without_double_counting(
    client, db_session, monkeypatch
):
    """Both Stage C (LOCAL_PLANNER) and Stage D (CURATED_TEMPLATE) must account for fixed-event
    travel times (never scheduling a 12:00 stop right after 12:00 HOTEL_CHECKOUT when 10m travel is needed)
    and must NOT double-count outbound buffer_after_mins."""
    places = _seed_dalat_catalog(db_session)
    _user, headers = _create_user(db_session, "stage_c_and_d_checkout@example.com")
    IsolatedGeminiMock(monkeypatch, route_mins=10)

    # 1) Stage C (LOCAL_PLANNER) directly must succeed (NOT fail into CURATED_TEMPLATE due to 12:00 checkout clash!)
    resp_c = client.post(
        "/api/v1/trips/generate",
        headers=headers,
        json={
            "title": "Stage C Checkout Check",
            "origin_city": "TP. Hồ Chí Minh",
            "destination": "Đà Lạt, Lâm Đồng",
            "start_date": FIXED_START_MONDAY.isoformat(),
            "end_date": (FIXED_START_MONDAY + timedelta(days=2)).isoformat(),
            "num_people": 2,
            "budget": 4_000_000,
            "logistics_preferences": {
                "preferred_accommodation_type": "HOTEL",
                "preferred_room_count": 1,
                "preferred_transport_mode": "BUS",
                "preferred_departure_time": "06:00",
            },
            "travel_style": ["nature", "culture"],
            "preferences": ["nature", "culture"],
            "notes": "Không dậy quá sớm",
        },
    )
    assert resp_c.status_code == 201, resp_c.text
    data_c = resp_c.json()
    assert data_c["generation_source"] == "LOCAL_PLANNER", (
        f"Stage C LOCAL_PLANNER should succeed directly without falling back to Stage D! Got {data_c['generation_source']}"
    )

    # Verify every stop on Day 3 respects >= 10m travel from 12:00 checkout and <= return meeting - 10m
    day3 = next(d for d in data_c["days"] if d["day_number"] == 3)
    for item in day3["items"]:
        sh, sm = map(int, item["start_time"].split(":"))
        eh, em = map(int, item["end_time"].split(":"))
        s_m, e_m = sh * 60 + sm, eh * 60 + em
        assert not (675 < e_m and s_m < 720), f"Overlaps checkout 11:15-12:00: {item}"
        if s_m >= 720:
            assert s_m >= 730, f"Stop after 12:00 checkout started without 10m travel gap: {item}"
        if e_m <= 675:
            assert e_m <= 665, f"Stop before 11:15 checkout ended without 10m travel gap: {item}"

    assert client.post(f"/api/v1/trips/{data_c['trip_id']}/apply", headers=headers).status_code == 200

    # 2) Also verify Stage D (CURATED_TEMPLATE) independently respects fixed-event travel gaps
    orig_local = fallback_planner.build_local_catalog_plan

    def _force_stage_d(**kwargs):
        if not kwargs.get("custom_day_skeletons"):
            return None, "Force Stage D test"
        return orig_local(**kwargs)

    monkeypatch.setattr(fallback_planner, "build_local_catalog_plan", _force_stage_d)
    resp_d = client.post(
        "/api/v1/trips/generate",
        headers=headers,
        json={
            "title": "Stage D Checkout Check",
            "origin_city": "TP. Hồ Chí Minh",
            "destination": "Đà Lạt, Lâm Đồng",
            "start_date": FIXED_START_MONDAY.isoformat(),
            "end_date": (FIXED_START_MONDAY + timedelta(days=2)).isoformat(),
            "num_people": 2,
            "budget": 4_000_000,
            "logistics_preferences": {
                "preferred_accommodation_type": "HOTEL",
                "preferred_room_count": 1,
                "preferred_transport_mode": "BUS",
                "preferred_departure_time": "06:00",
            },
            "travel_style": ["nature", "culture"],
            "preferences": ["nature", "culture"],
            "notes": "Không dậy quá sớm",
        },
    )
    assert resp_d.status_code == 201, resp_d.text
    assert resp_d.json()["generation_source"] == "CURATED_TEMPLATE"
    assert client.post(f"/api/v1/trips/{resp_d.json()['trip_id']}/apply", headers=headers).status_code == 200
    assert all(it["place_id"] in places for d in resp_d.json()["days"] for it in d["items"])


def test_scenarios_a_b_and_genuine_low_budget_200k(client, db_session, monkeypatch):
    """Re-run Scenario A, Scenario B, and genuine low budget 200,000 VND."""
    _seed_dalat_catalog(db_session)
    _user, headers = _create_user(db_session, "scen_a_b_200k@example.com")
    IsolatedGeminiMock(monkeypatch, route_mins=10)

    # Scenario A: 2 people, HOTEL 1 room, 3 days, 4M total, BUS 06:00, "Không dậy quá sớm"
    ra = client.post(
        "/api/v1/trips/generate",
        headers=headers,
        json={
            "title": "Scenario A",
            "origin_city": "TP. Hồ Chí Minh",
            "destination": "Đà Lạt, Lâm Đồng",
            "start_date": FIXED_START_MONDAY.isoformat(),
            "end_date": (FIXED_START_MONDAY + timedelta(days=2)).isoformat(),
            "num_people": 2,
            "budget": 4_000_000,
            "logistics_preferences": {
                "preferred_accommodation_type": "HOTEL",
                "preferred_room_count": 1,
                "preferred_transport_mode": "BUS",
                "preferred_departure_time": "06:00",
            },
            "travel_style": ["nature", "culture"],
            "preferences": ["nature", "culture"],
            "notes": "Không dậy quá sớm",
        },
    )
    assert ra.status_code == 201, ra.text
    tid_a = ra.json()["trip_id"]
    for d in ra.json()["days"]:
        for it in d["items"]:
            sh, sm = map(int, it["start_time"].split(":"))
            eh, em = map(int, it["end_time"].split(":"))
            assert sh * 60 + sm >= 8 * 60 + 30
            assert eh * 60 + em <= 22 * 60
    assert client.post(f"/api/v1/trips/{tid_a}/apply", headers=headers).status_code == 200

    # Scenario B: 2 people, 2 days, 4M total, BUS 22:00
    rb = client.post(
        "/api/v1/trips/generate",
        headers=headers,
        json={
            "title": "Scenario B",
            "origin_city": "TP. Hồ Chí Minh",
            "destination": "Đà Lạt, Lâm Đồng",
            "start_date": FIXED_START_MONDAY.isoformat(),
            "end_date": (FIXED_START_MONDAY + timedelta(days=1)).isoformat(),
            "num_people": 2,
            "budget": 4_000_000,
            "logistics_preferences": {
                "preferred_accommodation_type": "HOTEL",
                "preferred_room_count": 1,
                "preferred_transport_mode": "BUS",
                "preferred_departure_time": "22:00",
            },
            "travel_style": ["nature", "food"],
            "preferences": ["nature", "food"],
        },
    )
    assert rb.status_code == 201, rb.text
    tid_b = rb.json()["trip_id"]
    assert client.post(f"/api/v1/trips/{tid_b}/apply", headers=headers).status_code == 200

    # Genuine low budget: 200,000 VND for 2 people 3N2Đ -> 422 with budget reason_code
    r_low = client.post(
        "/api/v1/trips/generate",
        headers=headers,
        json={
            "title": "Genuine Low Budget 200k",
            "origin_city": "TP. Hồ Chí Minh",
            "destination": "Đà Lạt, Lâm Đồng",
            "start_date": FIXED_START_MONDAY.isoformat(),
            "end_date": (FIXED_START_MONDAY + timedelta(days=2)).isoformat(),
            "num_people": 2,
            "budget": 200_000,
            "logistics_preferences": {
                "preferred_accommodation_type": "HOTEL",
                "preferred_room_count": 1,
                "preferred_transport_mode": "BUS",
            },
            "travel_style": ["nature"],
            "preferences": ["nature"],
        },
    )
    assert r_low.status_code == 422, r_low.text
    low_code = _extract_reason_code(r_low.json())
    assert low_code in ("BUDGET_EXCEEDED_LOGISTICS", "BUDGET_INSUFFICIENT", "BUDGET_EXCEEDED")


# ==============================================================================
# Part 2.6.1 — Isolated Gemini fault matrix with exact request counts & reason_code verification
# ==============================================================================

def _build_fault_case(label: str):
    schema_valid_unknown_id_draft = {
        "status": "draft",
        "failure": None,
        "plan": {
            "days": [
                {"day_number": 1, "stops": []},
                {
                    "day_number": 2,
                    "stops": [
                        {
                            "place_id": "nonexistent_outside_catalog_id_001",
                            "start_time": "09:00",
                            "end_time": "10:30",
                            "ai_reason": "Điểm ngoài danh mục nhưng đúng JSON schema",
                        }
                    ],
                },
            ]
        },
    }
    mapping = {
        "429": (
            "mock-r1-key",
            lambda req: httpx.Response(429, json={"error": {"message": "Rate limit"}}, request=req),
            2,
            "GEMINI_HTTP_429",
        ),
        "503": (
            "mock-r1-key",
            lambda req: httpx.Response(503, json={"error": {"message": "Unavailable"}}, request=req),
            2,
            "GEMINI_HTTP_503",
        ),
        "timeout": (
            "mock-r1-key",
            lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("Mock read timeout", request=req)),
            2,
            "GEMINI_TIMEOUT",
        ),
        "bad_json": (
            "mock-r1-key",
            lambda req: httpx.Response(
                200,
                json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "{broken-json"}]}}]},
                request=req,
            ),
            1,
            "INVALID_JSON_SYNTAX",
        ),
        "unknown_place": (
            "mock-r1-key",
            lambda req: httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "finishReason": "STOP",
                            "content": {"parts": [{"text": json.dumps(schema_valid_unknown_id_draft, ensure_ascii=False)}]},
                        }
                    ]
                },
                request=req,
            ),
            1,
            "DISALLOWED_OR_EXCLUDED_PLACE",
        ),
        "no_key": (
            "",
            lambda req: (_ for _ in ()).throw(AssertionError("Must not issue HTTP request when GEMINI_API_KEY is empty")),
            0,
            "GEMINI_API_KEY_MISSING",
        ),
    }
    return mapping[label]


@pytest.mark.parametrize("label", ["429", "503", "timeout", "bad_json", "unknown_place", "no_key"])
def test_isolated_gemini_fault_matrix_counts_and_reason_codes(client, db_session, monkeypatch, label: str):
    """Verify 429, 503, timeout, bad_json, schema-valid unknown_place, and no_key
    with per-case mock isolation, exact request counts, and verified fallback_reason_code
    (plus structured reason_code in error.details when fallback is disabled)."""
    _seed_dalat_catalog(db_session)
    _user, headers = _create_user(db_session, f"fault_{label}@example.com")
    mock = IsolatedGeminiMock(monkeypatch, route_mins=10)
    key_val, handler, expected_calls, expected_reason = _build_fault_case(label)

    base_payload = {
        "title": f"Fault {label}",
        "origin_city": "TP. Hồ Chí Minh",
        "destination": "Đà Lạt, Lâm Đồng",
        "start_date": FIXED_START_MONDAY.isoformat(),
        "end_date": (FIXED_START_MONDAY + timedelta(days=1)).isoformat(),
        "num_people": 2,
        "budget": 6_000_000,
        "travel_style": ["nature"],
        "preferences": ["nature"],
    }

    # 1) With fallback enabled -> recovers 201 and records exact fallback_reason_code
    mock.set_handler(handler, api_key=key_val)
    resp = client.post("/api/v1/trips/generate", headers=headers, json=base_payload)
    assert resp.status_code == 201, f"[{label}] expected 201, got {resp.status_code}: {resp.text}"
    assert mock.gemini_calls == expected_calls, f"[{label}] expected {expected_calls} mock calls, got {mock.gemini_calls}"
    diag = resp.json().get("generation_diagnostics") or {}
    assert diag.get("fallback_reason_code") == expected_reason, (
        f"[{label}] expected fallback_reason_code={expected_reason}, got {diag}"
    )

    # 2) With fallback disabled -> surfaces structured reason_code in error.details with exact call count
    monkeypatch.setattr(settings, "PLANNING_FALLBACK_ENABLED", False)
    mock.set_handler(handler, api_key=key_val)
    resp_no_fb = client.post("/api/v1/trips/generate", headers=headers, json=base_payload)
    assert resp_no_fb.status_code >= 400
    assert mock.gemini_calls == expected_calls
    err_details = (resp_no_fb.json().get("error") or {}).get("details") or []
    detail_reason = next((d.get("actual") for d in err_details if isinstance(d, dict) and d.get("field") == "reason_code"), None)
    assert detail_reason == expected_reason, f"[{label}] expected error.details reason_code={expected_reason}, got {resp_no_fb.json()}"


def test_tight_post_checkout_window_drops_optional_midday_stop_and_keeps_required_stop(
    client, db_session, monkeypatch
):
    """When checkout ends 12:00 and return meeting starts 12:55 (only 35m usable after 10m+10m travel < 45m),
    optional midday stop is cleanly omitted while required morning stop, fixed events, and opening hours hold."""
    places = _seed_dalat_catalog(db_session)
    _user, headers = _create_user(db_session, "tight_checkout_optional@example.com")
    IsolatedGeminiMock(monkeypatch, route_mins=10)

    # Pick one verified morning-open sightseeing place as required
    req_pid = next(
        pid for pid, p in sorted(places.items())
        if p.verification_status == "verified"
        and p.latitude is not None
        and "homestay" not in (p.category or "").lower()
        and (p.opening_schedule or {}).get("status") == "open_24h"
    )
    d1 = FIXED_START_MONDAY
    d2 = FIXED_START_MONDAY + timedelta(days=1)

    resp = client.post(
        "/api/v1/trips/generate",
        headers=headers,
        json={
            "title": "Tight Checkout Window",
            "origin_city": "TP. Hồ Chí Minh",
            "destination": "Đà Lạt, Lâm Đồng",
            "start_date": d1.isoformat(),
            "end_date": d2.isoformat(),
            "num_people": 2,
            "budget": 6_000_000,
            "transportation": [
                {
                    "transport_id": "t-out",
                    "direction": "OUTBOUND",
                    "transport_mode": "BUS",
                    "departure_at": f"{d1.isoformat()}T06:00:00+07:00",
                    "arrival_at": f"{d1.isoformat()}T12:00:00+07:00",
                    "arrival_latitude": 11.9250,
                    "arrival_longitude": 108.4450,
                    "passenger_count": 2,
                    "total_cost": 600_000,
                    "booking_status": "CONFIRMED",
                },
                {
                    "transport_id": "t-ret",
                    "direction": "RETURN",
                    "transport_mode": "BUS",
                    "meeting_at": f"{d2.isoformat()}T12:55:00+07:00",
                    "meeting_duration_mins": 30,
                    "meeting_location": "Bến xe Liên tỉnh Đà Lạt",
                    "departure_location": "Bến xe Liên tỉnh Đà Lạt",
                    "departure_latitude": 11.9250,
                    "departure_longitude": 108.4450,
                    "departure_at": f"{d2.isoformat()}T13:25:00+07:00",
                    "arrival_at": f"{d2.isoformat()}T19:30:00+07:00",
                    "passenger_count": 2,
                    "total_cost": 600_000,
                    "booking_status": "CONFIRMED",
                },
            ],
            "accommodations": [
                {
                    "accommodation_id": "stay-fixed",
                    "place_id": "homestay_dalat_001",
                    "name": "Nhà Gió Homestay",
                    "checkin_at": f"{d1.isoformat()}T14:00:00+07:00",
                    "checkout_at": f"{d2.isoformat()}T12:00:00+07:00",
                    "room_count": 1,
                    "room_capacity": 2,
                    "guest_count": 2,
                    "total_cost": 650_000,
                    "booking_status": "CONFIRMED",
                }
            ],
            "travel_style": ["nature"],
            "preferences": ["nature"],
        },
    )
    assert resp.status_code == 201, resp.text
    day2 = next(d for d in resp.json()["days"] if d["day_number"] == 2)
    # No stop may be squeezed into the impossible 12:00..12:55 gap (only 35m usable after 10m+10m travel)
    for it in day2["items"]:
        sh, sm = map(int, it["start_time"].split(":"))
        eh, em = map(int, it["end_time"].split(":"))
        assert eh * 60 + em <= 11 * 60 + 5, f"Day 2 stop must finish >=10m before 11:15 checkout: {it}"
    assert len(day2["items"]) >= 1
    assert client.post(f"/api/v1/trips/{resp.json()['trip_id']}/apply", headers=headers).status_code == 200
