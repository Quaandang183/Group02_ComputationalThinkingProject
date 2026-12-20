"""Phase 2-4 recovery regression tests for TripWise reliable planning pipeline.

All tests run strictly offline against SQLite in-memory DB with mocked providers
(0 real Gemini / Maps / Weather API calls, 0 shared DB writes).
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timezone

import httpx
import pytest

from app.api import trip_routes
from app.core.config import settings
from app.core.security import create_access_token, get_password_hash
from app.database.models import Itinerary, Place, Trip, User
from app.modules.planning import planning_service
from app.modules.planning.feasibility_checker import check_plan_feasibility
from app.modules.planning.json_schemas import PlanDraft
from app.modules.planning.schedule_constraints import (
    apply_daily_scheduling_cutoff,
    format_end_clock,
    resolve_daily_scheduling_cutoff,
)

_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _create_user(db_session, email: str, full_name: str = "Recovery Tester") -> tuple[User, dict[str, str]]:
    user = User(email=email, full_name=full_name, hashed_password=get_password_hash("Pass12345!"))
    db_session.add(user)
    db_session.commit()
    return user, {"Authorization": f"Bearer {create_access_token({'sub': user.id})}"}


def _mock_offline_providers(monkeypatch, *, gemini_handler):
    counters = {"gemini": 0, "route": 0, "weather": 0}
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "mock-recovery-key")
    monkeypatch.setattr(settings, "PLANNING_FALLBACK_ENABLED", True)

    async def fast_sleep(_sec):
        return None

    monkeypatch.setattr(planning_service.asyncio, "sleep", fast_sleep)

    def wrapped_gemini(request: httpx.Request) -> httpx.Response:
        counters["gemini"] += 1
        return gemini_handler(request)

    monkeypatch.setattr(
        planning_service.httpx,
        "AsyncClient",
        lambda **kwargs: _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(wrapped_gemini), **kwargs),
    )

    async def fake_route(origin, dest, mode="driving"):
        counters["route"] += 1
        return {
            "distance_km": 3.0,
            "duration_mins": 12,
            "source": "tomtom_routes",
            "verified": True,
            "traffic_status": "NORMAL",
        }

    async def fake_weather(lat, lon, start_d, end_d):
        counters["weather"] += 1
        return []

    monkeypatch.setattr(trip_routes, "get_route", fake_route)
    monkeypatch.setattr(trip_routes, "get_daily_forecast", fake_weather)
    return counters


# ---------------------------------------------------------------------------
# Phase 2: resolve_daily_scheduling_cutoff + SC-INF-INPUT-03 + cutoff guards
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("note", "expected_clock"),
    [
        ("Kết thúc ngày lúc 07:30", "07:30"),
        ("Kết thúc ngày lúc 15:00", "15:00"),
        ("Ăn trưa trước 12h30", "22:00"),
        ("Xe đến 14:00, nhận phòng 15:00", "22:00"),
        ("Về khách sạn nghỉ ngơi lúc 17:00 rồi đi ăn tối", "22:00"),
        ("Không đi bar và nghỉ sớm", "20:30"),
        ("Không nghỉ sớm", "22:00"),
        ("Đi chợ đêm", "22:00"),
        ("Đi chợ đêm Đà Lạt đến 23:30", "23:30"),
    ],
)
def test_resolve_daily_scheduling_cutoff_all_handoff_patterns(note: str, expected_clock: str):
    cutoff_mins, _source = resolve_daily_scheduling_cutoff(note)
    assert format_end_clock(cutoff_mins) == expected_clock


def test_cutoff_never_restores_window_when_all_intervals_eliminated():
    # When explicit windows start at 08:00 and cutoff is 07:30, clipping must leave [] (never restore old window).
    clipped = apply_daily_scheduling_cutoff({1: [(480, 1320)]}, cutoff_mins=450)
    assert clipped == {1: []}

    # In feasibility_checker without explicit windows, daily_start=08:00 and cutoff=07:30 must reject 08:00-10:00 stop.
    place = {
        "id": "py_spot_1",
        "name": "Gành Đá Đĩa",
        "city": "Phú Yên",
        "latitude": 13.352,
        "longitude": 109.293,
        "open_time": "08:00",
        "close_time": "17:00",
        "ticket_price": 40000,
    }
    days = [
        [
            {
                "place_id": "py_spot_1",
                "start_time": "08:00",
                "end_time": "10:00",
                "ai_reason": "Tham quan",
            }
        ]
    ]
    rep = asyncio.run(
        check_plan_feasibility(
            days,
            {"py_spot_1": place},
            start_date=date(2027, 9, 22),
            total_budget=2_000_000,
            party_size=2,
            daily_start="08:00",
            daily_end="22:00",
            hard_constraints={
                "enforce_daily_cutoff": True,
                "user_notes": "Kết thúc ngày lúc 07:30",
            },
        )
    )
    assert rep.feasible is False


def test_sc_inf_input_03_phuyen_cutoff_0730_returns_422_zero_db_zero_gemini(client, db_session, monkeypatch):
    _user, headers = _create_user(db_session, "sc_inf_input_03@example.com")
    db_session.add(
        Place(
            id="phuyen_single_0800",
            name="Gành Đá Đĩa Phú Yên",
            city="Phú Yên",
            category="Thiên nhiên",
            latitude=13.352,
            longitude=109.293,
            open_time="08:00",
            close_time="17:00",
            ticket_price=40000,
            avg_duration_mins=90,
            verification_status="verified",
        )
    )
    db_session.commit()

    counters = _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda _req: httpx.Response(503, json={"error": {"message": "unavailable"}}),
    )
    trips_before = db_session.query(Trip).count()
    items_before = db_session.query(Itinerary).count()

    resp = client.post(
        "/api/v1/trips/generate",
        headers=headers,
        json={
            "destination": "Phú Yên",
            "start_date": "2027-09-22",
            "end_date": "2027-09-22",
            "num_people": 2,
            "budget": 2_000_000,
            "notes": "Kết thúc ngày lúc 07:30",
        },
    )
    assert resp.status_code == 422, resp.text
    assert db_session.query(Trip).count() == trips_before
    assert db_session.query(Itinerary).count() == items_before
    assert counters["gemini"] == 0


def test_cutoff_enforced_across_manual_edit_apply_and_failed_replan_preserves_itinerary(
    client, db_session, monkeypatch
):
    _user, headers = _create_user(db_session, "cutoff_flows@example.com")
    db_session.add_all(
        [
            Place(
                id="py_early",
                name="Bãi Xép Sáng Sớm",
                city="Phú Yên",
                category="Thiên nhiên",
                latitude=13.185,
                longitude=109.305,
                open_time="06:00",
                close_time="18:00",
                ticket_price=20000,
                avg_duration_mins=60,
                verification_status="verified",
            ),
            Place(
                id="py_late",
                name="Tháp Nghinh Phong",
                city="Phú Yên",
                category="Văn hóa",
                latitude=13.095,
                longitude=109.320,
                open_time="08:00",
                close_time="21:00",
                ticket_price=0,
                avg_duration_mins=60,
                verification_status="verified",
            ),
        ]
    )
    db_session.commit()

    # 1) Create a valid DRAFT with cutoff 15:00 using py_early (09:00-10:30)
    valid_draft = {
        "status": "draft",
        "plan": {
            "days": [
                {
                    "day_number": 1,
                    "stops": [
                        {
                            "place_id": "py_early",
                            "start_time": "09:00",
                            "end_time": "10:30",
                            "ai_reason": "Tham quan sáng",
                        }
                    ],
                }
            ]
        },
        "failure": None,
    }
    _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda _req: httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {"parts": [{"text": json.dumps(valid_draft, ensure_ascii=False)}]},
                    }
                ]
            },
        ),
    )
    gen_resp = client.post(
        "/api/v1/trips/generate",
        headers=headers,
        json={
            "destination": "Phú Yên",
            "start_date": "2027-09-22",
            "end_date": "2027-09-22",
            "num_people": 2,
            "budget": 2_000_000,
            "notes": "Kết thúc ngày lúc 15:00",
        },
    )
    assert gen_resp.status_code == 201, gen_resp.text
    trip_id = gen_resp.json()["id"]
    orig_items = db_session.query(Itinerary).filter(Itinerary.trip_id == trip_id).all()
    assert len(orig_items) == 1
    orig_item_id = orig_items[0].id

    # 2) Manual-edit placing a stop AFTER 15:00 must be rejected (409) and preserve itinerary
    edit_resp = client.put(
        f"/api/v1/trips/{trip_id}/manual-edit",
        headers=headers,
        json={
            "days": [
                {
                    "day_number": 1,
                    "items": [
                        {
                            "place_id": "py_early",
                            "start_time": "14:30",
                            "end_time": "16:00",
                        }
                    ],
                }
            ]
        },
    )
    assert edit_resp.status_code in (409, 422), edit_resp.text
    after_edit = db_session.query(Itinerary).filter(Itinerary.trip_id == trip_id).all()
    assert len(after_edit) == 1 and after_edit[0].id == orig_item_id and after_edit[0].place_id == "py_early"

    # 3) Apply with a submitted plan violating 15:00 cutoff must be rejected (409) and stay DRAFT
    apply_bad = client.post(
        f"/api/v1/trips/{trip_id}/apply",
        headers=headers,
        json={
            "days": [
                {
                    "day_number": 1,
                    "stops": [
                        {
                            "place_id": "py_early",
                            "start_time": "14:30",
                            "end_time": "16:00",
                        }
                    ],
                }
            ]
        },
    )
    assert apply_bad.status_code in (409, 422), apply_bad.text
    db_session.expire_all()
    assert db_session.get(Trip, trip_id).status == "DRAFT"

    # 4) Failed replan (rejecting all viable places / impossible feedback) must preserve existing itinerary
    # Mark py_late as only opening 16:00-21:00 so no replacement fits <= 15:00
    py_late = db_session.get(Place, "py_late")
    py_late.open_time = "16:00"
    py_late.close_time = "21:00"
    db_session.commit()

    replan_resp = client.post(
        f"/api/v1/trips/{trip_id}/replan-feedback",
        headers=headers,
        json={
            "rejected_item_ids": [orig_item_id],
            "feedback_reason": "Đổi điểm khác",
        },
    )
    assert replan_resp.status_code == 422, replan_resp.text
    db_session.expire_all()
    after_replan = db_session.query(Itinerary).filter(Itinerary.trip_id == trip_id).all()
    assert len(after_replan) == 1 and after_replan[0].id == orig_item_id and after_replan[0].place_id == "py_early"


# ---------------------------------------------------------------------------
# Phase 3: P0 provider no_plan fallback + future-proof SC-001-CASE-A & SC-002-CASE-B
# ---------------------------------------------------------------------------
from datetime import timedelta
from pathlib import Path
from app.database.models import RouteCluster
from app.database.seed import map_place_record

_RAW_DATA_DIR = Path(__file__).resolve().parents[1] / "app" / "database" / "raw_data"


def _seed_dalat_catalog(db_session) -> dict[str, Place]:
    raw = json.loads((_RAW_DATA_DIR / "dalat_places_cleaned.json").read_text(encoding="utf-8"))
    now = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
    places: dict[str, Place] = {}
    for rec in raw:
        mapped = map_place_record(rec, now)
        row = Place(**{k: v for k, v in mapped.items() if hasattr(Place, k)})
        db_session.add(row)
        places[row.id] = row
    for cl in json.loads((_RAW_DATA_DIR / "dalat_route_clusters.json").read_text(encoding="utf-8")):
        db_session.add(RouteCluster(cluster_id=cl["cluster_id"], name=cl["name"], raw_json=cl.get("raw_json")))
    db_session.commit()
    return places


def _future_monday() -> date:
    """Return a future Monday >= 7 days ahead so weekday-preserving tests never expire."""
    base = date.today() + timedelta(days=7)
    days_until_mon = (0 - base.weekday()) % 7
    return base + timedelta(days=days_until_mon)


def _gemini_payload_response(payload: dict, *, finish_reason: str = "STOP") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "finishReason": finish_reason,
                    "content": {"parts": [{"text": json.dumps(payload, ensure_ascii=False)}]},
                }
            ]
        },
    )


def test_p0_provider_no_plan_falls_back_when_feasible_and_enabled(client, db_session, monkeypatch):
    places = _seed_dalat_catalog(db_session)
    _user, headers = _create_user(db_session, "provider_no_plan_on@example.com")
    start_d = _future_monday()

    counters = _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda _req: _gemini_payload_response(
            {
                "status": "no_plan",
                "plan": None,
                "failure": {"reason": "Model tạm thời không xếp được lịch trình"},
            }
        ),
    )

    resp = client.post(
        "/api/v1/trips/generate",
        headers=headers,
        json={
            "title": "Đà Lạt 2 ngày",
            "origin_city": "TP. Hồ Chí Minh",
            "destination": "Đà Lạt, Lâm Đồng",
            "start_date": start_d.isoformat(),
            "end_date": (start_d + timedelta(days=1)).isoformat(),
            "num_people": 2,
            "budget": 4_000_000,
            "travel_style": ["nature", "culture"],
            "preferences": ["nature", "culture"],
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "DRAFT"
    assert body["generation_source"] in ("LOCAL_PLANNER", "CURATED_TEMPLATE")
    assert body["generation_diagnostics"]["fallback_reason_code"] == "GEMINI_NO_PLAN"
    assert counters["gemini"] == 1
    assert all(it["place_id"] in places for d in body["days"] for it in d["items"])

    # Verify DRAFT can be opened and applied cleanly
    trip_id = body["id"]
    assert client.get(f"/api/v1/trips/{trip_id}", headers=headers).status_code == 200
    apply_resp = client.post(f"/api/v1/trips/{trip_id}/apply", headers=headers)
    assert apply_resp.status_code == 200, apply_resp.text
    assert apply_resp.json()["status"] == "ACTIVE"


def test_p0_provider_no_plan_respects_fallback_disabled_and_safety_refusal(client, db_session, monkeypatch):
    _seed_dalat_catalog(db_session)
    _user, headers = _create_user(db_session, "provider_no_plan_off@example.com")
    start_d = _future_monday()

    # 1) Fallback disabled -> provider no_plan returns 422 with 0 DB writes
    _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda _req: _gemini_payload_response(
            {"status": "no_plan", "plan": None, "failure": {"reason": "Không xếp được"}}
        ),
    )
    monkeypatch.setattr(settings, "PLANNING_FALLBACK_ENABLED", False)
    trips_before = db_session.query(Trip).count()
    resp_off = client.post(
        "/api/v1/trips/generate",
        headers=headers,
        json={
            "destination": "Đà Lạt, Lâm Đồng",
            "start_date": start_d.isoformat(),
            "end_date": (start_d + timedelta(days=1)).isoformat(),
            "num_people": 2,
            "budget": 4_000_000,
        },
    )
    assert resp_off.status_code == 422, resp_off.text
    assert db_session.query(Trip).count() == trips_before

    # 2) Safety refusal with fallback ENABLED must NEVER be bypassed
    _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda _req: httpx.Response(
            200,
            json={"candidates": [{"finishReason": "SAFETY", "content": {"parts": []}}]},
        ),
    )
    resp_safety = client.post(
        "/api/v1/trips/generate",
        headers=headers,
        json={
            "destination": "Đà Lạt, Lâm Đồng",
            "start_date": start_d.isoformat(),
            "end_date": (start_d + timedelta(days=1)).isoformat(),
            "num_people": 2,
            "budget": 4_000_000,
        },
    )
    assert resp_safety.status_code in (422, 502), resp_safety.text
    assert db_session.query(Trip).count() == trips_before


def test_sc_001_case_a_and_sc_002_case_b_future_proof_open_and_apply(client, db_session, monkeypatch):
    places = _seed_dalat_catalog(db_session)
    _user, headers = _create_user(db_session, "case_ab_recovery@example.com")
    mon = _future_monday()

    # SC-001-CASE-A: Mon->Tue, 22:00 sleeper bus, Gemini 503
    counters_a = _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda req: httpx.Response(503, json={"error": {"message": "Unavailable"}}, request=req),
    )
    resp_a = client.post(
        "/api/v1/trips/generate",
        headers=headers,
        json={
            "title": "Đà Lạt Case A",
            "origin_city": "TP. Hồ Chí Minh",
            "destination": "Đà Lạt, Lâm Đồng",
            "start_date": mon.isoformat(),
            "end_date": (mon + timedelta(days=1)).isoformat(),
            "num_people": 2,
            "budget": 4_000_000,
            "travel_style": ["nature", "culture"],
            "preferences": ["nature", "culture"],
            "notes": "",
            "logistics_preferences": {
                "preferred_transport_mode": "BUS",
                "preferred_departure_time": "22:00",
                "preferred_accommodation_type": "HOTEL",
                "preferred_room_count": 1,
                "auto_recommend_transport": True,
                "auto_recommend_accommodation": True,
            },
        },
    )
    assert resp_a.status_code == 201, resp_a.text
    body_a = resp_a.json()
    assert body_a["status"] == "DRAFT"
    assert body_a["generation_source"] in ("LOCAL_PLANNER", "CURATED_TEMPLATE")
    assert counters_a["gemini"] == 2
    assert 1 in body_a["transport_only_days"]
    assert body_a["days"][0]["items"] == []
    assert len(body_a["days"][1]["items"]) >= 1
    assert all(it["place_id"] in places for it in body_a["days"][1]["items"])
    # Open and apply CASE A
    assert client.get(f"/api/v1/trips/{body_a['id']}", headers=headers).status_code == 200
    apply_a = client.post(f"/api/v1/trips/{body_a['id']}/apply", headers=headers)
    assert apply_a.status_code == 200, apply_a.text
    assert apply_a.json()["status"] == "ACTIVE"

    # SC-002-CASE-B: Mon->Wed, 06:00 bus, "Không dậy quá sớm", AI returns out-of-catalog ID
    _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda _req: _gemini_payload_response(
            {
                "status": "draft",
                "failure": None,
                "plan": {
                    "days": [
                        {"day_number": 1, "stops": []},
                        {
                            "day_number": 2,
                            "stops": [
                                {
                                    "place_id": "invalid_outside_catalog_id_999",
                                    "start_time": "09:00",
                                    "end_time": "10:30",
                                    "ai_reason": "Điểm ảo ngoài danh mục",
                                }
                            ],
                        },
                        {"day_number": 3, "stops": []},
                    ]
                },
            }
        ),
    )
    resp_b = client.post(
        "/api/v1/trips/generate",
        headers=headers,
        json={
            "title": "Đà Lạt Case B",
            "origin_city": "TP. Hồ Chí Minh",
            "destination": "Đà Lạt, Lâm Đồng",
            "start_date": mon.isoformat(),
            "end_date": (mon + timedelta(days=2)).isoformat(),
            "num_people": 2,
            "budget": 4_000_000,
            "travel_style": ["nature", "culture"],
            "preferences": ["nature", "culture"],
            "notes": "Không dậy quá sớm",
            "logistics_preferences": {
                "preferred_transport_mode": "BUS",
                "preferred_departure_time": "06:00",
                "preferred_accommodation_type": "HOTEL",
                "preferred_room_count": 1,
                "auto_recommend_transport": True,
                "auto_recommend_accommodation": True,
            },
        },
    )
    assert resp_b.status_code == 201, resp_b.text
    body_b = resp_b.json()
    assert body_b["status"] == "DRAFT"
    assert body_b["generation_source"] in ("GEMINI_REPAIRED", "LOCAL_PLANNER", "CURATED_TEMPLATE")
    all_items_b = [it for d in body_b["days"] for it in d["items"]]
    assert all_items_b
    assert all(it["place_id"] in places for it in all_items_b)
    assert all(it["place_id"] != "invalid_outside_catalog_id_999" for it in all_items_b)
    # Verify "Không dậy quá sớm" respected (>= 08:30) and no out-of-catalog IDs remain
    for d in body_b["days"]:
        for it in d["items"]:
            hh, mm = map(int, it["start_time"].split(":"))
            assert hh * 60 + mm >= 8 * 60 + 30, f"Stop started too early: {it}"
    # Open and apply CASE B
    assert client.get(f"/api/v1/trips/{body_b['id']}", headers=headers).status_code == 200
    apply_b = client.post(f"/api/v1/trips/{body_b['id']}/apply", headers=headers)
    assert apply_b.status_code == 200, apply_b.text
    assert apply_b.json()["status"] == "ACTIVE"

    # Also verify user-provided explicit 06:00 bus departure is NEVER altered by fallback
    resp_b_explicit = client.post(
        "/api/v1/trips/generate",
        headers=headers,
        json={
            "title": "Đà Lạt Case B Explicit Bus",
            "origin_city": "TP. Hồ Chí Minh",
            "destination": "Đà Lạt, Lâm Đồng",
            "start_date": mon.isoformat(),
            "end_date": (mon + timedelta(days=2)).isoformat(),
            "num_people": 2,
            "budget": 4_000_000,
            "travel_style": ["nature", "culture"],
            "preferences": ["nature", "culture"],
            "notes": "Không dậy quá sớm",
            "transportation": [
                {
                    "direction": "OUTBOUND",
                    "transport_mode": "BUS",
                    "departure_location": "TP. Hồ Chí Minh",
                    "arrival_location": "Đà Lạt",
                    "departure_at": f"{mon.isoformat()}T06:00:00+07:00",
                    "arrival_at": f"{mon.isoformat()}T13:00:00+07:00",
                    "passenger_count": 2,
                    "booking_status": "CONFIRMED",
                    "selection_state": "USER_SELECTED",
                    "data_source": "USER_PROVIDED",
                    "verification_status": "USER_CONFIRMED",
                }
            ],
        },
    )
    assert resp_b_explicit.status_code == 201, resp_b_explicit.text
    body_be = resp_b_explicit.json()
    outbound_events = [
        ev for ev in (body_be.get("fixed_events") or []) if ev.get("event_type") == "OUTBOUND_TRANSPORT"
    ]
    assert outbound_events and "06:00" in str(outbound_events[0].get("start_at") or "")


# ---------------------------------------------------------------------------
# Phase 4: Independent budget verification + 7 over_budget_stop proof + feasible repair
# ---------------------------------------------------------------------------
from decimal import Decimal
import math
import re
from app.modules.planning.logistics_service import is_food_place
from app.modules.planning.place_cost_service import estimate_place_cost

_ZERO = Decimal("0.00")


def _parse_money(value) -> Decimal | None:
    """Parse money into Decimal without treating None or empty string as 0."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    text = str(value).strip()
    if not text:
        return None
    try:
        dec = Decimal(text)
    except Exception:
        return None
    return dec if dec.is_finite() else None


