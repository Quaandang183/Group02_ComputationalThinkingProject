"""Offline deterministic regressions for Group A post-integration fixes (BUG-01, BUG-05, BUG-07)."""
from __future__ import annotations

import asyncio
import json
from datetime import date

import httpx
import pytest
from fastapi import HTTPException

from app.api.trip_routes import _warnings
from app.modules.planning import planning_service as planning_svc
from app.modules.planning.feasibility_checker import (
    FeasibilityReport,
    activity_windows,
    check_plan_feasibility,
)
from app.modules.planning.logistics_service import (
    build_logistics_fixed_events,
    normalize_accommodations,
    normalize_transport_legs,
)
from app.modules.planning.prompts import (
    DEFAULT_DAILY_ACTIVITY_END_TIME,
    build_daily_activity_guidance,
    build_planning_messages,
)
from app.modules.planning.schedule_constraints import resolve_trip_schedule
from app.modules.planning.transport_recommender import recommend_roundtrip_transport
from app.modules.recommendation.reranker import shortlist_plan_places


def _gemini_ok(payload: dict) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {"parts": [{"text": json.dumps(payload, ensure_ascii=False)}]},
                }
            ]
        },
    )


def _mock_gemini(monkeypatch, handler):
    monkeypatch.setattr(planning_svc.settings, "GEMINI_API_KEY", "mock-offline-key")
    client_cls = httpx.AsyncClient
    monkeypatch.setattr(
        planning_svc.httpx,
        "AsyncClient",
        lambda **kwargs: client_cls(transport=httpx.MockTransport(handler), **kwargs),
    )


async def _mock_verified_route(origin, dest, mode="driving"):
    return {
        "distance_km": 4.2,
        "duration_mins": 14,
        "traffic_status": "NORMAL",
        "verified": True,
        "source": "mock_routes",
    }


# ---------------------------------------------------------------------------
# BUG-01: Coordinate propagation, requested vs catalog time, warning grouping
# ---------------------------------------------------------------------------
def test_bug01_futa_coordinate_propagation_and_distinct_endpoints():
    start_d = date(2026, 12, 21)
    end_d = date(2026, 12, 23)
    res = recommend_roundtrip_transport(
        origin_city="TP. Hồ Chí Minh",
        destination_city="Đà Lạt, Lâm Đồng",
        start_date=start_d,
        end_date=end_d,
        party_size=2,
        preferences={
            "preferred_transport_mode": "BUS",
            "preferred_departure_time": "22:00",
        },
    )
    assert res.status == "RECOMMENDED"
    norm_t = normalize_transport_legs(res.transportation, start_date=start_d, end_date=end_d, default_party_size=2)
    outbound = next(leg for leg in norm_t if leg["direction"] == "OUTBOUND")
    ret = next(leg for leg in norm_t if leg["direction"] == "RETURN")

    # Distinct OSM-referenced start/end coordinates preserved on both legs (kept UNVERIFIED)
    assert (outbound["departure_latitude"], outbound["departure_longitude"]) == (10.88024, 106.8155)
    assert (outbound["arrival_latitude"], outbound["arrival_longitude"]) == (11.92588, 108.44639)
    assert (ret["departure_latitude"], ret["departure_longitude"]) == (11.92588, 108.44639)
    assert (ret["arrival_latitude"], ret["arrival_longitude"]) == (10.88024, 106.8155)

    # Requested departure time preserved separately from catalog fallback
    assert outbound["requested_departure_time"] == "22:00"
    assert outbound["catalog_departure_time"] == "23:00"
    assert outbound["schedule_time_mismatch"] is True

    # Build fixed events + accommodation & verify ZERO missing-coordinate warnings on FUTA -> Puppy Farm & Checkout -> Return station
    norm_a = normalize_accommodations(
        [
            {
                "accommodation_id": "auto-stay-homestay_dalat_009",
                "name": "Là Nhà Homestay",
                "address": "77 Hoàng Diệu, Phường 5, Đà Lạt",
                "latitude": 11.9392,
                "longitude": 108.4298,
                "checkin_at": "2026-12-22T14:00:00+07:00",
                "checkout_at": "2026-12-23T12:00:00+07:00",
                "room_count": 1,
                "room_capacity": 4,
                "guest_count": 2,
                "booking_status": "NOT_BOOKED",
                "selection_state": "SUGGESTED",
            }
        ],
        start_date=start_d,
        end_date=end_d,
        default_party_size=2,
    )
    fixed_events = build_logistics_fixed_events(norm_t, norm_a, start_date=start_d, end_date=end_d)
    schedule = resolve_trip_schedule(start_date=start_d, end_date=end_d, origin_city="TP. Hồ Chí Minh", fixed_events=fixed_events)

    places_by_id = {
        "puppy": {
            "id": "puppy",
            "name": "Nông Trại Cún Puppy Farm",
            "latitude": 11.942786,
            "longitude": 108.426998,
            "open_time": "07:30",
            "close_time": "17:30",
            "ticket_price": 100000,
            "is_indoor": False,
            "verification_status": "verified",
        },
        "dinner": {
            "id": "dinner",
            "name": "Quán Nướng Đà Lạt",
            "latitude": 11.9410,
            "longitude": 108.4360,
            "open_time": "10:00",
            "close_time": "22:00",
            "ticket_price": 150000,
            "is_indoor": True,
            "verification_status": "verified",
        },
        "cafe": {
            "id": "cafe",
            "name": "Cà Phê Sáng Đà Lạt",
            "latitude": 11.9380,
            "longitude": 108.4310,
            "open_time": "07:00",
            "close_time": "21:00",
            "ticket_price": 50000,
            "is_indoor": True,
            "verification_status": "verified",
        },
    }
    days = [
        [],
        [
            {"place_id": "puppy", "start_time": "08:00", "end_time": "10:00"},
            {"place_id": "dinner", "start_time": "17:30", "end_time": "19:30"},
        ],
        [
            {"place_id": "cafe", "start_time": "08:00", "end_time": "09:30"},
        ],
    ]
    report = asyncio.run(
        check_plan_feasibility(
            days,
            places_by_id,
            start_date=start_d,
            total_budget=8_000_000,
            party_size=2,
            forecasts=[
                {"date": "2026-12-22", "available": True, "rain_probability_percent": 10},
                {"date": "2026-12-23", "available": True, "rain_probability_percent": 10},
            ],
            route_provider=_mock_verified_route,
            hard_constraints={
                "activity_windows": schedule.flat_activity_windows(),
                "fixed_events": schedule.serialized_fixed_events(),
                "logistics": {"transportation": norm_t, "accommodations": norm_a},
            },
        )
    )
    assert report.feasible is True
    assert not any("chưa đủ tọa độ" in w or "thiếu tọa độ" in w for w in report.warnings)


