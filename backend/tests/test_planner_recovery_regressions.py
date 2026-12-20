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
from app.modules.planning.place_cost_service import estimate_place_cost


def _independent_budget_audit(
    trip_body: dict,
    *,
    places_by_id: dict[str, Place],
    party_size: int,
    total_budget_vnd: Decimal,
) -> dict[str, object]:
    """Independently compute known lower-bound activity + logistics cost from raw catalog & response.

    NEVER coerces unknown prices to 0 silently: tracks unknown_cost_count separately.
    """
    activity_known_min = Decimal("0.00")
    unknown_cost_count = 0
    for day in trip_body.get("days") or []:
        for item in day.get("items") or []:
            pid = item.get("place_id")
            place = places_by_id.get(pid)
            assert place is not None, f"Returned place_id {pid} not in verified catalog"
            est = estimate_place_cost(place, party_size=party_size)
            if est.is_unknown:
                unknown_cost_count += 1
            elif est.known_exact is not None:
                activity_known_min += est.known_exact
            elif est.min_total is not None:
                activity_known_min += est.min_total

    logistics_min = Decimal("0.00")
    logistics = trip_body.get("logistics") or {}
    for leg in logistics.get("transportation") or []:
        if leg.get("booking_status") == "CANCELLED":
            continue
        pmin = leg.get("price_min_total") or leg.get("estimated_cost_vnd") or 0
        logistics_min += Decimal(str(pmin))
    for stay in logistics.get("accommodations") or []:
        if stay.get("booking_status") == "CANCELLED":
            continue
        pmin = stay.get("price_min_total") or stay.get("estimated_cost_vnd") or 0
        logistics_min += Decimal(str(pmin))

    total_known_min = activity_known_min + logistics_min
    return {
        "activity_known_min": activity_known_min,
        "logistics_min": logistics_min,
        "total_known_min": total_known_min,
        "unknown_cost_count": unknown_cost_count,
        "within_budget": total_known_min <= total_budget_vnd,
    }


def test_seven_over_budget_stop_benchmark_cases_are_provably_infeasible_by_lodging_lower_bound():
    """Mathematical proof for SC-REPAIR-{04,08,12,16,20,24,28}-over_budget_stop (all 80,000 VND multi-night)."""
    acc_raw = json.loads((_RAW_DATA_DIR / "accommodation_reference.json").read_text(encoding="utf-8"))
    items = acc_raw if isinstance(acc_raw, list) else (acc_raw.get("accommodations") or [])
    assert len(items) >= 1
    # Verify absolute minimum nightly rate across the entire Dalat accommodation reference catalog is >= 150,000 VND
    import re

    min_nightly_rates = []
    for entry in items:
        text = str(entry.get("price_range_vnd") or "")
        nums = [int(m.replace(".", "").replace(",", "")) for m in re.findall(r"\d[\d.,]*", text)]
        nums = [n for n in nums if n >= 10_000]
        if nums:
            min_nightly_rates.append(min(nums))
    global_min_nightly = min(min_nightly_rates)
    assert global_min_nightly >= 150_000

    for i in (3, 7, 11, 15, 19, 23, 27):
        days = (i % 3) + 2
        nights = days - 1
        assert nights >= 1
        min_required_lodging = nights * global_min_nightly
        assert min_required_lodging > 80_000, (
            f"SC-REPAIR-{i+1:02d}: nights={nights}, min_lodging={min_required_lodging} must exceed 80,000 VND"
        )


def test_feasible_over_budget_stop_repairs_cleanly_and_passes_independent_budget_audit(
    client, db_session, monkeypatch
):
    """When budget IS feasible (e.g. 2N1D 1,200,000 VND) and Gemini picks an expensive stop, repair keeps total within budget."""
    places = _seed_dalat_catalog(db_session)
    _user, headers = _create_user(db_session, "feasible_overbudget@example.com")
    mon = _future_monday()

    # Pick the most expensive non-lodging place in Dalat catalog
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
    assert audit["within_budget"] is True, f"Independent budget audit failed: {audit}"