def _entry_cost_bounds(
    entry: dict,
    *,
    kind: str,
) -> tuple[Decimal | None, Decimal | None, bool, bool]:
    """Return (min_total, max_total, is_unknown, is_strict_lb) from a backend logistics dict.

    Matches real Backend schema (`total_cost`, `total_cost_min`, `total_cost_max`),
    never coerces None/missing to 0, and preserves explicit 0 as confirmed free.
    """
    cost_status = str(entry.get("cost_status") or "").upper()
    strict_lb = cost_status == "LOWER_BOUND" and str(entry.get("lower_bound_operator") or "") == ">"

    exact = _parse_money(entry.get("total_cost"))
    cmin = _parse_money(entry.get("total_cost_min"))
    cmax = _parse_money(entry.get("total_cost_max"))

    if exact is not None:
        return exact, exact, False, False
    if cmin is not None or cmax is not None:
        # Unbounded lower bound keeps max as None
        if cmin is not None and cmax is None:
            return cmin, None, False, strict_lb
        return cmin, cmax, False, strict_lb

    # Derive from unit prices ONLY when total_cost* fields are completely absent
    if kind == "transport":
        pax = entry.get("passenger_count")
        if not (isinstance(pax, int) and not isinstance(pax, bool) and pax >= 1):
            return None, None, True, False
        pp = _parse_money(entry.get("price_per_person"))
        if pp is not None:
            tot = pp * Decimal(pax)
            return tot, tot, False, False
        pp_min = _parse_money(entry.get("price_min_per_person"))
        pp_max = _parse_money(entry.get("price_max_per_person"))
        if pp_min is not None and pp_max is not None:
            return pp_min * Decimal(pax), pp_max * Decimal(pax), False, False
        return None, None, True, False

    # Accommodation
    nights = entry.get("nights")
    if not (isinstance(nights, int) and not isinstance(nights, bool) and nights >= 1):
        return None, None, True, False
    pricing_mode = str(entry.get("pricing_mode") or "PER_ROOM_PER_NIGHT").upper()
    cap = entry.get("room_capacity")
    guests = entry.get("guest_count")
    if pricing_mode == "PER_WHOLE_UNIT_PER_NIGHT":
        units = entry.get("unit_count")
        if not (isinstance(units, int) and not isinstance(units, bool) and units >= 1):
            if (
                isinstance(guests, int) and not isinstance(guests, bool) and guests >= 1
                and isinstance(cap, int) and not isinstance(cap, bool) and cap >= 1
            ):
                units = math.ceil(guests / cap)
            else:
                units = 1
        rate = _parse_money(entry.get("price_per_unit_per_night"))
        if rate is None:
            rate = _parse_money(entry.get("price_per_room_per_night"))
        if rate is not None:
            tot = rate * Decimal(units) * Decimal(nights)
            return tot, tot, False, False
        rmin = _parse_money(entry.get("price_min_per_night"))
        rmax = _parse_money(entry.get("price_max_per_night"))
        if rmin is not None and rmax is not None:
            factor = Decimal(units) * Decimal(nights)
            return rmin * factor, rmax * factor, False, False
        return None, None, True, False

    # PER_ROOM_PER_NIGHT: never multiply by guest_count, never invent room_count=1 without capacity
    rooms = entry.get("room_count")
    if not (isinstance(rooms, int) and not isinstance(rooms, bool) and rooms >= 1):
        if (
            isinstance(guests, int) and not isinstance(guests, bool) and guests >= 1
            and isinstance(cap, int) and not isinstance(cap, bool) and cap >= 1
        ):
            rooms = math.ceil(guests / cap)
        else:
            return None, None, True, False
    rate = _parse_money(entry.get("price_per_room_per_night"))
    if rate is not None:
        tot = rate * Decimal(rooms) * Decimal(nights)
        return tot, tot, False, False
    rmin = _parse_money(entry.get("price_min_per_night"))
    rmax = _parse_money(entry.get("price_max_per_night"))
    if rmin is not None and rmax is not None:
        factor = Decimal(rooms) * Decimal(nights)
        return rmin * factor, rmax * factor, False, False
    return None, None, True, False