def test_bug01_custom_meeting_point_does_not_falsely_inherit_station_coords():
    start_d = date(2026, 12, 21)
    end_d = date(2026, 12, 23)
    res = recommend_roundtrip_transport(
        origin_city="TP. Hồ Chí Minh",
        destination_city="Đà Lạt, Lâm Đồng",
        start_date=start_d,
        end_date=end_d,
        party_size=2,
        preferences={"preferred_transport_mode": "BUS", "departure_point": "Quận 1"},
    )
    norm_t = normalize_transport_legs(res.transportation, start_date=start_d, end_date=end_d, default_party_size=2)
    fixed_events = build_logistics_fixed_events(norm_t, [], start_date=start_d, end_date=end_d)
    out_meeting = next(ev for ev in fixed_events if ev["event_id"].startswith("logi:meeting:auto-outbound"))
    assert "latitude" not in out_meeting and "longitude" not in out_meeting


def test_bug01_warnings_grouped_and_specific_without_generic_boilerplate():
    report = FeasibilityReport(
        feasible=False,
        verified=False,
        issues=["Tổng chi phí dự kiến tối thiểu vượt ngân sách chuyến đi."],
        warnings=[
            "Ngày 22/12/2026: chưa xác minh giờ mở cửa tại Quán A.",
            "Ngày 22/12/2026: chưa xác minh giờ mở cửa tại Quán B.",
            "Ngày 22/12/2026: chưa xác minh giờ mở cửa tại Quán C.",
            "Ngày 22/12/2026: chưa xác minh giá tại Quán A.",
            "Ngày 22/12/2026: chưa xác minh giá tại Quán B.",
        ],
        estimated_cost=0.0,
        route_distance_km=0.0,
        route_duration_mins=0,
    )
    cards = _warnings(report)
    # 1 blocking HIGH issue + 2 grouped informational cards (not 6 repetitive cards)
    assert len(cards) == 3
    blocking = [c for c in cards if c["is_blocking"]]
    info = [c for c in cards if not c["is_blocking"]]
    assert len(blocking) == 1 and blocking[0]["severity"] == "HIGH"
    assert len(info) == 2
    assert all(c["suggestion"] != "Kiểm tra lại dữ liệu và điều chỉnh nếu cần." for c in cards)
    assert any(len(c["details"]) == 3 for c in info)


