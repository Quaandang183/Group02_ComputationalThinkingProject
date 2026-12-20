"""Reproducible 120-Scenario Offline Benchmark for TripWise Reliable Planning Pipeline.

Runs 120 varied offline scenarios against the REAL `dalat_places_cleaned.json` &
`dalat_route_clusters.json` catalog using an isolated in-memory SQLite database
and mocked offline providers (ZERO real Gemini / Maps / Weather API calls,
ZERO writes to shared Supabase PostgreSQL).

Outputs a structured JSON summary and human-readable breakdown reporting separately:
- Feasible scenarios vs genuinely infeasible scenarios
- Stage A (GEMINI), Stage B (GEMINI_REPAIRED), Stage C (LOCAL_PLANNER), Stage D (CURATED_TEMPLATE)
- Unexpected failures (target: 0)
- Invalid itineraries accepted (target: 0)
- Real Gemini API requests (target: 0)
- Extra Gemini requests during fallback (target: 0)
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import trip_routes
from app.core.config import settings
from app.core.security import create_access_token, get_password_hash
from app.database.connection import Base, get_db
from app.database.models import Place, RouteCluster, Trip, User
from app.database.seed import map_place_record
from main import app
from app.modules.planning import fallback_planner, planning_service
from app.modules.planning.feasibility_checker import _minutes, opening_hours_fit
from app.modules.planning.schedule_constraints import resolve_daily_scheduling_cutoff

RAW_DATA_DIR = BACKEND_DIR / "app" / "database" / "raw_data"
RAW_CATALOG_PATH = RAW_DATA_DIR / "dalat_places_cleaned.json"
RAW_CLUSTERS_PATH = RAW_DATA_DIR / "dalat_route_clusters.json"
_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _gemini_json_response(payload: dict | str, *, finish_reason: str = "STOP") -> httpx.Response:
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return httpx.Response(
        200,
        json={"candidates": [{"finishReason": finish_reason, "content": {"parts": [{"text": text}]}}]},
    )


def _independent_validate_http_trip(
    body: dict[str, Any],
    *,
    places_by_id: dict[str, Place],
    user_notes: str,
) -> list[str]:
    """Independent post-audit of every accepted HTTP 201 itinerary."""
    errors: list[str] = []
    start_d = date.fromisoformat(body["start_date"])
    t_only = set(body.get("transport_only_days") or ())
    cutoff_mins, _ = resolve_daily_scheduling_cutoff(user_notes)
    no_early = "không dậy quá sớm" in user_notes.lower()
    seen_non_lodging: set[str] = set()

    days = body.get("days") or []
    if not days:
        errors.append("empty_days")
        return errors

    for day in days:
        dnum = day["day_number"]
        items = day.get("items") or []
        if dnum in t_only:
            if items:
                errors.append(f"day_{dnum}_has_stops_on_transport_only")
            continue
        if not items:
            errors.append(f"day_{dnum}_empty_sightseeing_day")
            continue
        visit_d = start_d + timedelta(days=dnum - 1)
        prev_end = -1
        for it in items:
            pid = it.get("place_id")
            p = places_by_id.get(pid)
            if p is None or p.verification_status != "verified":
                errors.append(f"day_{dnum}_unverified_place:{pid}")
                continue
            sm = _minutes(it["start_time"])
            em = _minutes(it["end_time"])
            if em <= sm:
                errors.append(f"day_{dnum}_invalid_time_order:{pid}")
            if sm < prev_end:
                errors.append(f"day_{dnum}_overlapping_stops:{pid}")
            prev_end = em
            if em > cutoff_mins:
                errors.append(f"day_{dnum}_exceeds_cutoff:{pid}:{it['end_time']}")
            if no_early and sm < 8 * 60 + 30:
                errors.append(f"day_{dnum}_violates_no_early:{pid}:{it['start_time']}")
            if opening_hours_fit(p, sm, em, visit_date=visit_d) is False:
                errors.append(f"day_{dnum}_closed_hours:{pid}")
            is_lodging = any(t in (p.category or "").lower() for t in ("hotel", "homestay", "lưu trú", "villa", "resort", "hostel", "stay /"))
            if not is_lodging:
                if pid in seen_non_lodging:
                    errors.append(f"duplicate_non_lodging:{pid}")
                seen_non_lodging.add(pid)
    return errors


def _build_scenarios() -> list[dict[str, Any]]:
    scenarios: list[dict[str, Any]] = []

    # 1. Exact Browser Failures (2)
    scenarios.append({
        "id": "SC-001-CASE-A",
        "group": "feasible_local_planner",
        "expected_feasible": True,
        "provider_mode": "http_503",
        "payload": {
            "title": "CASE A - Đà Lạt 2N1Đ xe 22:00",
            "origin_city": "TP. Hồ Chí Minh",
            "destination": "Đà Lạt, Lâm Đồng",
            "start_date": "2026-12-21",
            "end_date": "2026-12-22",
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
            },
        },
    })
    scenarios.append({
        "id": "SC-002-CASE-B",
        "group": "feasible_repair_or_local",
        "expected_feasible": True,
        "provider_mode": "bad_place_id",
        "payload": {
            "title": "CASE B - Đà Lạt 3N2Đ Không dậy quá sớm",
            "origin_city": "TP. Hồ Chí Minh",
            "destination": "Đà Lạt, Lâm Đồng",
            "start_date": "2026-12-21",
            "end_date": "2026-12-23",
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
            },
        },
    })

    # 2. Stage A — Direct Gemini Valid Structured Drafts (15)
    pref_sets = [
        ["nature", "culture"],
        ["food", "cafe"],
        ["relax"],
        ["nature", "adventure"],
        ["culture", "food"],
    ]
    for i in range(15):
        days = (i % 4) + 1  # 1..4 days
        sd = date(2027, 4, 1) + timedelta(days=i)
        ed = sd + timedelta(days=days - 1)
        party = (i % 4) + 1
        scenarios.append({
            "id": f"SC-GEMINI-{i+1:02d}",
            "group": "feasible_gemini",
            "expected_feasible": True,
            "provider_mode": "valid_gemini",
            "payload": {
                "destination": "Đà Lạt",
                "start_date": sd.isoformat(),
                "end_date": ed.isoformat(),
                "num_people": party,
                "budget": party * (1_500_000 + (i % 3) * 1_000_000),
                "preferences": pref_sets[i % len(pref_sets)],
                "notes": "Nghỉ sớm" if i % 5 == 0 else "",
            },
        })

    # 3. Stage B — Recoverable Invalid Gemini Drafts (28)
    repair_modes = [
        "bad_place_id",
        "duplicate_across_days",
        "closed_tuesday",
        "over_budget_stop",
    ]
    for i in range(28):
        mode = repair_modes[i % len(repair_modes)]
        if mode == "closed_tuesday":
            # 2027-03-09 is Tuesday
            sd = date(2027, 3, 9)
            ed = sd + timedelta(days=(i % 2))
        else:
            sd = date(2027, 5, 1) + timedelta(days=i)
            ed = sd + timedelta(days=(i % 3) + 1)  # 2..4 days
        party = (i % 3) + 1
        budget = 80_000 if mode == "over_budget_stop" else party * 2_000_000
        scenarios.append({
            "id": f"SC-REPAIR-{i+1:02d}-{mode}",
            "group": "feasible_repair",
            "expected_feasible": True,
            "provider_mode": mode,
            "payload": {
                "destination": "Đà Lạt",
                "start_date": sd.isoformat(),
                "end_date": ed.isoformat(),
                "num_people": party,
                "budget": budget,
                "preferences": pref_sets[i % len(pref_sets)],
                "notes": "Không dậy quá sớm" if i % 4 == 0 else "",
            },
        })

    # 4. Stage C — Provider Outage / Unusable Output -> Local Catalog Planner (45)
    outage_modes = [
        "http_429",
        "http_503",
        "http_500",
        "timeout",
        "connect_error",
        "malformed_json",
        "empty_candidates",
        "max_tokens",
    ]
    note_variants = [
        "",
        "Không dậy quá sớm",
        "Nghỉ sớm",
        "Không đi bar và nghỉ sớm",
        "Dậy sớm đi săn mây",
        "Kết thúc ngày lúc 19:00",
        "Đi chợ đêm",
        "Nghỉ ngơi lúc 17:00 rồi ăn tối",
        "Thích không gian yên tĩnh, gần thiên nhiên",
    ]
    for i in range(45):
        mode = outage_modes[i % len(outage_modes)]
        days = (i % 5) + 1  # 1..5 days
        sd = date(2027, 6, 1) + timedelta(days=i)
        ed = sd + timedelta(days=days - 1)
        party = (i % 4) + 1
        use_bus = (i % 3 == 0) and days >= 2
        payload: dict[str, Any] = {
            "destination": "Đà Lạt, Lâm Đồng",
            "start_date": sd.isoformat(),
            "end_date": ed.isoformat(),
            "num_people": party,
            "budget": party * (2_200_000 if use_bus else 1_600_000),
            "travel_style": pref_sets[i % len(pref_sets)],
            "preferences": pref_sets[i % len(pref_sets)],
            "notes": note_variants[i % len(note_variants)],
        }
        if use_bus:
            payload["origin_city"] = "TP. Hồ Chí Minh"
            payload["logistics_preferences"] = {
                "preferred_transport_mode": "BUS",
                "preferred_departure_time": "22:00" if i % 2 == 0 else "06:00",
                "preferred_accommodation_type": "HOTEL" if i % 2 == 0 else "HOMESTAY",
                "preferred_room_count": 1 if party <= 2 else 2,
            }
        scenarios.append({
            "id": f"SC-LOCAL-{i+1:02d}-{mode}",
            "group": "feasible_local_planner",
            "expected_feasible": True,
            "provider_mode": mode,
            "payload": payload,
        })

    # 5. Stage D — Curated Template Fallback (15) (forced past Stage C to verify Stage D end-to-end)
    for i in range(15):
        days = (i % 3) + 2  # 2N1D, 3N2D, 4N3D
        sd = date(2027, 8, 1) + timedelta(days=i)
        ed = sd + timedelta(days=days - 1)
        party = (i % 3) + 1
        scenarios.append({
            "id": f"SC-TMPL-{i+1:02d}",
            "group": "feasible_template",
            "expected_feasible": True,
            "provider_mode": "http_503",
            "force_stage_d": True,
            "payload": {
                "destination": "Đà Lạt",
                "start_date": sd.isoformat(),
                "end_date": ed.isoformat(),
                "num_people": party,
                "budget": party * 2_000_000,
                "preferences": pref_sets[i % len(pref_sets)],
                "notes": "Không dậy quá sớm" if i % 3 == 0 else ("Nghỉ sớm" if i % 3 == 1 else ""),
            },
        })

    # 6. Genuinely Infeasible Scenarios (15) -> MUST return HTTP 422 with ZERO DB writes
    # 6a. Empty catalog cities (3)
    for idx, city in enumerate(["Thành Phố Ảo 1", "Đảo Không Dữ Liệu", "Vùng Trống 3"], 1):
        scenarios.append({
            "id": f"SC-INF-EMPTY-{idx:02d}",
            "group": "infeasible",
            "expected_feasible": False,
            "provider_mode": "http_503",
            "payload": {
                "destination": city,
                "start_date": "2027-09-01",
                "end_date": "2027-09-02",
                "num_people": 2,
                "budget": 3_000_000,
            },
        })
    # 6b. Insufficient catalog city ("Phú Yên" has only 1 seeded place -> 2..4 day trips impossible) (3)
    for idx, days in enumerate([2, 3, 4], 1):
        sd = date(2027, 9, 5)
        scenarios.append({
            "id": f"SC-INF-INSUFF-{idx:02d}",
            "group": "infeasible",
            "expected_feasible": False,
            "provider_mode": "http_503",
            "payload": {
                "destination": "Phú Yên",
                "start_date": sd.isoformat(),
                "end_date": (sd + timedelta(days=days - 1)).isoformat(),
                "num_people": 2,
                "budget": 3_000_000,
            },
        })
    # 6c. Impossible budget on Phú Yên (only place costs 50k/person = 100k for 2 people) (3)
    for idx, bud in enumerate([10_000, 30_000, 50_000], 1):
        scenarios.append({
            "id": f"SC-INF-BUDGET-{idx:02d}",
            "group": "infeasible",
            "expected_feasible": False,
            "provider_mode": "http_503",
            "payload": {
                "destination": "Phú Yên",
                "start_date": "2027-09-10",
                "end_date": "2027-09-10",
                "num_people": 2,
                "budget": bud,
            },
        })
    # 6d. Impossible schedules (late-only window under 22:00 cutoff / early-finish conflict / window outside opening hours) (3)
    scenarios.append({
        "id": "SC-INF-SCHED-01",
        "group": "infeasible",
        "expected_feasible": False,
        "provider_mode": "http_503",
        "payload": {
            "destination": "Đà Lạt",
            "start_date": "2027-09-12",
            "end_date": "2027-09-12",
            "num_people": 2,
            "budget": 2_000_000,
            "activity_windows": [{"day_number": 1, "start_time": "22:30", "end_time": "23:30"}],
        },
    })
    scenarios.append({
        "id": "SC-INF-SCHED-02",
        "group": "infeasible",
        "expected_feasible": False,
        "provider_mode": "http_503",
        "payload": {
            "destination": "Đà Lạt",
            "start_date": "2027-09-13",
            "end_date": "2027-09-13",
            "num_people": 2,
            "budget": 2_000_000,
            "notes": "Kết thúc ngày lúc 15:00",
            "activity_windows": [{"day_number": 1, "start_time": "16:00", "end_time": "20:00"}],
        },
    })
    scenarios.append({
        "id": "SC-INF-SCHED-03",
        "group": "infeasible",
        "expected_feasible": False,
        "provider_mode": "http_503",
        "payload": {
            "destination": "Phú Yên",
            "start_date": "2027-09-14",
            "end_date": "2027-09-14",
            "num_people": 2,
            "budget": 2_000_000,
            "activity_windows": [{"day_number": 1, "start_time": "18:00", "end_time": "21:00"}],  # Phú Yên spot closes 17:00
        },
    })
    # 6e. Invalid input dates / ultra-short bus trip (3)
    scenarios.append({
        "id": "SC-INF-INPUT-01",
        "group": "infeasible",
        "expected_feasible": False,
        "provider_mode": "http_503",
        "payload": {
            "destination": "Đà Lạt",
            "start_date": "2027-09-18",
            "end_date": "2027-09-16",
            "num_people": 2,
            "budget": 2_000_000,
        },
    })
    scenarios.append({
        "id": "SC-INF-INPUT-02",
        "group": "infeasible",
        "expected_feasible": False,
        "provider_mode": "http_503",
        "payload": {
            "origin_city": "TP. Hồ Chí Minh",
            "destination": "Đà Lạt",
            "start_date": "2027-09-20",
            "end_date": "2027-09-20",
            "num_people": 2,
            "budget": 2_000_000,
            "logistics_preferences": {"preferred_transport_mode": "BUS", "preferred_departure_time": "22:00"},
        },
    })
    scenarios.append({
        "id": "SC-INF-INPUT-03",
        "group": "infeasible",
        "expected_feasible": False,
        "provider_mode": "http_503",
        "payload": {
            "destination": "Phú Yên",
            "start_date": "2027-09-22",
            "end_date": "2027-09-22",
            "num_people": 2,
            "budget": 2_000_000,
            "notes": "Kết thúc ngày lúc 07:30",  # Phú Yên spot opens 08:00
        },
    })
    return scenarios


def run_benchmark() -> dict[str, Any]:
    t0 = time.monotonic()
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    # Seed real Dalat catalog + 1 Phú Yên spot for insufficient/closed-hours infeasible tests
    places_by_id: dict[str, Place] = {}
    with SessionLocal() as db:
        raw = json.loads(RAW_CATALOG_PATH.read_text(encoding="utf-8"))
        now = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
        for rec in raw:
            mapped = map_place_record(rec, now)
            row = Place(**{k: v for k, v in mapped.items() if hasattr(Place, k)})
            db.add(row)
            places_by_id[row.id] = row
        for cl in json.loads(RAW_CLUSTERS_PATH.read_text(encoding="utf-8")):
            db.add(RouteCluster(cluster_id=cl["cluster_id"], name=cl["name"], raw_json=cl.get("raw_json")))
        py_spot = Place(
            id="py_single_spot",
            name="Gành Đá Đĩa",
            city="Phú Yên",
            category="Thiên nhiên",
            latitude=13.352,
            longitude=109.294,
            open_time="08:00",
            close_time="17:00",
            avg_duration_mins=90,
            ticket_price=50_000,
            is_indoor=False,
            rating_score=4.7,
            verification_status="verified",
        )
        db.add(py_spot)
        places_by_id[py_spot.id] = py_spot
        db.commit()
        # Detach fresh snapshots so places_by_id can be read outside session
        db.expunge_all()

    def override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    # Disable real network & sleep, mock offline weather & routes
    orig_key = settings.GEMINI_API_KEY
    orig_fb = settings.PLANNING_FALLBACK_ENABLED
    orig_sleep = planning_service.asyncio.sleep
    orig_async_client = planning_service.httpx.AsyncClient
    orig_route = trip_routes.get_route
    orig_weather = trip_routes.get_daily_forecast
    orig_stage_c = fallback_planner.build_local_catalog_plan

    settings.GEMINI_API_KEY = "mock-offline-benchmark-key"
    settings.PLANNING_FALLBACK_ENABLED = True

    async def no_sleep(_s):
        return None

    async def fake_route(origin, dest, mode="driving"):
        return {
            "distance_km": 3.0,
            "duration_mins": 12,
            "source": "tomtom_routes",
            "verified": True,
            "traffic_status": "NORMAL",
            "traffic_delay_mins": 0,
        }

    async def fake_weather(lat, lng, start_d, end_d):
        out = []
        cur = start_d
        while cur <= end_d:
            out.append({
                "date": cur.isoformat(),
                "available": True,
                "rain_probability_percent": 15.0,
                "min_temperature_c": 15.0,
                "max_temperature_c": 24.0,
                "summary": "Ít mây",
            })
            cur += timedelta(days=1)
        return out

    planning_service.asyncio.sleep = no_sleep
    trip_routes.get_route = fake_route
    trip_routes.get_daily_forecast = fake_weather

    scenarios = _build_scenarios()
    metrics: dict[str, Any] = {
        "total_scenarios": len(scenarios),
        "feasible_scenarios": 0,
        "feasible_succeeded": 0,
        "infeasible_scenarios": 0,
        "infeasible_rejected_cleanly": 0,
        "by_source": {
            "GEMINI": 0,
            "GEMINI_REPAIRED": 0,
            "LOCAL_PLANNER": 0,
            "CURATED_TEMPLATE": 0,
        },
        "unexpected_failures": [],
        "invalid_itineraries_accepted": [],
        "extra_gemini_calls_during_fallback": 0,
        "real_gemini_requests": 0,
        "scenario_records": [],
    }

    client = TestClient(app)

    try:
        for idx, sc in enumerate(scenarios, 1):
            # Unique user per scenario so app rate limit doesn't throttle the benchmark
            with SessionLocal() as db:
                u = User(
                    email=f"bench_{idx:03d}@example.com",
                    full_name=f"Bench {idx}",
                    hashed_password=get_password_hash("Pass12345!"),
                )
                db.add(u)
                db.commit()
                token = create_access_token({"sub": u.id})
                trips_before = db.query(Trip).count()
            headers = {"Authorization": f"Bearer {token}"}

            mode = sc["provider_mode"]
            call_count = {"n": 0}

            def make_handler(cur_mode: str, sc_payload: dict[str, Any]):
                def _handler(req: httpx.Request) -> httpx.Response:
                    call_count["n"] += 1
                    body = json.loads(req.content)
                    u_payload = json.loads(body["contents"][0]["parts"][0]["text"])
                    num_days = int(u_payload["number_of_days"])
                    t_only = set(u_payload.get("transport_only_days") or ())
                    shortlist = u_payload.get("places") or []
                    non_lodg = [
                        p for p in shortlist
                        if not any(t in (p.get("category") or "").lower() for t in ("hotel", "homestay", "lưu trú", "villa", "resort", "stay /"))
                        and p.get("id") != "dalat_ffb6d08e1b"
                    ]
                    if cur_mode == "http_429":
                        return httpx.Response(429, json={"error": {"message": "429"}}, request=req)
                    if cur_mode == "http_503":
                        return httpx.Response(503, json={"error": {"message": "503"}}, request=req)
                    if cur_mode == "http_500":
                        return httpx.Response(500, json={"error": {"message": "500"}}, request=req)
                    if cur_mode == "timeout":
                        raise httpx.ReadTimeout("timeout", request=req)
                    if cur_mode == "connect_error":
                        raise httpx.ConnectError("conn", request=req)
                    if cur_mode == "malformed_json":
                        return _gemini_json_response("{broken json")
                    if cur_mode == "empty_candidates":
                        return httpx.Response(200, json={"candidates": []}, request=req)
                    if cur_mode == "max_tokens":
                        return _gemini_json_response('{"status":"draft","plan":', finish_reason="MAX_TOKENS")
                    if cur_mode == "valid_gemini":
                        # Pick 1 open non-lodging place per active day at 09:00-10:30
                        days_out = []
                        used = set()
                        sd_iso = date.fromisoformat(u_payload["start_date"])
                        for d in range(1, num_days + 1):
                            if d in t_only:
                                days_out.append({"day_number": d, "stops": []})
                                continue
                            vd = sd_iso + timedelta(days=d - 1)
                            pick = None
                            for p in non_lodg:
                                if p["id"] in used:
                                    continue
                                if opening_hours_fit(p, 9 * 60, 10 * 60 + 30, visit_date=vd) is not False:
                                    pick = p
                                    break
                            if pick is None:
                                pick = non_lodg[0]
                            used.add(pick["id"])
                            days_out.append({
                                "day_number": d,
                                "stops": [{"place_id": pick["id"], "start_time": "09:00", "end_time": "10:30", "ai_reason": "Điểm phù hợp lịch trình."}],
                            })
                        return _gemini_json_response({"status": "draft", "failure": None, "plan": {"days": days_out}})
                    if cur_mode == "bad_place_id":
                        days_out = []
                        for d in range(1, num_days + 1):
                            if d in t_only:
                                days_out.append({"day_number": d, "stops": []})
                            else:
                                days_out.append({
                                    "day_number": d,
                                    "stops": [{"place_id": f"hallucinated_id_d{d}", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Địa điểm ảo."}],
                                })
                        return _gemini_json_response({"status": "draft", "failure": None, "plan": {"days": days_out}})
                    if cur_mode == "duplicate_across_days":
                        pick = non_lodg[0]
                        days_out = [
                            {"day_number": d, "stops": [] if d in t_only else [{"place_id": pick["id"], "start_time": "09:00", "end_time": "10:00", "ai_reason": "Trùng lặp."}]}
                            for d in range(1, num_days + 1)
                        ]
                        return _gemini_json_response({"status": "draft", "failure": None, "plan": {"days": days_out}})
                    if cur_mode == "closed_tuesday":
                        days_out = [
                            {"day_number": d, "stops": [{"place_id": "dalat_ffb6d08e1b" if d == 1 else non_lodg[d % len(non_lodg)]["id"], "start_time": "09:00", "end_time": "10:30", "ai_reason": "Cà phê."}]}
                            for d in range(1, num_days + 1)
                        ]
                        return _gemini_json_response({"status": "draft", "failure": None, "plan": {"days": days_out}})
                    if cur_mode == "over_budget_stop":
                        exp = max(non_lodg, key=lambda x: float(x.get("ticket_price") or 0))
                        days_out = [
                            {"day_number": d, "stops": [{"place_id": exp["id"] if d == 1 else non_lodg[(d + 1) % len(non_lodg)]["id"], "start_time": "09:00", "end_time": "10:30", "ai_reason": "Vé cao."}]}
                            for d in range(1, num_days + 1)
                        ]
                        return _gemini_json_response({"status": "draft", "failure": None, "plan": {"days": days_out}})
                    return httpx.Response(503, json={"error": {"message": "503"}}, request=req)

                return _handler

            planning_service.httpx.AsyncClient = lambda **kw: _REAL_ASYNC_CLIENT(
                transport=httpx.MockTransport(make_handler(mode, sc["payload"])),
                **kw,
            )

            # For explicit Stage D verification scenarios, simulate Stage C returning None
            # while keeping Stage D (build_curated_template_plan -> orig_stage_c with custom_day_skeletons) active.
            if sc.get("force_stage_d"):
                def _stage_c_skip(**kw):
                    if kw.get("custom_day_skeletons") is None:
                        return None, "stage_c_skipped_for_stage_d_test"
                    return orig_stage_c(**kw)
                fallback_planner.build_local_catalog_plan = _stage_c_skip
            else:
                fallback_planner.build_local_catalog_plan = orig_stage_c

            resp = client.post("/api/v1/trips/generate", json=sc["payload"], headers=headers)
            with SessionLocal() as db:
                trips_after = db.query(Trip).count()

            expected_feasible = sc["expected_feasible"]
            max_expected_gemini_calls = 2 if mode in ("http_429", "http_503", "http_500", "timeout", "connect_error") else 1
            if call_count["n"] > max_expected_gemini_calls:
                metrics["extra_gemini_calls_during_fallback"] += call_count["n"] - max_expected_gemini_calls

            if expected_feasible:
                metrics["feasible_scenarios"] += 1
                if resp.status_code == 201:
                    body = resp.json()
                    src = body.get("generation_source") or "UNKNOWN"
                    if src in metrics["by_source"]:
                        metrics["by_source"][src] += 1
                    val_errors = _independent_validate_http_trip(
                        body,
                        places_by_id=places_by_id,
                        user_notes=sc["payload"].get("notes") or "",
                    )
                    if val_errors or (trips_after - trips_before) != 1:
                        metrics["invalid_itineraries_accepted"].append({
                            "id": sc["id"],
                            "source": src,
                            "errors": val_errors,
                            "trips_delta": trips_after - trips_before,
                        })
                    else:
                        metrics["feasible_succeeded"] += 1
                    metrics["scenario_records"].append({
                        "id": sc["id"],
                        "expected_feasible": True,
                        "status_code": resp.status_code,
                        "source": src,
                        "fallback_reason": (body.get("generation_diagnostics") or {}).get("fallback_reason_code"),
                        "gemini_calls": call_count["n"],
                        "valid": not val_errors,
                    })
                else:
                    metrics["unexpected_failures"].append({
                        "id": sc["id"],
                        "status_code": resp.status_code,
                        "detail": resp.text[:300],
                    })
                    metrics["scenario_records"].append({
                        "id": sc["id"],
                        "expected_feasible": True,
                        "status_code": resp.status_code,
                        "source": "FAILED",
                        "gemini_calls": call_count["n"],
                        "valid": False,
                    })
            else:
                metrics["infeasible_scenarios"] += 1
                if resp.status_code == 422 and trips_after == trips_before:
                    metrics["infeasible_rejected_cleanly"] += 1
                elif resp.status_code == 201:
                    metrics["invalid_itineraries_accepted"].append({
                        "id": sc["id"],
                        "source": resp.json().get("generation_source"),
                        "errors": ["infeasible_scenario_incorrectly_accepted"],
                    })
                else:
                    metrics["unexpected_failures"].append({
                        "id": sc["id"],
                        "status_code": resp.status_code,
                        "detail": resp.text[:300],
                    })
                metrics["scenario_records"].append({
                    "id": sc["id"],
                    "expected_feasible": False,
                    "status_code": resp.status_code,
                    "trips_delta": trips_after - trips_before,
                    "gemini_calls": call_count["n"],
                })
    finally:
        settings.GEMINI_API_KEY = orig_key
        settings.PLANNING_FALLBACK_ENABLED = orig_fb
        planning_service.asyncio.sleep = orig_sleep
        planning_service.httpx.AsyncClient = orig_async_client
        trip_routes.get_route = orig_route
        trip_routes.get_daily_forecast = orig_weather
        fallback_planner.build_local_catalog_plan = orig_stage_c
        app.dependency_overrides.clear()

    metrics["duration_seconds"] = round(time.monotonic() - t0, 2)
    metrics["feasible_acceptance_rate_pct"] = round(
        100.0 * metrics["feasible_succeeded"] / max(1, metrics["feasible_scenarios"]), 2
    )
    metrics["infeasible_rejection_rate_pct"] = round(
        100.0 * metrics["infeasible_rejected_cleanly"] / max(1, metrics["infeasible_scenarios"]), 2
    )
    return metrics


if __name__ == "__main__":
    out = run_benchmark()
    out_path = Path.home() / "tripwise_benchmark_results.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {k: v for k, v in out.items() if k != "scenario_records"}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