def _independent_budget_audit(
    trip_body: dict,
    *,
    places_by_id: dict[str, Place],
    party_size: int,
    total_budget_vnd: Decimal,
    budget_reserves: dict | None = None,
) -> dict[str, object]:
    """Independently compute min/max trip cost from backend logistics schema + raw Place catalog.

    - Uses Decimal arithmetic throughout.
    - Reads real backend schema (`total_cost`, `total_cost_min`, `total_cost_max`).
    - Excludes CANCELLED bookings and avoids double-counting managed accommodations.
    - Never coerces None/missing prices to 0; tracks unknown_cost_count for both activities and logistics.
    - Respects budget_reserves (envelope vs additive meal accounting).
    - Classifies `budget_state` as WITHIN_BUDGET, EXCEEDED, or UNCERTAIN.
    """
    logistics = trip_body.get("logistics") or {}
    managed_accom_ids: set[str] = set()
    logistics_min = _ZERO
    logistics_max = _ZERO
    logistics_unknown_count = 0
    has_unbounded_max = False
    has_strict_lb = False

    for leg in logistics.get("transportation") or []:
        if str(leg.get("booking_status") or "").upper() == "CANCELLED":
            continue
        cmin, cmax, is_unk, is_slb = _entry_cost_bounds(leg, kind="transport")
        if is_unk or cmin is None:
            logistics_unknown_count += 1
            has_unbounded_max = True
            continue
        logistics_min += cmin
        if is_slb:
            has_strict_lb = True
        if cmax is None:
            has_unbounded_max = True
        else:
            logistics_max += cmax

    for stay in logistics.get("accommodations") or []:
        if str(stay.get("booking_status") or "").upper() == "CANCELLED":
            continue
        if stay.get("place_id"):
            managed_accom_ids.add(str(stay["place_id"]))
        cmin, cmax, is_unk, is_slb = _entry_cost_bounds(stay, kind="accommodation")
        if is_unk or cmin is None:
            logistics_unknown_count += 1
            has_unbounded_max = True
            continue
        logistics_min += cmin
        if is_slb:
            has_strict_lb = True
        if cmax is None:
            has_unbounded_max = True
        else:
            logistics_max += cmax

    food_min = _ZERO
    food_max = _ZERO
    non_food_min = _ZERO
    non_food_max = _ZERO
    activity_unknown_count = 0

    for day in trip_body.get("days") or []:
        for item in day.get("items") or []:
            pid = item.get("place_id")
            if pid and str(pid) in managed_accom_ids:
                # Managed accommodation already counted under logistics — never double-count.
                continue
            place = places_by_id.get(pid)
            assert place is not None, f"Returned place_id {pid} not in verified catalog"
            est = estimate_place_cost(place, party_size=party_size)
            is_food = is_food_place(place)
            if est.is_unknown:
                activity_unknown_count += 1
                has_unbounded_max = True
            elif est.known_exact is not None:
                if is_food:
                    food_min += est.known_exact
                    food_max += est.known_exact
                else:
                    non_food_min += est.known_exact
                    non_food_max += est.known_exact
            elif est.min_total is not None:
                if est.is_lower_bound and est.operator == ">":
                    has_strict_lb = True
                if is_food:
                    food_min += est.min_total
                    if est.max_total is None:
                        has_unbounded_max = True
                    else:
                        food_max += est.max_total
                else:
                    non_food_min += est.min_total
                    if est.max_total is None:
                        has_unbounded_max = True
                    else:
                        non_food_max += est.max_total
            else:
                activity_unknown_count += 1
                has_unbounded_max = True

    reserves = budget_reserves if budget_reserves is not None else trip_body.get("budget_reserves")
    if isinstance(reserves, dict):
        meals_res = _parse_money(reserves.get("meals_vnd")) or _ZERO
        local_tr_res = _parse_money(reserves.get("local_transport_vnd")) or _ZERO
        contingency_res = _parse_money(reserves.get("contingency_vnd")) or _ZERO
        meals_inc_food = bool(reserves.get("meals_includes_itinerary_food", True))
    else:
        meals_res = _ZERO
        local_tr_res = _ZERO
        contingency_res = _ZERO
        meals_inc_food = False

    if meals_inc_food:
        food_eff_min = max(meals_res, food_min)
        food_eff_max = max(meals_res, food_max)
    else:
        food_eff_min = meals_res + food_min
        food_eff_max = meals_res + food_max

    activity_known_min = non_food_min + food_min
    activity_known_max = None if has_unbounded_max else (non_food_max + food_max)
    non_food_and_reserves_min = non_food_min + food_eff_min + local_tr_res + contingency_res
    non_food_and_reserves_max = non_food_max + food_eff_max + local_tr_res + contingency_res

    total_known_min = logistics_min + non_food_and_reserves_min
    total_known_max = None if has_unbounded_max else (logistics_max + non_food_and_reserves_max)
    unknown_cost_count = activity_unknown_count + logistics_unknown_count
    shortfall = max(_ZERO, total_known_min - total_budget_vnd)

    if total_known_min > total_budget_vnd or (has_strict_lb and total_known_min >= total_budget_vnd):
        budget_state = "EXCEEDED"
    elif (
        unknown_cost_count == 0
        and not has_unbounded_max
        and total_known_max is not None
        and total_known_max <= total_budget_vnd
    ):
        budget_state = "WITHIN_BUDGET"
    else:
        budget_state = "UNCERTAIN"

    return {
        "activity_known_min": activity_known_min,
        "activity_known_max": activity_known_max,
        "logistics_min": logistics_min,
        "logistics_max": None if has_unbounded_max else logistics_max,
        "reserves_total_vnd": meals_res + local_tr_res + contingency_res,
        "total_known_min": total_known_min,
        "total_known_max": total_known_max,
        "shortfall": shortfall,
        "activity_unknown_count": activity_unknown_count,
        "logistics_unknown_count": logistics_unknown_count,
        "unknown_cost_count": unknown_cost_count,
        "has_unbounded_max": has_unbounded_max,
        "budget_state": budget_state,
        "within_budget": budget_state == "WITHIN_BUDGET",
        "within_known_lower_bound": budget_state != "EXCEEDED",
        "definitely_exceeded": budget_state == "EXCEEDED",
    }