# ---------------------------------------------------------------------------
# BUG-05: Post-check-in activity coverage & 22:00 default daily end time
# ---------------------------------------------------------------------------
def test_bug05_daily_guidance_default_2200_and_post_checkin_advisory():
    start_d = date(2026, 12, 21)
    end_d = date(2026, 12, 23)
    context = {
        "start_date": "2026-12-21",
        "user_notes": "Thích thiên nhiên và ẩm thực",
        "activity_windows": [
            {"day_number": 2, "start_time": "06:30", "end_time": "14:00"},
            {"day_number": 2, "start_time": "14:45", "end_time": "24:00"},
            {"day_number": 3, "start_time": "00:00", "end_time": "11:15"},
            {"day_number": 3, "start_time": "12:00", "end_time": "13:30"},
        ],
        "fixed_events": [
            {
                "event_id": "logi:checkin:stay-1",
                "event_type": "HOTEL_CHECKIN",
                "title": "Nhận phòng tại Là Nhà Homestay",
                "start_at": "2026-12-22T14:00:00+07:00",
                "end_at": "2026-12-22T14:45:00+07:00",
                "latitude": 11.9392,
                "longitude": 108.4298,
            }
        ],
    }
    guidance = build_daily_activity_guidance(context)
    assert guidance is not None
    assert guidance["default_daily_end_time"] == DEFAULT_DAILY_ACTIVITY_END_TIME == "22:00"
    day2 = next(d for d in guidance["days"] if d["day_number"] == 2)
    day3 = next(d for d in guidance["days"] if d["day_number"] == 3)
    assert day2["recommended_end_time"] == "22:00"
    assert day2["post_checkin_window"] == "14:45-22:00"
    assert day3["recommended_end_time"] == "13:30"

    # Stopping at check-in (no activity after 14:45) produces a concise non-blocking advisory
    places = {
        "puppy": {
            "id": "puppy", "name": "Puppy Farm", "latitude": 11.9428, "longitude": 108.4270,
            "open_time": "07:30", "close_time": "17:30", "ticket_price": 100000,
            "is_indoor": False, "verification_status": "verified",
        },
        "evening": {
            "id": "evening", "name": "Chợ Đêm & Ẩm Thực", "latitude": 11.9420, "longitude": 108.4360,
            "open_time": "15:00", "close_time": "22:00", "ticket_price": 120000,
            "is_indoor": True, "verification_status": "verified",
        },
    }
    common_hc = {
        "activity_windows": context["activity_windows"],
        "fixed_events": context["fixed_events"],
    }
    rep_incomplete = asyncio.run(
        check_plan_feasibility(
            [[], [{"place_id": "puppy", "start_time": "08:00", "end_time": "09:30"}], []],
            places,
            start_date=start_d,
            total_budget=4_000_000,
            party_size=2,
            route_provider=_mock_verified_route,
            hard_constraints=common_hc,
        )
    )
    assert rep_incomplete.feasible is True
    assert any("sau giờ nhận phòng" in w and "22:00" in w for w in rep_incomplete.warnings)

    # Adding post-check-in activity up to 22:00 clears the advisory
    rep_complete = asyncio.run(
        check_plan_feasibility(
            [
                [],
                [
                    {"place_id": "puppy", "start_time": "08:00", "end_time": "09:30"},
                    {"place_id": "evening", "start_time": "16:30", "end_time": "19:30"},
                ],
                [],
            ],
            places,
            start_date=start_d,
            total_budget=4_000_000,
            party_size=2,
            route_provider=_mock_verified_route,
            hard_constraints=common_hc,
        )
    )
    assert rep_complete.feasible is True
    assert not any("sau giờ nhận phòng" in w for w in rep_complete.warnings)


