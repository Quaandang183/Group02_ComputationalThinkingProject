"""Offline deterministic regression suite for the 4-stage Hybrid Reliable Planning Pipeline.

Covers:
- Exact browser failure reproductions (CASE A: Gemini unavailable 2N1D overnight bus; CASE B: DISALLOWED_OR_EXCLUDED_PLACE 3N2D "Không dậy quá sớm")
- Stage A primary hardening (dynamic place_id enum in responseJsonSchema, stripped accommodation place_id bait, safety refusal non-bypass)
- Stage B deterministic local repair (unknown IDs, excluded places, duplicate stops, closed attractions, fixed-event conflicts, over-budget stops, stale AI description removal)
- Stage C deterministic catalog-based local planner (429/503/timeout/malformed JSON/empty candidates, post-check-in evening, default 22:00 cutoff, early-rest, sunrise, overnight bus, 2-day trip, deterministic tie-breaking, unknown prices)
- Stage D curated adaptable templates (curated_templates.json dynamic resolution & validation)
- Unified validation, zero duplicate DB writes, zero extra Gemini calls during fallback, replan failure preservation, and explicit 422 on genuine infeasibility.

Zero real Gemini / Maps / Weather API calls and zero shared database writes.
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import HTTPException

from app.api import trip_routes
from app.core.config import settings
from app.core.security import create_access_token, get_password_hash
from app.database.models import Expense, Itinerary, Place, RouteCluster, Trip, User
from app.database.seed import map_place_record
from app.modules.planning import fallback_planner, planning_service
from app.modules.planning.feasibility_checker import _minutes, opening_hours_fit
from app.modules.planning.prompts import planning_response_schema

RAW_DATA_DIR = Path(__file__).resolve().parents[1] / "app" / "database" / "raw_data"
RAW_CATALOG_PATH = RAW_DATA_DIR / "dalat_places_cleaned.json"
RAW_CLUSTERS_PATH = RAW_DATA_DIR / "dalat_route_clusters.json"
_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _create_user(db_session, email: str, full_name: str = "Tester") -> tuple[User, dict[str, str]]:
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
    clusters = json.loads(RAW_CLUSTERS_PATH.read_text(encoding="utf-8"))
    for cl in clusters:
        db_session.add(
            RouteCluster(
                cluster_id=cl["cluster_id"],
                name=cl["name"],
                raw_json=cl.get("raw_json"),
            )
        )
    db_session.commit()
    return places


def _gemini_json_response(payload: dict | str, *, finish_reason: str = "STOP") -> httpx.Response:
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "finishReason": finish_reason,
                    "content": {"parts": [{"text": text}]},
                }
            ]
        },
    )


def _mock_offline_providers(
    monkeypatch,
    *,
    gemini_handler,
    route_duration_mins: int = 12,
    route_verified: bool = True,
    rain_pct: float = 15.0,
) -> dict[str, int]:
    counters = {"gemini": 0, "route": 0, "weather": 0}
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "mock-reliable-key")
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
            "distance_km": 3.2,
            "duration_mins": route_duration_mins,
            "source": "tomtom_routes" if route_verified else "estimate",
            "verified": route_verified,
            "traffic_status": "NORMAL" if route_verified else "UNKNOWN",
            "traffic_delay_mins": 0 if route_verified else None,
        }

    async def fake_weather(lat, lng, start_d, end_d):
        counters["weather"] += 1
        out = []
        cur = start_d
        while cur <= end_d:
            out.append({
                "date": cur.isoformat(),
                "available": True,
                "rain_probability_percent": rain_pct,
                "min_temperature_c": 15.0,
                "max_temperature_c": 24.0,
                "summary": "Ít mây",
            })
            cur += timedelta(days=1)
        return out

    monkeypatch.setattr(trip_routes, "get_route", fake_route)
    monkeypatch.setattr(trip_routes, "get_daily_forecast", fake_weather)
    return counters


def _case_a_payload() -> dict[str, Any]:
    """Exact Frontend request contract for CASE A (21-22/12/2026, 22:00 sleeper bus, hotel 1 room, 2 adults, 4M VND)."""
    return {
        "title": "Đà Lạt cuối năm",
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
            "auto_recommend_transport": True,
            "auto_recommend_accommodation": True,
        },
    }


def _case_b_payload() -> dict[str, Any]:
    """Exact Frontend request contract for CASE B (21-23/12/2026, 06:00 sleeper bus, hotel 1 room, 2 adults, 4M VND, 'Không dậy quá sớm')."""
    return {
        "title": "Đà Lạt 3 ngày",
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
            "auto_recommend_transport": True,
            "auto_recommend_accommodation": True,
        },
    }


# ===========================================================================
# 1. Exact Browser Failure Reproductions (CASE A & CASE B)
# ===========================================================================
def test_case_a_exact_browser_gemini_unavailable_recovers_cleanly(client, db_session, monkeypatch):
    """CASE A: 21-22/12/2026 22:00 sleeper bus, hotel 1 room, 2A/0C, 4M VND when Gemini returns 503."""
    places = _seed_real_dalat_catalog(db_session)
    _, headers = _create_user(db_session, "case_a@example.com")

    counters = _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda req: httpx.Response(503, json={"error": {"message": "Service Unavailable"}}, request=req),
    )

    resp = client.post("/api/v1/trips/generate", json=_case_a_payload(), headers=headers)
    assert resp.status_code == 201, resp.text
    body = resp.json()

    assert body["status"] == "DRAFT"
    assert body["generation_source"] in ("LOCAL_PLANNER", "CURATED_TEMPLATE")
    diag = body["generation_diagnostics"]
    assert diag["generation_source"] == body["generation_source"]
    assert diag["fallback_reason_code"] == "GEMINI_HTTP_503"
    assert diag["validation_outcome"] == "VALID"
    assert diag["fallback_notice_vi"]
    # Bounded Gemini attempts (2 max for 503), ZERO extra Gemini calls during fallback
    assert counters["gemini"] == 2
    assert diag["provider_attempts"] == 2

    # Day 1 is overnight transport-only (0 stops); Day 2 has valid verified stops <= 22:00
    assert len(body["days"]) == 2
    assert 1 in body["transport_only_days"]
    assert body["days"][0]["items"] == []
    assert len(body["days"][1]["items"]) >= 1
    for item in body["days"][1]["items"]:
        assert item["place_id"] in places
        assert _minutes(item["end_time"]) <= 22 * 60

    # Zero duplicate trips persisted
    assert db_session.query(Trip).count() == 1
    assert db_session.query(Expense).count() == 0


def test_case_b_exact_browser_disallowed_place_recovers_and_respects_no_early_morning(client, db_session, monkeypatch):
    """CASE B: 21-23/12/2026 06:00 bus, hotel 1 room, 2A/0C, 4M VND, 'Không dậy quá sớm' when Gemini hallucinates place_id."""
    places = _seed_real_dalat_catalog(db_session)
    _, headers = _create_user(db_session, "case_b@example.com")

    def bad_place_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        # Verify Stage A dynamic enum was actually injected into responseJsonSchema!
        schema = body["generationConfig"]["responseJsonSchema"]
        enum_vals = schema["$defs"]["DraftStop"]["properties"]["place_id"].get("enum")
        assert isinstance(enum_vals, list) and len(enum_vals) >= 1
        # Simulate provider ignoring enum and emitting disallowed accommodation / hallucinated place IDs
        return _gemini_json_response({
            "status": "draft",
            "failure": None,
            "plan": {
                "days": [
                    {
                        "day_number": 1,
                        "stops": [],
                    },
                    {
                        "day_number": 2,
                        "stops": [
                            {"place_id": "fake_hallucinated_cloud_999", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Điểm ảo buổi sáng."},
                            {"place_id": "hotel_not_in_shortlist", "start_time": "15:15", "end_time": "16:30", "ai_reason": "Ở khách sạn ảo XYZ."},
                        ],
                    },
                    {
                        "day_number": 3,
                        "stops": [
                            {"place_id": "another_fake_place_777", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Điểm ảo ngày 3."}
                        ],
                    },
                ]
            },
        })

    counters = _mock_offline_providers(monkeypatch, gemini_handler=bad_place_handler)
    resp = client.post("/api/v1/trips/generate", json=_case_b_payload(), headers=headers)
    assert resp.status_code == 201, resp.text
    body = resp.json()

    assert body["status"] == "DRAFT"
    assert body["generation_source"] in ("GEMINI_REPAIRED", "LOCAL_PLANNER", "CURATED_TEMPLATE")
    diag = body["generation_diagnostics"]
    assert diag["fallback_reason_code"] == "DISALLOWED_OR_EXCLUDED_PLACE"
    assert diag["validation_outcome"] == "VALID"
    # Only 1 Gemini attempt — ZERO extra Gemini calls during repair/fallback
    assert counters["gemini"] == 1

    # Day 1 is TRANSPORT_ONLY (overnight bus catalog), Days 2-3 have valid verified stops >= 08:30 ("Không dậy quá sớm")
    assert len(body["days"]) == 3
    assert 1 in body["transport_only_days"]
    assert body["days"][0]["items"] == []
    seen_sightseeing: set[str] = set()
    for day in body["days"][1:]:
        assert len(day["items"]) >= 1, f"Day {day['day_number']} should not be empty"
        for item in day["items"]:
            assert item["place_id"] in places
            assert "khách sạn ảo" not in (item.get("ai_reason") or "").lower()
            assert "địa điểm ảo" not in (item.get("ai_reason") or "").lower()
            assert _minutes(item["start_time"]) >= 8 * 60 + 30, f"Violated 'Không dậy quá sớm': {item}"
            assert _minutes(item["end_time"]) <= 22 * 60
            assert item["place_id"] not in seen_sightseeing
            seen_sightseeing.add(item["place_id"])

    # Day 2 has afternoon/evening stops AFTER 14:45 hotel check-in
    day2_after_checkin = [it for it in body["days"][1]["items"] if _minutes(it["start_time"]) >= 14 * 60 + 45]
    assert len(day2_after_checkin) >= 1
    assert db_session.query(Trip).count() == 1


# ===========================================================================
# 2. Stage A Hardening & Safety Non-Bypass
# ===========================================================================
def test_stage_a_schema_enum_and_logistics_bait_removal():
    schema_small = planning_response_schema(allowed_place_ids={"p_b", "p_a", "p_c"})
    assert schema_small["$defs"]["DraftStop"]["properties"]["place_id"]["enum"] == ["p_a", "p_b", "p_c"]

    schema_large = planning_response_schema(allowed_place_ids={f"p_{i}" for i in range(65)})
    assert "enum" not in schema_large["$defs"]["DraftStop"]["properties"]["place_id"]

    sanitized = planning_service._sanitize_logistics_summary({
        "accommodations": [
            {"name": "Hotel Dalat", "place_id": "dalat_hotel_not_shortlisted", "check_in": "14:00", "rooms": 1}
        ],
        "transportation": [{"direction": "OUTBOUND", "mode": "BUS", "depart_at": "2026-12-21T06:00:00+07:00"}],
    })
    assert "place_id" not in sanitized["accommodations"][0]
    assert sanitized["accommodations"][0]["name"] == "Hotel Dalat"


def test_safety_refusal_never_bypassed_into_fallback(client, db_session, monkeypatch):
    _seed_real_dalat_catalog(db_session)
    _, headers = _create_user(db_session, "safety@example.com")

    counters = _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda req: _gemini_json_response("", finish_reason="SAFETY"),
    )
    resp = client.post("/api/v1/trips/generate", json=_case_a_payload(), headers=headers)
    assert resp.status_code == 502, resp.text
    assert counters["gemini"] == 1
    assert db_session.query(Trip).count() == 0


# ===========================================================================
# 3. All Eligible Provider Failures (429, 503, Timeout, Malformed JSON, Empty, Truncated)
# ===========================================================================
@pytest.mark.parametrize(
    "mode,expected_code",
    [
        ("http_429", "GEMINI_HTTP_429"),
        ("http_503", "GEMINI_HTTP_503"),
        ("timeout", "GEMINI_TIMEOUT"),
        ("connect_error", "GEMINI_TRANSPORT_ERROR"),
        ("malformed_json", "INVALID_JSON_SYNTAX"),
        ("empty_candidates", "GEMINI_NO_CANDIDATES"),
        ("max_tokens", "GEMINI_UNFINISHED_DRAFT"),
    ],
)
def test_provider_failure_modes_trigger_automatic_fallback_without_extra_gemini_calls(
    client, db_session, monkeypatch, mode, expected_code
):
    _seed_real_dalat_catalog(db_session)
    _, headers = _create_user(db_session, f"fail_{mode}@example.com")

    def handler(req: httpx.Request) -> httpx.Response:
        if mode == "http_429":
            return httpx.Response(429, json={"error": {"message": "RESOURCE_EXHAUSTED"}}, request=req)
        if mode == "http_503":
            return httpx.Response(503, json={"error": {"message": "UNAVAILABLE"}}, request=req)
        if mode == "timeout":
            raise httpx.ReadTimeout("mock timeout", request=req)
        if mode == "connect_error":
            raise httpx.ConnectError("mock conn err", request=req)
        if mode == "malformed_json":
            return _gemini_json_response("{not valid json")
        if mode == "empty_candidates":
            return httpx.Response(200, json={"candidates": []}, request=req)
        return _gemini_json_response('{"status": "draft", "plan":', finish_reason="MAX_TOKENS")

    counters = _mock_offline_providers(monkeypatch, gemini_handler=handler)
    payload = {
        "destination": "Đà Lạt",
        "start_date": "2027-03-10",
        "end_date": "2027-03-11",
        "budget": 3_000_000,
        "num_people": 2,
        "preferences": ["nature", "culture"],
    }
    resp = client.post("/api/v1/trips/generate", json=payload, headers=headers)
    assert resp.status_code == 201, f"mode={mode}: {resp.text}"
    body = resp.json()
    assert body["generation_source"] in ("LOCAL_PLANNER", "CURATED_TEMPLATE")
    assert body["generation_diagnostics"]["fallback_reason_code"] == expected_code
    assert body["generation_diagnostics"]["validation_outcome"] == "VALID"
    assert counters["gemini"] <= 2
    assert db_session.query(Trip).count() == 1


# ===========================================================================
# 4. Stage B Local Repair: Duplicate, Closed, Fixed-Event Conflict, Excluded, Over-Budget
# ===========================================================================
def test_stage_b_repairs_duplicate_closed_and_overbudget_stops(client, db_session, monkeypatch):
    places = _seed_real_dalat_catalog(db_session)
    _, headers = _create_user(db_session, "repair_suite@example.com")

    # 1) Duplicate shortlisted stop across days -> Stage B preserves day 1 valid stop and replaces day 2 duplicate
    picked_dup_id: list[str] = []

    def dup_shortlisted_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        u_payload = json.loads(body["contents"][0]["parts"][0]["text"])
        chosen = next(
            p for p in u_payload["places"]
            if p["id"] != "dalat_ffb6d08e1b"
            and (p.get("open_time") or "08:00") <= "09:00"
            and (p.get("close_time") or "18:00") >= "10:00"
            and not any(t in (p.get("category") or "").lower() for t in ("hotel", "homestay", "lưu trú", "villa", "resort"))
        )
        picked_dup_id.append(chosen["id"])
        return _gemini_json_response({
            "status": "draft",
            "failure": None,
            "plan": {
                "days": [
                    {"day_number": 1, "stops": [{"place_id": chosen["id"], "start_time": "09:00", "end_time": "10:00", "ai_reason": "Giữ nguyên điểm hợp lệ."}]},
                    {"day_number": 2, "stops": [{"place_id": chosen["id"], "start_time": "09:00", "end_time": "10:00", "ai_reason": "Trùng ngày 1."}]},
                ]
            },
        })

    counters = _mock_offline_providers(monkeypatch, gemini_handler=dup_shortlisted_handler)
    res_dup = client.post(
        "/api/v1/trips/generate",
        json={"destination": "Đà Lạt", "start_date": "2027-03-10", "end_date": "2027-03-11", "budget": 3_000_000, "num_people": 2},
        headers=headers,
    )
    assert res_dup.status_code == 201, res_dup.text
    b_dup = res_dup.json()
    assert b_dup["generation_source"] == "GEMINI_REPAIRED"
    assert b_dup["generation_diagnostics"]["fallback_reason_code"] == "DUPLICATE_PLACE_ACROSS_DAYS"
    assert counters["gemini"] == 1
    d1_ids = [i["place_id"] for i in b_dup["days"][0]["items"]]
    d2_ids = [i["place_id"] for i in b_dup["days"][1]["items"]]
    assert picked_dup_id[0] in d1_ids
    assert picked_dup_id[0] not in d2_ids

    # 2) Closed Tuesday attraction (dalat_ffb6d08e1b closed on Tuesday 2027-03-09) -> Stage B replaces with open place
    _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda req: _gemini_json_response({
            "status": "draft",
            "failure": None,
            "plan": {
                "days": [
                    {"day_number": 1, "stops": [{"place_id": "dalat_ffb6d08e1b", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Đóng cửa thứ Ba."}]},
                ]
            },
        }),
    )
    res_closed = client.post(
        "/api/v1/trips/generate",
        json={"destination": "Đà Lạt", "start_date": "2027-03-09", "end_date": "2027-03-09", "budget": 2_000_000, "num_people": 2},
        headers=headers,
    )
    assert res_closed.status_code == 201, res_closed.text
    b_closed = res_closed.json()
    assert b_closed["generation_source"] in ("GEMINI_REPAIRED", "LOCAL_PLANNER")
    assert all(i["place_id"] != "dalat_ffb6d08e1b" for i in b_closed["days"][0]["items"])

    # 3) Over-budget stop when free/cheap verified places exist -> Stage B/C repairs within budget
    expensive_p = next(
        p for p in places.values()
        if p.verification_status == "verified"
        and p.ticket_price is not None and p.ticket_price >= 150_000
        and not any(t in (p.category or "").lower() for t in ("hotel", "homestay", "lưu trú", "villa", "resort"))
    )
    _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda req: _gemini_json_response({
            "status": "draft",
            "failure": None,
            "plan": {
                "days": [
                    {"day_number": 1, "stops": [{"place_id": expensive_p.id, "start_time": "09:00", "end_time": "10:30", "ai_reason": "Quá ngân sách."}]},
                ]
            },
        }),
    )
    res_budget = client.post(
        "/api/v1/trips/generate",
        json={"destination": "Đà Lạt", "start_date": "2027-03-10", "end_date": "2027-03-10", "budget": 50_000, "num_people": 2},
        headers=headers,
    )
    assert res_budget.status_code == 201, res_budget.text
    b_budget = res_budget.json()
    assert b_budget["generation_source"] in ("GEMINI_REPAIRED", "LOCAL_PLANNER")
    assert b_budget["budget_summary"]["estimated_min_total"] <= 50_000


def test_stage_b_replan_feedback_respects_excluded_and_required_places(client, db_session, monkeypatch):
    """When user rejects a stop on replan-feedback and Gemini returns the excluded stop, Stage B replaces it while keeping required stops."""
    _seed_real_dalat_catalog(db_session)
    _, headers = _create_user(db_session, "replan_excl@example.com")

    # Initial trip via fallback
    _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda req: httpx.Response(503, json={"error": {"message": "down"}}, request=req),
    )
    init = client.post(
        "/api/v1/trips/generate",
        json={"destination": "Đà Lạt", "start_date": "2027-03-10", "end_date": "2027-03-11", "budget": 3_000_000, "num_people": 2},
        headers=headers,
    )
    assert init.status_code == 201, init.text
    trip = init.json()
    tid = trip["trip_id"]
    day1_items = trip["days"][0]["items"]
    assert len(day1_items) >= 1
    rejected_item = day1_items[0]
    rejected_pid = rejected_item["place_id"]

    # Now mock Gemini illegally returning the rejected place_id on replan-feedback
    _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda req: _gemini_json_response({
            "status": "draft",
            "failure": None,
            "plan": {
                "days": [
                    {"day_number": 1, "stops": [{"place_id": rejected_pid, "start_time": "09:00", "end_time": "10:30", "ai_reason": "Vẫn giữ điểm bị loại."}]},
                    {"day_number": 2, "stops": [{"place_id": trip["days"][1]["items"][0]["place_id"], "start_time": "09:00", "end_time": "10:30", "ai_reason": "Ngày 2."}]},
                ]
            },
        }),
    )
    replan = client.post(
        f"/api/v1/trips/{tid}/replan-feedback",
        json={
            "rejected_item_ids": [rejected_item["item_id"]],
            "selected_reasons": ["Quá đông đúc"],
            "custom_feedback": "Đổi sang điểm khác",
        },
        headers=headers,
    )
    assert replan.status_code == 201 or replan.status_code == 200, replan.text
    updated = replan.json()
    all_pids = {it["place_id"] for d in updated["days"] for it in d["items"]}
    assert rejected_pid not in all_pids
    assert updated["generation_source"] in ("GEMINI_REPAIRED", "LOCAL_PLANNER", "CURATED_TEMPLATE")


# ===========================================================================
# 5. Stage C & Stage D Preferences, Sunrise, Early-Rest, Determinism, Unknown Prices
# ===========================================================================
def test_stage_c_early_rest_sunrise_post_checkin_and_determinism(client, db_session, monkeypatch):
    _seed_real_dalat_catalog(db_session)
    _, headers = _create_user(db_session, "prefs@example.com")

    _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda req: httpx.Response(503, json={"error": {"message": "down"}}, request=req),
    )

    # 1) Early-rest ("Nghỉ sớm") -> all stops end <= 20:30
    early = client.post(
        "/api/v1/trips/generate",
        json={
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-11",
            "budget": 3_000_000,
            "num_people": 2,
            "notes": "Không đi bar và nghỉ sớm",
        },
        headers=headers,
    )
    assert early.status_code == 201, early.text
    for d in early.json()["days"]:
        for it in d["items"]:
            assert _minutes(it["end_time"]) <= 20 * 60 + 30

    # 2) Sunrise preference ("Dậy sớm đi săn mây") on open-morning day -> valid morning stops <= 22:00
    sunrise = client.post(
        "/api/v1/trips/generate",
        json={
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-11",
            "budget": 3_000_000,
            "num_people": 2,
            "preferences": ["nature"],
            "notes": "Dậy sớm đi săn mây",
        },
        headers=headers,
    )
    assert sunrise.status_code == 201, sunrise.text
    for d in sunrise.json()["days"]:
        assert len(d["items"]) >= 1
        for it in d["items"]:
            assert _minutes(it["end_time"]) <= 22 * 60

    # 3) Determinism: identical inputs produce identical stop sequence (fresh user to stay within app rate limit)
    _, headers_det = _create_user(db_session, "prefs_det@example.com")
    p1 = {
        "destination": "Đà Lạt",
        "start_date": "2027-03-15",
        "end_date": "2027-03-16",
        "budget": 3_000_000,
        "num_people": 2,
        "preferences": ["nature", "culture"],
    }
    r1 = client.post("/api/v1/trips/generate", json=p1, headers=headers_det)
    r2 = client.post("/api/v1/trips/generate", json=p1, headers=headers_det)
    assert r1.status_code == 201 and r2.status_code == 201
    seq1 = [[(i["place_id"], i["start_time"], i["end_time"]) for i in d["items"]] for d in r1.json()["days"]]
    seq2 = [[(i["place_id"], i["start_time"], i["end_time"]) for i in d["items"]] for d in r2.json()["days"]]
    assert seq1 == seq2


def test_stage_d_curated_template_adapts_to_live_catalog_and_validates(db_session):
    places = _seed_real_dalat_catalog(db_session)
    candidates = [trip_routes._candidate_payload(p) for p in places.values() if p.verification_status == "verified"]
    ctx = {
        "destination_city": "Đà Lạt",
        "start_date": "2027-03-10",
        "end_date": "2027-03-12",
        "number_of_days": 3,
        "party_size": 2,
        "total_budget_vnd": 4_000_000.0,
        "preferences": ["nature", "culture"],
        "user_notes": "",
        "places": candidates,
    }
    resp, tmpl_id, err = fallback_planner.build_curated_template_plan(
        context=ctx,
        allowed_place_ids={c["id"] for c in candidates},
        expected_days=3,
        required=set(),
        excluded=set(),
        windows=None,
        effective_no_activity_days=set(),
        cutoff_empty_days=set(),
        cutoff_mins=22 * 60,
        managed_accom_ids=set(),
        activity_budget_cap=Decimal("4000000"),
        meals_reserve_cap=Decimal("0"),
        meals_inc_itinerary_food=False,
    )
    assert err is None and resp is not None and resp.status == "draft"
    assert tmpl_id.startswith("dalat_")
    assert len(resp.plan.days) == 3
    all_ids = [s.place_id for d in resp.plan.days for s in d.stops]
    assert len(all_ids) == len(set(all_ids))  # no duplicate sightseeing stops
    for d in resp.plan.days:
        assert len(d.stops) >= 2
        for s in d.stops:
            assert _minutes(s.end_time) <= 22 * 60


def test_unknown_price_places_remain_honest_in_fallback(client, db_session, monkeypatch):
    """Places with ticket_price=None stay unknown (never coerced to 0 VND) and retain uncertainty warning."""
    db_session.add_all([
        Place(
            id="unk_p1",
            name="Quán Địa Phương Chưa Rõ Giá",
            city="Đà Lạt",
            category="Ẩm thực",
            latitude=11.9404,
            longitude=108.4383,
            open_time="07:00",
            close_time="21:00",
            avg_duration_mins=60,
            ticket_price=None,
            is_indoor=True,
            rating_score=4.6,
            verification_status="verified",
        ),
        Place(
            id="unk_p2",
            name="Góc Check-in Chưa Rõ Vé",
            city="Đà Lạt",
            category="Thiên nhiên",
            latitude=11.9420,
            longitude=108.4410,
            open_time="07:00",
            close_time="21:00",
            avg_duration_mins=90,
            ticket_price=None,
            is_indoor=False,
            rating_score=4.7,
            verification_status="verified",
        ),
    ])
    db_session.commit()
    _, headers = _create_user(db_session, "unk_price@example.com")
    _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda req: httpx.Response(503, json={"error": {"message": "down"}}, request=req),
    )
    res = client.post(
        "/api/v1/trips/generate",
        json={"destination": "Đà Lạt", "start_date": "2027-03-10", "end_date": "2027-03-10", "budget": 1_000_000, "num_people": 2},
        headers=headers,
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["generation_source"] in ("LOCAL_PLANNER", "CURATED_TEMPLATE")
    items = body["days"][0]["items"]
    assert len(items) >= 1
    assert all(it["estimated_cost"] is None for it in items)
    assert body["budget_summary"]["has_unknown_costs"] is True


# ===========================================================================
# 6. Genuine Infeasibility, Non-Bypassable Gates & Original Itinerary Preservation
# ===========================================================================
def test_genuinely_infeasible_cases_return_422_and_zero_db_writes(client, db_session, monkeypatch):
    _, headers = _create_user(db_session, "infeas@example.com")
    _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda req: httpx.Response(503, json={"error": {"message": "down"}}, request=req),
    )

    # 1) Empty catalog city -> 422, 0 trips
    r_empty = client.post(
        "/api/v1/trips/generate",
        json={"destination": "Thành Phố Không Tồn Tại", "start_date": "2027-03-10", "end_date": "2027-03-11", "budget": 2_000_000, "num_people": 2},
        headers=headers,
    )
    assert r_empty.status_code == 422

    # Seed ONLY 1 non-lodging place (insufficient for a 2-day non-duplicate sightseeing trip!)
    db_session.add(
        Place(
            id="only_one_spot",
            name="Điểm Duy Nhất",
            city="Phú Yên",
            category="Thiên nhiên",
            latitude=13.095,
            longitude=109.320,
            open_time="08:00",
            close_time="17:00",
            avg_duration_mins=90,
            ticket_price=50_000,
            is_indoor=False,
            rating_score=4.5,
            verification_status="verified",
        )
    )
    db_session.commit()

    # 2) Insufficient catalog (2 active days, 1 non-lodging place) -> 422, 0 trips
    r_insuff = client.post(
        "/api/v1/trips/generate",
        json={"destination": "Phú Yên", "start_date": "2027-03-10", "end_date": "2027-03-11", "budget": 2_000_000, "num_people": 2},
        headers=headers,
    )
    assert r_insuff.status_code == 422

    # 3) Impossible schedule: single day whose only activity window is 22:30-23:30 under default 22:00 cutoff -> 422
    r_late = client.post(
        "/api/v1/trips/generate",
        json={
            "destination": "Phú Yên",
            "start_date": "2027-03-10",
            "end_date": "2027-03-10",
            "budget": 2_000_000,
            "num_people": 2,
            "activity_windows": [{"day_number": 1, "start_time": "22:30", "end_time": "23:30"}],
        },
        headers=headers,
    )
    assert r_late.status_code == 422

    # 4) Impossible budget: only verified place costs 50k * 2 = 100k, budget is 10k -> 422 (fresh user so app rate limit isn't tripped)
    _, headers_2 = _create_user(db_session, "infeas_2@example.com")
    r_poor = client.post(
        "/api/v1/trips/generate",
        json={"destination": "Phú Yên", "start_date": "2027-03-10", "end_date": "2027-03-10", "budget": 10_000, "num_people": 2},
        headers=headers_2,
    )
    assert r_poor.status_code == 422

    # 5) Invalid frontend input (end_date < start_date) -> 422
    r_bad_dates = client.post(
        "/api/v1/trips/generate",
        json={"destination": "Phú Yên", "start_date": "2027-03-12", "end_date": "2027-03-10", "budget": 2_000_000, "num_people": 2},
        headers=headers_2,
    )
    assert r_bad_dates.status_code == 422

    # 6) App-level rate limit (4th call by user 1 within 60s) is NEVER bypassed into fallback -> 429
    r_rate = client.post(
        "/api/v1/trips/generate",
        json={"destination": "Phú Yên", "start_date": "2027-03-10", "end_date": "2027-03-10", "budget": 2_000_000, "num_people": 2},
        headers=headers,
    )
    assert r_rate.status_code == 429

    # 7) Unauthenticated request -> 401
    r_unauth = client.post(
        "/api/v1/trips/generate",
        json={"destination": "Phú Yên", "start_date": "2027-03-10", "end_date": "2027-03-10", "budget": 2_000_000, "num_people": 2},
    )
    assert r_unauth.status_code == 401

    assert db_session.query(Trip).count() == 0
    assert db_session.query(Itinerary).count() == 0


def test_required_place_unavailable_and_replan_failure_preserves_original_itinerary(client, db_session, monkeypatch):
    """If replanning fails because required/remaining constraints are impossible, the original itinerary stays untouched."""
    db_session.add_all([
        Place(
            id="py_open",
            name="Gành Đá Đĩa",
            city="Phú Yên",
            category="Thiên nhiên",
            latitude=13.352,
            longitude=109.294,
            open_time="08:00",
            close_time="17:00",
            avg_duration_mins=90,
            ticket_price=40_000,
            is_indoor=False,
            rating_score=4.8,
            verification_status="verified",
        ),
    ])
    db_session.commit()
    _, headers = _create_user(db_session, "preserve@example.com")
    _mock_offline_providers(
        monkeypatch,
        gemini_handler=lambda req: httpx.Response(503, json={"error": {"message": "down"}}, request=req),
    )

    # Create valid 1-day trip
    created = client.post(
        "/api/v1/trips/generate",
        json={"destination": "Phú Yên", "start_date": "2027-03-10", "end_date": "2027-03-10", "budget": 500_000, "num_people": 2},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    orig = created.json()
    tid = orig["trip_id"]
    orig_rev = orig["revision"]
    orig_item_id = orig["days"][0]["items"][0]["item_id"]

    # Reject the ONLY verified place in the city -> genuinely infeasible replan -> 422, original trip untouched!
    replan_fail = client.post(
        f"/api/v1/trips/{tid}/replan-feedback",
        json={"rejected_item_ids": [orig_item_id], "selected_reasons": ["Quá đông đúc"], "custom_feedback": ""},
        headers=headers,
    )
    assert replan_fail.status_code == 422, replan_fail.text

    after = client.get(f"/api/v1/trips/{tid}", headers=headers).json()
    assert after["revision"] == orig_rev
    assert [i["place_id"] for i in after["days"][0]["items"]] == ["py_open"]
    assert db_session.query(Trip).count() == 1