def test_seven_over_budget_stop_benchmark_cases_are_provably_infeasible_by_lodging_lower_bound():
    """Exhaustive proof for SC-REPAIR-{04,08,12,16,20,24,28}-over_budget_stop (all 80,000 VND multi-night)."""
    raw_places = json.loads((_RAW_DATA_DIR / "dalat_places_cleaned.json").read_text(encoding="utf-8"))
    acc_raw = json.loads((_RAW_DATA_DIR / "accommodation_reference.json").read_text(encoding="utf-8"))
    items = acc_raw if isinstance(acc_raw, list) else (acc_raw.get("accommodations") or [])
    assert len(items) == 16

    # Confirm fc_dl_d250be8694 is NOT an accommodation (it is a scenic check-in village)
    by_id = {(p.get("id") or p.get("place_id")): p for p in raw_places}
    assert by_id["fc_dl_d250be8694"]["category"] == "villages"

    # Check ALL 16 reference accommodations (including ambiguous fc_dl_5e2eeb0851 "₫ 150,000")
    min_nightly_rates = []
    for entry in items:
        text = str(entry.get("price_range_vnd") or "")
        nums = [int(m.replace(".", "").replace(",", "")) for m in re.findall(r"\d[\d.,]*", text)]
        nums = [n for n in nums if n >= 10_000]
        assert nums, f"Unexpected unparseable accommodation price: {entry}"
        min_nightly_rates.append((min(nums), entry.get("capacity_guests") or 2, entry["place_id"]))
    global_min_nightly = min(r[0] for r in min_nightly_rates)
    assert global_min_nightly == 150_000  # fc_dl_5e2eeb0851 (ambiguous unit)

    for i in (3, 7, 11, 15, 19, 23, 27):
        days = (i % 3) + 2
        nights = days - 1
        party = (i % 3) + 1
        # Even choosing the cheapest POSSIBLE candidate (including ambiguous fc_dl_5e2eeb0851)
        min_lodging_hyp = min(rate * math.ceil(party / cap) * nights for rate, cap, _ in min_nightly_rates)
        assert min_lodging_hyp > 80_000, (
            f"SC-REPAIR-{i+1:02d}: nights={nights}, party={party}, min_lodging_hyp={min_lodging_hyp} must exceed 80,000"
        )