# ---------------------------------------------------------------------------
# BUG-07: Exact failing browser input reconstruction (mocked Gemini, 0 live calls)
# ---------------------------------------------------------------------------
def test_bug07_exact_failing_browser_input_sunrise_guidance_and_validation(monkeypatch):
    start_d = date(2026, 12, 21)
    end_d = date(2026, 12, 23)
    t_res = recommend_roundtrip_transport(
        origin_city="TP. Hồ Chí Minh",
        destination_city="Đà Lạt, Lâm Đồng",
        start_date=start_d,
        end_date=end_d,
        party_size=3,
        preferences={
            "preferred_transport_mode": "BUS",
            "preferred_departure_time": "06:00",
        },
    )
    norm_t = normalize_transport_legs(t_res.transportation, start_date=start_d, end_date=end_d, default_party_size=3)
    norm_a = normalize_accommodations(
        [
            {
                "accommodation_id": "auto-stay-homestay_dalat_009",
                "place_id": "homestay_dalat_009",
                "name": "Là Nhà Homestay",
                "accommodation_type": "HOMESTAY",
                "address": "77 Hoàng Diệu, Phường 5, Đà Lạt",
                "latitude": 11.9392,
                "longitude": 108.4298,
                "checkin_at": "2026-12-22T14:00:00+07:00",
                "checkout_at": "2026-12-23T12:00:00+07:00",
                "room_count": 1,
                "room_capacity": 4,
                "guest_count": 3,
                "booking_status": "NOT_BOOKED",
                "selection_state": "SUGGESTED",
            }
        ],
        start_date=start_d,
        end_date=end_d,
        default_party_size=3,
    )
    fixed_events = build_logistics_fixed_events(norm_t, norm_a, start_date=start_d, end_date=end_d)
    schedule = resolve_trip_schedule(
        start_date=start_d,
        end_date=end_d,
        origin_city="TP. Hồ Chí Minh",
        fixed_events=fixed_events,
    )
    assert schedule.transport_only_days == (1,)

    catalog_places = [
        {
            "id": "san_may",
            "name": "Biển Mây Chill - Săn Mây Cầu Gỗ",
            "category": "Thiên nhiên, Văn hóa bản địa",
            "latitude": 11.885,
            "longitude": 108.535,
            "open_time": "04:00",
            "close_time": "22:00",
            "ticket_price": 120000,
            "avg_duration_mins": 90,
            "is_indoor": False,
            "verification_status": "verified",
        },
        {
            "id": "nature_day2",
            "name": "Nông Trại Cún Puppy Farm",
            "category": "Thiên nhiên, Văn hóa bản địa",
            "latitude": 11.9428,
            "longitude": 108.4270,
            "open_time": "07:30",
            "close_time": "17:30",
            "ticket_price": 100000,
            "avg_duration_mins": 120,
            "is_indoor": False,
            "verification_status": "verified",
        },
        {
            "id": "dinner_day2",
            "name": "TỤT NƯỚNG: Tiệm nướng Đà Lạt",
            "category": "Ẩm thực, Văn hóa bản địa",
            "latitude": 11.9415,
            "longitude": 108.4380,
            "open_time": "10:00",
            "close_time": "22:00",
            "ticket_price": 160000,
            "avg_duration_mins": 90,
            "is_indoor": True,
            "verification_status": "verified",
        },
    ]
    context = {
        "destination_city": "Đà Lạt, Lâm Đồng",
        "start_date": "2026-12-21",
        "end_date": "2026-12-23",
        "number_of_days": 3,
        "party_size": 3,
        "total_budget_vnd": 12_000_000.0,
        "remaining_budget_for_activities_vnd": 10_260_000.0,
        "user_notes": "Phong cách: Thiên nhiên, Văn hóa\nYêu cầu thêm: Dậy sớm đi săn mây",
        "places": catalog_places,
        "activity_windows": schedule.flat_activity_windows(),
        "transport_only_days": list(schedule.transport_only_days),
        "fixed_events": schedule.serialized_fixed_events(),
    }

    # Guidance detects sunrise request & marks ONLY Day 3 as early-morning eligible (Day 2 arrives at 06:00 + 30m buffer)
    messages = build_planning_messages(context, include_schema=False)
    sent_payload = json.loads(messages[1]["content"])
    daily_g = sent_payload["daily_activity_guidance"]
    assert daily_g["sunrise_request_detected"] is True
    assert daily_g["early_morning_eligible_days"] == [3]

    # Shortlist retains both sunrise and evening-open candidates
    wins = activity_windows(context["activity_windows"], 3)
    shortlisted_ids = {p["id"] for p in shortlist_plan_places(context, {p["id"] for p in catalog_places}, set(), 3, wins)}
    assert {"san_may", "nature_day2", "dinner_day2"}.issubset(shortlisted_ids)

    # 1) Invalid mocked Gemini draft placing sunrise at 05:00 on Day 2 MUST STILL BE REJECTED with reason_code + actionable hint
    attempts = []

    def handle_invalid(request):
        attempts.append(request)
        return _gemini_ok(
            {
                "status": "draft",
                "failure": None,
                "plan": {
                    "days": [
                        {"day_number": 1, "stops": []},
                        {"day_number": 2, "stops": [{"place_id": "san_may", "start_time": "05:00", "end_time": "06:30", "ai_reason": "Săn mây sớm."}]},
                        {"day_number": 3, "stops": [{"place_id": "nature_day2", "start_time": "08:00", "end_time": "10:00", "ai_reason": "Tham quan sáng."}]},
                    ]
                },
            }
        )

    def handle_valid(request):
        return _gemini_ok(
            {
                "status": "draft",
                "failure": None,
                "plan": {
                    "days": [
                        {"day_number": 1, "stops": []},
                        {
                            "day_number": 2,
                            "stops": [
                                {"place_id": "nature_day2", "start_time": "08:30", "end_time": "10:30", "ai_reason": "Tham quan nông trại buổi sáng."},
                                {"place_id": "dinner_day2", "start_time": "17:30", "end_time": "19:30", "ai_reason": "Thưởng thức đồ nướng buổi tối sau khi nhận phòng."},
                            ],
                        },
                        {
                            "day_number": 3,
                            "stops": [
                                {"place_id": "san_may", "start_time": "05:00", "end_time": "06:30", "ai_reason": "Dậy sớm săn mây đúng khung giờ rảnh ngày 3."},
                            ],
                        },
                    ]
                },
            }
        )

    active_handler = {"fn": handle_invalid}
    _mock_gemini(monkeypatch, lambda req: active_handler["fn"](req))
    with pytest.raises(HTTPException) as err:
        asyncio.run(
            planning_svc.generate_plan(
                context,
                allowed_place_ids={p["id"] for p in catalog_places},
                expected_days=3,
            )
        )
    assert err.value.status_code == 502
    assert len(attempts) == 1
    assert err.value.detail["reason_code"] == "OUTSIDE_ACTIVITY_WINDOW"
    assert isinstance(err.value.detail.get("hint"), str) and len(err.value.detail["hint"]) > 10

    # 2) Valid mocked Gemini draft placing sunrise on Day 3 + afternoon/evening post-check-in on Day 2 succeeds cleanly
    active_handler["fn"] = handle_valid
    result = asyncio.run(
        planning_svc.generate_plan(
            context,
            allowed_place_ids={p["id"] for p in catalog_places},
            expected_days=3,
        )
    )
    assert result.status == "draft" and result.plan is not None
    assert result.plan.days[0].stops == []
    assert len(result.plan.days[1].stops) == 2
    assert result.plan.days[2].stops[0].place_id == "san_may"


# ---------------------------------------------------------------------------
# R1.3 — Default 22:00 daily scheduling cutoff & actual-window post-check-in advisory
# ---------------------------------------------------------------------------
def test_r13_default_2200_cutoff_enforced_in_planning_and_respects_early_and_late_notes(monkeypatch):
    """Ordinary sightseeing day enforces 22:00 cutoff in validation; early finish and late-night notes override cleanly."""
    places = [
        {
            "id": "night_market",
            "name": "Chợ Đêm Đà Lạt",
            "category": "Ẩm thực, Văn hóa",
            "latitude": 11.9424,
            "longitude": 108.4366,
            "open_time": "08:00",
            "close_time": "23:59",
            "ticket_price": 0,
            "avg_duration_mins": 90,
            "is_indoor": False,
            "verification_status": "verified",
        }
    ]
    base_context = {
        "destination_city": "Đà Lạt, Lâm Đồng",
        "start_date": "2026-12-22",
        "end_date": "2026-12-22",
        "number_of_days": 1,
        "party_size": 2,
        "total_budget_vnd": 4_000_000.0,
        "activity_windows": [{"day_number": 1, "start_time": "08:00", "end_time": "24:00"}],
        "transport_only_days": [],
        "places": places,
    }

    def _make_draft(start_t: str, end_t: str):
        return _gemini_ok(
            {
                "status": "draft",
                "failure": None,
                "plan": {
                    "days": [
                        {
                            "day_number": 1,
                            "stops": [
                                {"place_id": "night_market", "start_time": start_t, "end_time": end_t, "ai_reason": "Dạo tối."}
                            ],
                        }
                    ]
                },
            }
        )

    active_draft = {"slot": ("21:00", "22:30")}
    _mock_gemini(monkeypatch, lambda req: _make_draft(*active_draft["slot"]))

    # 1) Ordinary day (no late-night note): 21:00-22:30 MUST be rejected by actual 22:00 policy
    with pytest.raises(HTTPException) as err_late:
        asyncio.run(planning_svc.generate_plan(dict(base_context), allowed_place_ids={"night_market"}, expected_days=1))
    assert err_late.value.status_code == 502
    assert err_late.value.detail["reason_code"] == "OUTSIDE_ACTIVITY_WINDOW"

    # 2) Ordinary day: 20:30-22:00 fits 22:00 cutoff and passes
    active_draft["slot"] = ("20:30", "22:00")
    ok_default = asyncio.run(planning_svc.generate_plan(dict(base_context), allowed_place_ids={"night_market"}, expected_days=1))
    assert ok_default.status == "draft" and ok_default.plan is not None

    # 3) Earlier user finish time ("nghỉ sớm trước 20:00"): 19:30-20:30 MUST be rejected; 18:30-19:45 passes
    early_ctx = {**base_context, "user_notes": "Gia đình có bé nhỏ, muốn nghỉ sớm trước 20:00"}
    active_draft["slot"] = ("19:30", "20:30")
    with pytest.raises(HTTPException) as err_early:
        asyncio.run(planning_svc.generate_plan(early_ctx, allowed_place_ids={"night_market"}, expected_days=1))
    assert err_early.value.status_code == 502
    assert err_early.value.detail["reason_code"] == "OUTSIDE_ACTIVITY_WINDOW"

    active_draft["slot"] = ("18:30", "19:45")
    ok_early = asyncio.run(planning_svc.generate_plan(early_ctx, allowed_place_ids={"night_market"}, expected_days=1))
    assert ok_early.status == "draft"

    # 4) Explicit late-night preference ("đi chợ đêm đến 23:30"): 22:00-23:15 passes cleanly
    late_ctx = {**base_context, "user_notes": "Thích đi chợ đêm Đà Lạt đến 23:30"}
    active_draft["slot"] = ("22:00", "23:15")
    ok_late = asyncio.run(planning_svc.generate_plan(late_ctx, allowed_place_ids={"night_market"}, expected_days=1))
    assert ok_late.status == "draft"


def test_r13_post_checkin_advisory_uses_actual_available_windows_positive_and_negative():
    """Post-check-in advisory fires ONLY when actual usable post-check-in free window >= 180 mins."""
    places = {
        "morning_spot": {
            "id": "morning_spot",
            "name": "Nông Trại Cún Puppy Farm",
            "latitude": 11.9428,
            "longitude": 108.4270,
            "open_time": "07:30",
            "close_time": "17:30",
            "ticket_price": 100000,
            "avg_duration_mins": 90,
            "is_indoor": False,
            "verification_status": "verified",
        }
    }
    morning_only = [[{"place_id": "morning_spot", "start_time": "08:30", "end_time": "10:00"}]]
    checkin_event = {
        "event_id": "logi:checkin:stay1",
        "event_type": "HOTEL_CHECKIN",
        "title": "Nhận phòng Là Nhà Homestay",
        "start_at": "2026-12-22T14:00:00+07:00",
        "end_at": "2026-12-22T14:45:00+07:00",
        "latitude": 11.9401,
        "longitude": 108.4312,
    }

    async def _fast_route(a, b, mode="driving"):
        return {"distance_km": 2.0, "duration_mins": 10, "verified": True}

    # Positive: actual window open until 22:00 -> 14:45-22:00 free (435m >= 180m) -> advisory emitted
    rep_pos = asyncio.run(
        check_plan_feasibility(
            morning_only,
            places,
            start_date=date(2026, 12, 22),
            total_budget=5_000_000.0,
            party_size=2,
            route_provider=_fast_route,
            hard_constraints={
                "fixed_events": [checkin_event],
                "activity_windows": [
                    {"day_number": 1, "start_time": "07:30", "end_time": "14:00"},
                    {"day_number": 1, "start_time": "14:45", "end_time": "24:00"},
                ],
            },
        )
    )
    assert any("sau giờ nhận phòng" in w and "14:45–22:00" in w for w in rep_pos.warnings)

    # Negative 1: client activity window ends at 17:00 (only 135m free < 180m) -> NO false advisory
    rep_neg_client = asyncio.run(
        check_plan_feasibility(
            morning_only,
            places,
            start_date=date(2026, 12, 22),
            total_budget=5_000_000.0,
            party_size=2,
            route_provider=_fast_route,
            hard_constraints={
                "fixed_events": [checkin_event],
                "has_explicit_client_activity_windows": True,
                "activity_windows": [
                    {"day_number": 1, "start_time": "07:30", "end_time": "14:00"},
                    {"day_number": 1, "start_time": "14:45", "end_time": "17:00"},
                ],
            },
        )
    )
    assert not any("sau giờ nhận phòng" in w for w in rep_neg_client.warnings)

    # Negative 2: evening PERSONAL_BLOCK (16:00-21:30) leaves only 75m free after check-in -> NO false advisory
    personal_block = {
        "event_id": "pers:dinner:1",
        "event_type": "PERSONAL_BLOCK",
        "title": "Họp mặt gia đình",
        "start_at": "2026-12-22T16:00:00+07:00",
        "end_at": "2026-12-22T21:30:00+07:00",
        "latitude": 11.9401,
        "longitude": 108.4312,
    }
    rep_neg_block = asyncio.run(
        check_plan_feasibility(
            morning_only,
            places,
            start_date=date(2026, 12, 22),
            total_budget=5_000_000.0,
            party_size=2,
            route_provider=_fast_route,
            hard_constraints={
                "fixed_events": [checkin_event, personal_block],
                "activity_windows": [
                    {"day_number": 1, "start_time": "07:30", "end_time": "14:00"},
                    {"day_number": 1, "start_time": "14:45", "end_time": "16:00"},
                    {"day_number": 1, "start_time": "21:30", "end_time": "24:00"},
                ],
            },
        )
    )
    assert not any("sau giờ nhận phòng" in w for w in rep_neg_block.warnings)