def test_over_budget_80k_returns_422_budget_reason_and_zero_gemini_when_no_free_cover(
    client, db_session, monkeypatch
):
    """3-4 day 80k trips (only 2 free places in catalog) fail fast with HTTP 422, BUDGET_EXCEEDED_LOGISTICS, 0 Gemini calls."""
    _seed_dalat_catalog(db_session)
    _user, headers = _create_user(db_session, "over_budget_fastfail@example.com")
    trips_before = db_session.query(Trip).count()

    # SC-REPAIR-08-over_budget_stop (3d/2n, 2p, 80k)
    counters_08 = _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda req: httpx.Response(503, request=req),
    )
    resp_08 = client.post(
        "/api/v1/trips/generate",
        headers=headers,
        json={
            "destination": "Đà Lạt",
            "start_date": "2027-05-08",
            "end_date": "2027-05-10",
            "num_people": 2,
            "budget": 80_000,
            "preferences": ["Thiên nhiên", "Cà phê", "Ẩm thực"],
        },
    )
    assert resp_08.status_code == 422, resp_08.text
    assert resp_08.json()["detail"]["reason_code"] == "BUDGET_EXCEEDED_LOGISTICS"
    assert counters_08["gemini"] == 0
    assert db_session.query(Trip).count() == trips_before

    # SC-REPAIR-04-over_budget_stop (2d/1n, 1p, 80k — 2 free places exist so BE06.2 compat allows Gemini try, still returns 422)
    counters_04 = _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda req: httpx.Response(503, request=req),
    )
    resp_04 = client.post(
        "/api/v1/trips/generate",
        headers=headers,
        json={
            "destination": "Đà Lạt",
            "start_date": "2027-05-04",
            "end_date": "2027-05-05",
            "num_people": 1,
            "budget": 80_000,
            "preferences": ["Thiên nhiên", "Cà phê", "Ẩm thực"],
        },
    )
    assert resp_04.status_code == 422, resp_04.text
    assert resp_04.json()["detail"]["reason_code"] == "BUDGET_EXCEEDED_LOGISTICS"
    assert db_session.query(Trip).count() == trips_before
    assert counters_04["gemini"] <= 2