# ---------------------------------------------------------------------------
# R1.4 — Coordinate provenance is unverified reference catalog, never falsely VERIFIED
# ---------------------------------------------------------------------------
def test_r14_transport_reference_coordinate_provenance_not_marked_verified():
    from pathlib import Path

    ref_path = Path(__file__).resolve().parents[1] / "app" / "database" / "raw_data" / "transport_reference.json"
    data = json.loads(ref_path.read_text(encoding="utf-8"))
    for route in data["routes"]:
        assert route.get("coordinate_verification_status") == "UNVERIFIED_REFERENCE_CATALOG"
        assert "OpenStreetMap Node" in str(route.get("pickup_coordinate_source") or "")
        assert "OpenStreetMap Node" in str(route.get("dropoff_coordinate_source") or "")
        assert route["pickup_latitude"] != route["dropoff_latitude"]
        assert route["pickup_longitude"] != route["dropoff_longitude"]

    res = recommend_roundtrip_transport(
        origin_city="TP. Hồ Chí Minh",
        destination_city="Đà Lạt, Lâm Đồng",
        start_date=date(2026, 12, 21),
        end_date=date(2026, 12, 23),
        party_size=3,
        preferences={
            "preferred_transport_mode": "BUS",
            "preferred_departure_time": "22:00",
        },
    )
    for leg in res.transportation:
        assert leg["verification_status"] == "UNVERIFIED"


# ---------------------------------------------------------------------------
# R2.1 — Daily scheduling cutoff counterexamples, late-only windows, conflicts, consistency
# ---------------------------------------------------------------------------
def test_r21_resolve_daily_scheduling_cutoff_counterexamples_and_edge_cases():
    from app.modules.planning.schedule_constraints import (
        DEFAULT_DAILY_ACTIVITY_END_MINS,
        DEFAULT_EARLY_FINISH_END_MINS,
        DEFAULT_LATE_NIGHT_END_MINS,
        resolve_daily_scheduling_cutoff,
    )

    # All 4 confirmed R1 counterexamples MUST resolve accurately
    assert resolve_daily_scheduling_cutoff("Ăn trưa trước 12h30") == (DEFAULT_DAILY_ACTIVITY_END_MINS, "DEFAULT_22_00")
    assert resolve_daily_scheduling_cutoff("Xe đến 14:00, nhận phòng 15:00") == (DEFAULT_DAILY_ACTIVITY_END_MINS, "DEFAULT_22_00")
    assert resolve_daily_scheduling_cutoff("Không đi bar, nghỉ sớm") == (DEFAULT_EARLY_FINISH_END_MINS, "USER_EARLY_FINISH")
    assert resolve_daily_scheduling_cutoff("Đi chợ đêm") == (DEFAULT_DAILY_ACTIVITY_END_MINS, "DEFAULT_22_00")

    # Additional non-end-of-day timestamps and negations MUST NOT trigger early or late cutoffs
    assert resolve_daily_scheduling_cutoff("Chuyến xe đến lúc 23:00, nhận phòng muộn") == (DEFAULT_DAILY_ACTIVITY_END_MINS, "DEFAULT_22_00")
    assert resolve_daily_scheduling_cutoff("Không đi chơi sau 22:00") == (DEFAULT_DAILY_ACTIVITY_END_MINS, "DEFAULT_22_00")
    assert resolve_daily_scheduling_cutoff("Không muốn đi khuya, tránh bar") == (DEFAULT_DAILY_ACTIVITY_END_MINS, "DEFAULT_22_00")

    # Explicit early-finish requests
    assert resolve_daily_scheduling_cutoff("Muốn về khách sạn trước 20:00") == (20 * 60, "USER_EARLY_FINISH")
    assert resolve_daily_scheduling_cutoff("Kết thúc ngày lúc 19:30") == (19 * 60 + 30, "USER_EARLY_FINISH")
    assert resolve_daily_scheduling_cutoff("Nghỉ sớm trước 20:30") == (20 * 60 + 30, "USER_EARLY_FINISH")

    # Explicit late-finish requests ONLY
    assert resolve_daily_scheduling_cutoff("Đi chợ đêm Đà Lạt đến 23:30") == (23 * 60 + 30, "USER_LATE_NIGHT")
    assert resolve_daily_scheduling_cutoff("Cho phép hoạt động sau 22:00") == (DEFAULT_LATE_NIGHT_END_MINS, "USER_LATE_NIGHT")
    assert resolve_daily_scheduling_cutoff("Muốn chơi khuya") == (DEFAULT_LATE_NIGHT_END_MINS, "USER_LATE_NIGHT")

    # Conflicting preferences fail safe toward conservative rest/default boundary
    assert resolve_daily_scheduling_cutoff("Nghỉ sớm lúc 20:00, chơi khuya đến 23:30") == (20 * 60, "USER_EARLY_FINISH")
    assert resolve_daily_scheduling_cutoff("Không về muộn, đi chơi đến 23:00") == (DEFAULT_DAILY_ACTIVITY_END_MINS, "DEFAULT_22_00")


def test_r21_late_only_windows_never_silently_restored_and_policy_consistent(monkeypatch):
    from app.modules.planning.schedule_constraints import (
        apply_daily_scheduling_cutoff,
        resolve_trip_schedule,
        validate_plan_against_schedule,
    )

    # 1) apply_daily_scheduling_cutoff NEVER silently restores out-of-cutoff windows
    clipped_single = apply_daily_scheduling_cutoff({1: [(22 * 60 + 30, 24 * 60)]}, cutoff_mins=22 * 60)
    assert clipped_single == {1: []}

    # 2) Single-day trip with ONLY late-night window returns status='no_plan' without calling Gemini
    gemini_called = {"count": 0}

    def fail_if_called(req):
        gemini_called["count"] += 1
        raise AssertionError("Gemini must not be called when clipping leaves zero usable sightseeing windows")

    _mock_gemini(monkeypatch, fail_if_called)
    late_only_place = {
        "id": "late_spot",
        "name": "Chợ Đêm Đà Lạt",
        "category": "Ẩm thực",
        "latitude": 11.9424,
        "longitude": 108.4366,
        "open_time": "08:00",
        "close_time": "23:59",
        "ticket_price": 0,
        "avg_duration_mins": 60,
        "is_indoor": False,
        "verification_status": "verified",
    }
    res_no_plan = asyncio.run(
        planning_svc.generate_plan(
            {
                "destination_city": "Đà Lạt, Lâm Đồng",
                "start_date": "2026-12-22",
                "end_date": "2026-12-22",
                "number_of_days": 1,
                "party_size": 2,
                "total_budget_vnd": 3_000_000.0,
                "user_notes": "Đi chợ đêm",
                "activity_windows": [{"day_number": 1, "start_time": "22:30", "end_time": "24:00"}],
                "transport_only_days": [],
                "places": [late_only_place],
            },
            allowed_place_ids={"late_spot"},
            expected_days=1,
        )
    )
    assert res_no_plan.status == "no_plan"
    assert gemini_called["count"] == 0

    # 3) Consistent enforcement in subsequent validation & feasibility checks (manual edit / apply)
    schedule = resolve_trip_schedule(
        start_date=date(2026, 12, 22),
        end_date=date(2026, 12, 22),
        fixed_events=[
            {
                "event_id": "logi:checkin:1",
                "event_type": "HOTEL_CHECKIN",
                "title": "Nhận phòng",
                "start_at": "2026-12-22T14:00:00+07:00",
                "end_at": "2026-12-22T14:45:00+07:00",
                "latitude": 11.94,
                "longitude": 108.43,
            }
        ],
    )
    late_stop = [[{"place_id": "late_spot", "start_time": "21:30", "end_time": "22:30"}]]

    # Ordinary day ("Đi chợ đêm" without explicit late finish): rejected consistently
    issues_default = validate_plan_against_schedule(
        late_stop, schedule, user_notes="Đi chợ đêm", enforce_daily_cutoff=True
    )
    assert any("22:00" in msg for msg in issues_default)

    # Feasibility check with enforce_daily_cutoff=True also rejects 21:30-22:30 on ordinary day
    async def _fast_route(a, b, mode="driving"):
        return {"distance_km": 1.0, "duration_mins": 5, "verified": True}

    rep_cut = asyncio.run(
        check_plan_feasibility(
            late_stop,
            {"late_spot": late_only_place},
            start_date=date(2026, 12, 22),
            total_budget=3_000_000.0,
            party_size=2,
            route_provider=_fast_route,
            hard_constraints={
                "activity_windows": schedule.flat_activity_windows(),
                "fixed_events": schedule.serialized_fixed_events(),
                "user_notes": "Đi chợ đêm",
                "enforce_daily_cutoff": True,
            },
        )
    )
    assert rep_cut.feasible is False

    # Same stop passes consistently when user explicitly requests late finish ("Đi chợ đêm đến 23:30")
    issues_late = validate_plan_against_schedule(
        late_stop, schedule, user_notes="Đi chợ đêm đến 23:30", enforce_daily_cutoff=True
    )
    assert issues_late == []