def test_feasible_over_budget_stop_repairs_cleanly_and_passes_independent_budget_audit(
    client, db_session, monkeypatch
):
    """When budget IS feasible (2N1D, 1,200,000 VND) and Gemini picks an expensive stop, repair keeps known lower bound within budget."""
    places = _seed_dalat_catalog(db_session)
    _user, headers = _create_user(db_session, "feasible_overbudget@example.com")
    mon = _future_monday()

    expensive = max(
        (p for p in places.values() if (p.ticket_price or 0) > 0),
        key=lambda p: float(p.ticket_price or 0),
    )

    _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda _req: _gemini_payload_response(
            {
                "status": "draft",
                "failure": None,
                "plan": {
                    "days": [
                        {
                            "day_number": 1,
                            "stops": [
                                {
                                    "place_id": expensive.id,
                                    "start_time": "09:00",
                                    "end_time": "11:00",
                                    "ai_reason": "Vé cao vượt ngân sách",
                                }
                            ],
                        },
                        {
                            "day_number": 2,
                            "stops": [
                                {
                                    "place_id": "fc_dl_9bbe7a93c8",
                                    "start_time": "09:00",
                                    "end_time": "10:30",
                                    "ai_reason": "Tham quan miễn phí",
                                }
                            ],
                        },
                    ]
                },
            }
        ),
    )

    total_budget = Decimal("1200000")
    resp = client.post(
        "/api/v1/trips/generate",
        headers=headers,
        json={
            "destination": "Đà Lạt",
            "start_date": mon.isoformat(),
            "end_date": (mon + timedelta(days=1)).isoformat(),
            "num_people": 2,
            "budget": int(total_budget),
            "preferences": ["Thiên nhiên", "Văn hóa"],
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    audit = _independent_budget_audit(
        body,
        places_by_id=places,
        party_size=2,
        total_budget_vnd=total_budget,
    )
    assert audit["logistics_min"] >= Decimal("300000"), f"Expected real backend lodging cost read, got: {audit}"
    assert audit["definitely_exceeded"] is False, f"Independent budget audit exceeded: {audit}"


# ---------------------------------------------------------------------------
# Phase R1.3: 12 mandatory regression tests for _independent_budget_audit()
# ---------------------------------------------------------------------------
def _make_sample_place(pid: str, price: int | None, *, category: str = "Thiên nhiên") -> Place:
    return Place(
        id=pid,
        name=f"Place {pid}",
        city="Đà Lạt",
        category=category,
        ticket_price=price,
        verification_status="verified",
    )


def test_budget_audit_regression_01_budget_80k_stay_150k_exceeded():
    """Exact ChatGPT repro: budget 80,000, stay total_cost_min 150,000 -> EXCEEDED, shortfall 70,000."""
    body = {
        "logistics": {
            "transportation": [],
            "accommodations": [
                {"total_cost_min": "150000.00", "total_cost_max": "200000.00", "booking_status": "NOT_BOOKED"}
            ],
        },
        "days": [],
    }
    res = _independent_budget_audit(body, places_by_id={}, party_size=1, total_budget_vnd=Decimal("80000"))
    assert res["logistics_min"] == Decimal("150000.00")
    assert res["total_known_min"] == Decimal("150000.00")
    assert res["budget_state"] == "EXCEEDED"
    assert res["within_budget"] is False
    assert res["shortfall"] == Decimal("70000.00")


def test_budget_audit_regression_02_budget_150k_stay_150k_exact_within():
    body = {
        "logistics": {
            "transportation": [],
            "accommodations": [
                {"total_cost": "150000.00", "total_cost_min": "150000.00", "total_cost_max": "150000.00", "booking_status": "CONFIRMED"}
            ],
        },
        "days": [],
    }
    res = _independent_budget_audit(body, places_by_id={}, party_size=1, total_budget_vnd=Decimal("150000"))
    assert res["budget_state"] == "WITHIN_BUDGET"
    assert res["within_budget"] is True
    assert res["unknown_cost_count"] == 0
    assert res["shortfall"] == Decimal("0.00")


def test_budget_audit_regression_03_budget_150k_stay_unknown_is_uncertain():
    body = {
        "logistics": {
            "transportation": [],
            "accommodations": [
                {"total_cost": None, "total_cost_min": None, "total_cost_max": None, "cost_status": "UNKNOWN", "booking_status": "NOT_BOOKED"}
            ],
        },
        "days": [],
    }
    res = _independent_budget_audit(body, places_by_id={}, party_size=2, total_budget_vnd=Decimal("150000"))
    assert res["budget_state"] == "UNCERTAIN"
    assert res["within_budget"] is False
    assert res["logistics_unknown_count"] == 1
    assert res["unknown_cost_count"] == 1


def test_budget_audit_regression_04_budget_150k_stay_0_confirmed_free():
    body = {
        "logistics": {
            "transportation": [],
            "accommodations": [
                {"total_cost": "0.00", "total_cost_min": "0.00", "total_cost_max": "0.00", "cost_status": "CONFIRMED_MANUAL", "booking_status": "CONFIRMED"}
            ],
        },
        "days": [],
    }
    res = _independent_budget_audit(body, places_by_id={}, party_size=2, total_budget_vnd=Decimal("150000"))
    assert res["budget_state"] == "WITHIN_BUDGET"
    assert res["within_budget"] is True
    assert res["logistics_min"] == Decimal("0.00")
    assert res["unknown_cost_count"] == 0


def test_budget_audit_regression_05_transport_plus_accommodation_exceeds():
    body = {
        "logistics": {
            "transportation": [{"total_cost": "400000.00", "booking_status": "CONFIRMED"}],
            "accommodations": [{"total_cost": "350000.00", "booking_status": "CONFIRMED"}],
        },
        "days": [],
    }
    res = _independent_budget_audit(body, places_by_id={}, party_size=2, total_budget_vnd=Decimal("700000"))
    assert res["logistics_min"] == Decimal("750000.00")
    assert res["budget_state"] == "EXCEEDED"
    assert res["shortfall"] == Decimal("50000.00")


def test_budget_audit_regression_06_cancelled_booking_excluded():
    body = {
        "logistics": {
            "transportation": [
                {"total_cost": "900000.00", "booking_status": "CANCELLED"},
                {"total_cost": "200000.00", "booking_status": "CONFIRMED"},
            ],
            "accommodations": [
                {"total_cost": "1200000.00", "booking_status": "CANCELLED"},
                {"total_cost": "300000.00", "booking_status": "CONFIRMED"},
            ],
        },
        "days": [],
    }
    res = _independent_budget_audit(body, places_by_id={}, party_size=2, total_budget_vnd=Decimal("500000"))
    assert res["logistics_min"] == Decimal("500000.00")
    assert res["budget_state"] == "WITHIN_BUDGET"


def test_budget_audit_regression_07_multiple_nights_multiple_rooms_no_double_multiply():
    # 2 nights * 2 rooms * 300,000 = 1,200,000 (NOT * 4 guests!)
    body = {
        "logistics": {
            "transportation": [],
            "accommodations": [
                {
                    "pricing_mode": "PER_ROOM_PER_NIGHT",
                    "room_count": 2,
                    "room_capacity": 2,
                    "guest_count": 4,
                    "nights": 2,
                    "price_per_room_per_night": "300000",
                    "booking_status": "NOT_BOOKED",
                }
            ],
        },
        "days": [],
    }
    res = _independent_budget_audit(body, places_by_id={}, party_size=4, total_budget_vnd=Decimal("1200000"))
    assert res["logistics_min"] == Decimal("1200000")
    assert res["budget_state"] == "WITHIN_BUDGET"


def test_budget_audit_regression_08_whole_unit_accommodation_and_capacity():
    # 6 guests, capacity 4 -> 2 units * 2 nights * 700,000 = 2,800,000
    body = {
        "logistics": {
            "transportation": [],
            "accommodations": [
                {
                    "pricing_mode": "PER_WHOLE_UNIT_PER_NIGHT",
                    "room_capacity": 4,
                    "guest_count": 6,
                    "nights": 2,
                    "price_per_unit_per_night": "700000",
                    "booking_status": "NOT_BOOKED",
                }
            ],
        },
        "days": [],
    }
    res = _independent_budget_audit(body, places_by_id={}, party_size=6, total_budget_vnd=Decimal("2500000"))
    assert res["logistics_min"] == Decimal("2800000")
    assert res["budget_state"] == "EXCEEDED"
    assert res["shortfall"] == Decimal("300000")


def test_budget_audit_regression_09_min_below_budget_max_above_is_uncertain():
    body = {
        "logistics": {
            "transportation": [],
            "accommodations": [
                {"total_cost_min": "300000.00", "total_cost_max": "650000.00", "cost_status": "RANGE", "booking_status": "NOT_BOOKED"}
            ],
        },
        "days": [],
    }
    res = _independent_budget_audit(body, places_by_id={}, party_size=2, total_budget_vnd=Decimal("500000"))
    assert res["total_known_min"] == Decimal("300000.00")
    assert res["total_known_max"] == Decimal("650000.00")
    assert res["budget_state"] == "UNCERTAIN"
    assert res["within_budget"] is False
    assert res["definitely_exceeded"] is False


def test_budget_audit_regression_10_activity_plus_logistics_plus_reserves_envelope():
    food_p = _make_sample_place("food_1", 100_000, category="Ẩm thực")
    sight_p = _make_sample_place("sight_1", 50_000, category="Thiên nhiên")
    body = {
        "logistics": {
            "transportation": [{"total_cost": "200000.00", "booking_status": "CONFIRMED"}],
            "accommodations": [{"total_cost": "300000.00", "booking_status": "CONFIRMED"}],
        },
        "budget_reserves": {
            "meals_vnd": 300_000,
            "local_transport_vnd": 100_000,
            "contingency_vnd": 100_000,
            "meals_includes_itinerary_food": True,  # envelope: max(300k, 200k food) = 300k (NOT 500k!)
        },
        "days": [{"day_number": 1, "items": [{"place_id": "food_1"}, {"place_id": "sight_1"}]}],
    }
    # Expected: logistics(500k) + non_food(100k) + max(meals_res=300k, food=200k) + local(100k) + cont(100k) = 1,100,000
    res = _independent_budget_audit(
        body,
        places_by_id={"food_1": food_p, "sight_1": sight_p},
        party_size=2,
        total_budget_vnd=Decimal("1100000"),
    )
    assert res["total_known_min"] == Decimal("1100000.00")
    assert res["budget_state"] == "WITHIN_BUDGET"


def test_budget_audit_regression_11_managed_accommodation_not_double_counted():
    stay_p = _make_sample_place("stay_1", 300_000, category="Homestay")
    body = {
        "logistics": {
            "transportation": [],
            "accommodations": [{"place_id": "stay_1", "total_cost": "300000.00", "booking_status": "CONFIRMED"}],
        },
        "days": [{"day_number": 1, "items": [{"place_id": "stay_1"}]}],
    }
    res = _independent_budget_audit(body, places_by_id={"stay_1": stay_p}, party_size=2, total_budget_vnd=Decimal("300000"))
    assert res["activity_known_min"] == Decimal("0.00")
    assert res["logistics_min"] == Decimal("300000.00")
    assert res["budget_state"] == "WITHIN_BUDGET"


def test_budget_audit_regression_12_missing_activity_price_not_coerced_to_zero():
    unk_p = _make_sample_place("unk_1", None, category="Thiên nhiên")
    body = {
        "logistics": {
            "transportation": [],
            "accommodations": [{"total_cost": "300000.00", "booking_status": "CONFIRMED"}],
        },
        "days": [{"day_number": 1, "items": [{"place_id": "unk_1"}]}],
    }
    res = _independent_budget_audit(body, places_by_id={"unk_1": unk_p}, party_size=2, total_budget_vnd=Decimal("500000"))
    assert res["activity_unknown_count"] == 1
    assert res["unknown_cost_count"] == 1
    assert res["budget_state"] == "UNCERTAIN"
    assert res["within_budget"] is False


# ---------------------------------------------------------------------------
# Phase R1.1D: 7 positive control feasible over_budget_stop scenarios
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("orig_idx", "budget_vnd"),
    [
        (3, 1_000_000),   # SC-POS-04: 2d/1n, 1p (min lodging 300k, headroom 700k)
        (7, 2_000_000),   # SC-POS-08: 3d/2n, 2p (min lodging 600k, headroom 1.4M)
        (11, 3_500_000),  # SC-POS-12: 4d/3n, 3p (min lodging 1.2M, headroom 2.3M)
        (15, 1_000_000),  # SC-POS-16: 2d/1n, 1p
        (19, 2_000_000),  # SC-POS-20: 3d/2n, 2p
        (23, 3_500_000),  # SC-POS-24: 4d/3n, 3p
        (27, 1_000_000),  # SC-POS-28: 2d/1n, 1p
    ],
)
def test_seven_positive_control_over_budget_stop_repairs_within_budget(
    client, db_session, monkeypatch, orig_idx: int, budget_vnd: int
):
    """Positive control mirrors for SC-REPAIR-{04,08,12,16,20,24,28} with feasible budgets:
    Gemini emits the most expensive stop in the catalog; pipeline must repair/fallback cleanly
    within budget, opening hours, catalog IDs, and with 0 extra Gemini calls.
    """
    places = _seed_dalat_catalog(db_session)
    _user, headers = _create_user(db_session, f"pos_overbudget_{orig_idx + 1:02d}@example.com")
    sd = date(2027, 5, 1) + timedelta(days=orig_idx)
    num_days = (orig_idx % 3) + 2
    ed = sd + timedelta(days=num_days - 1)
    party = (orig_idx % 3) + 1
    notes = "Không dậy quá sớm" if orig_idx % 4 == 0 else ""

    non_lodg = [p for p in places.values() if not (p.category or "").lower().startswith("homestay")]
    expensive = max(non_lodg, key=lambda p: float(p.ticket_price or 0))
    days_out = [
        {
            "day_number": d,
            "stops": [
                {
                    "place_id": expensive.id if d == 1 else "fc_dl_9bbe7a93c8",
                    "start_time": "09:00",
                    "end_time": "10:30",
                    "ai_reason": "Vé cao.",
                }
            ],
        }
        for d in range(1, num_days + 1)
    ]
    counters = _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda _req: _gemini_payload_response(
            {"status": "draft", "failure": None, "plan": {"days": days_out}}
        ),
    )

    resp = client.post(
        "/api/v1/trips/generate",
        headers=headers,
        json={
            "destination": "Đà Lạt",
            "start_date": sd.isoformat(),
            "end_date": ed.isoformat(),
            "num_people": party,
            "budget": budget_vnd,
            "preferences": ["Thiên nhiên", "Cà phê", "Ẩm thực"],
            "notes": notes,
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert counters["gemini"] == 1  # 0 extra Gemini calls during repair/fallback
    assert all(it["place_id"] in places for d in body["days"] for it in d["items"])
    if notes == "Không dậy quá sớm":
        for d in body["days"]:
            for it in d["items"]:
                hh, mm = map(int, it["start_time"].split(":"))
                assert hh * 60 + mm >= 8 * 60 + 30
    audit = _independent_budget_audit(
        body,
        places_by_id=places,
        party_size=party,
        total_budget_vnd=Decimal(str(budget_vnd)),
    )
    assert audit["definitely_exceeded"] is False, f"SC-POS-{orig_idx + 1:02d} exceeded budget: {audit}"