def test_r2_final_minimal_parser_corrections_and_cutoff_warning_category():
    from app.api.trip_routes import _warnings
    from app.modules.planning.feasibility_checker import FeasibilityReport
    from app.modules.planning.schedule_constraints import (
        DEFAULT_DAILY_ACTIVITY_END_MINS,
        DEFAULT_EARLY_FINISH_END_MINS,
        resolve_daily_scheduling_cutoff,
    )

    # 1) Explicit early end-of-day at 15:00 respected
    assert resolve_daily_scheduling_cutoff("Kết thúc ngày lúc 15:00") == (15 * 60, "USER_EARLY_FINISH")

    # 2) Temporary daytime rest followed by evening activity NOT interpreted as end-of-day
    assert resolve_daily_scheduling_cutoff("Nghỉ ngơi lúc 17:00 rồi ăn tối") == (DEFAULT_DAILY_ACTIVITY_END_MINS, "DEFAULT_22_00")
    assert resolve_daily_scheduling_cutoff("Về khách sạn nghỉ ngơi lúc 17:00 rồi đi ăn tối") == (DEFAULT_DAILY_ACTIVITY_END_MINS, "DEFAULT_22_00")

    # 3) Conjunction ("và") scopes negation locally so early-finish preference is respected
    assert resolve_daily_scheduling_cutoff("Không đi bar và nghỉ sớm") == (DEFAULT_EARLY_FINISH_END_MINS, "USER_EARLY_FINISH")
    assert resolve_daily_scheduling_cutoff("Không nghỉ sớm") == (DEFAULT_DAILY_ACTIVITY_END_MINS, "DEFAULT_22_00")

    # 4) Cutoff and return-transport messages categorized as schedule_window_conflict, never budget_exceeded
    report = FeasibilityReport(
        feasible=False,
        verified=False,
        issues=[
            "Ngày 22/12/2026: Chợ Đêm Đà Lạt vượt quá giờ kết thúc hoạt động trong ngày (22:00).",
            "Ngày 23/12/2026: Puppy Farm vượt quá giờ bắt đầu chặng trở về.",
            "Tổng chi phí dự kiến vượt ngân sách chuyến đi 5.000.000 đ.",
        ],
        warnings=[],
        estimated_cost=0.0,
        route_distance_km=0.0,
        route_duration_mins=0,
    )
    cards = _warnings(report)
    assert len(cards) == 3
    assert cards[0]["category"] == "schedule_window_conflict"
    assert cards[1]["category"] == "schedule_window_conflict"
    assert cards[2]["category"] == "budget_exceeded"


def test_disallowed_place_root_cause_constrained_enum_and_no_accom_id_bait(monkeypatch):
    """Constrained responseJsonSchema enum + stripping accommodation place_id prevents DISALLOWED_OR_EXCLUDED_PLACE."""
    captured_bodies = []

    def handler(request):
        body = json.loads(request.content)
        captured_bodies.append(body)
        return _gemini_ok(
            {
                "status": "draft",
                "failure": None,
                "plan": {
                    "days": [
                        {
                            "day_number": 1,
                            "stops": [
                                {"place_id": "dalat_724aaee09a", "start_time": "09:00", "end_time": "11:00", "ai_reason": "Tham quan sáng."}
                            ],
                        }
                    ]
                },
            }
        )

    _mock_gemini(monkeypatch, handler)
    places = [
        {
            "id": "dalat_724aaee09a",
            "name": "Nông Trại Cún Puppy Farm",
            "category": "Thiên nhiên",
            "latitude": 11.9428,
            "longitude": 108.4270,
            "open_time": "07:30",
            "close_time": "17:30",
            "ticket_price": 100000,
            "avg_duration_mins": 90,
            "is_indoor": False,
            "verification_status": "verified",
        },
        {
            "id": "dalat_96b8d175c2",
            "name": "TỤT NƯỚNG",
            "category": "Ẩm thực",
            "latitude": 11.9415,
            "longitude": 108.4380,
            "open_time": "10:00",
            "close_time": "22:00",
            "ticket_price": 160000,
            "avg_duration_mins": 90,
            "is_indoor": True,
            "verification_status": "verified",
        },
    ]
    ctx = {
        "destination_city": "Đà Lạt, Lâm Đồng",
        "start_date": "2026-12-22",
        "end_date": "2026-12-22",
        "number_of_days": 1,
        "party_size": 2,
        "total_budget_vnd": 4_000_000.0,
        "activity_windows": [{"day_number": 1, "start_time": "08:00", "end_time": "22:00"}],
        "transport_only_days": [],
        "places": places,
        "logistics_summary": {
            "accommodations": [
                {
                    "place_id": "homestay_non_shortlisted_999",
                    "name": "Là Nhà Homestay",
                    "checkin_at": "2026-12-22T14:00:00+07:00",
                    "checkout_at": "2026-12-23T12:00:00+07:00",
                    "booking_status": "NOT_BOOKED",
                }
            ]
        },
    }

    res = asyncio.run(
        planning_svc.generate_plan(
            ctx,
            allowed_place_ids={"dalat_724aaee09a", "dalat_96b8d175c2"},
            expected_days=1,
        )
    )
    assert res.status == "draft" and res.plan is not None
    assert len(captured_bodies) == 1

    # 1) responseJsonSchema MUST strictly enumerate ONLY the shortlisted catalog IDs
    schema = captured_bodies[0]["generationConfig"]["responseJsonSchema"]
    place_id_schema = schema["$defs"]["DraftStop"]["properties"]["place_id"]
    assert place_id_schema["enum"] == ["dalat_724aaee09a", "dalat_96b8d175c2"]

    # 2) logistics_summary.accommodations sent to Gemini MUST NOT expose non-shortlisted accommodation place_id
    sent_payload = json.loads(captured_bodies[0]["contents"][0]["parts"][0]["text"])
    accoms = sent_payload["logistics_summary"]["accommodations"]
    assert len(accoms) == 1
    assert "place_id" not in accoms[0]
    assert accoms[0]["name"] == "Là Nhà Homestay"
