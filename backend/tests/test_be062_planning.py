"""BE06.2 planning, real activity budget (R01), feasibility (R04), and Gemini output/fallback (R06) tests."""

from __future__ import annotations

import asyncio
import json
from datetime import date

import httpx
import pytest
from fastapi import HTTPException

from app.modules.planning import planning_service as service
from app.modules.planning.feasibility_checker import check_plan_feasibility, propose_delayed_schedule
from app.modules.planning.logistics_service import (
    build_logistics_summary_for_ai,
    compute_activity_budget_context,
)


def _stop(pid: str, start: str = "09:00", end: str = "10:00", reason: str = "Phù hợp khung giờ.") -> dict:
    return {"place_id": pid, "start_time": start, "end_time": end, "ai_reason": reason}


def _draft(*days: list[dict]) -> dict:
    return {
        "status": "draft",
        "failure": None,
        "plan": {
            "days": [{"day_number": n, "stops": list(stops)} for n, stops in enumerate(days, 1)]
        },
    }


def _gemini(payload: dict | str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {
                        "parts": [
                            {"thought": True, "text": "internal thought"},
                            {"text": payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)},
                        ]
                    },
                }
            ]
        },
    )


def _mock_gemini(monkeypatch, handler):
    monkeypatch.setattr(service.settings, "GEMINI_API_KEY", "mock-be062-key")
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        service.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )


def _range_logistics() -> dict:
    """4 guests, transport 2.32M-2.80M, accommodation 600k-1.30M (total logistics 2.92M-4.10M)."""
    return {
        "transportation": [
            {
                "transport_id": "t_out",
                "direction": "OUTBOUND",
                "transport_mode": "BUS",
                "provider_name": "Nhà xe A",
                "departure_location": "Bến xe Miền Đông Mới",
                "arrival_location": "Bến xe Liên tỉnh Đà Lạt",
                "meeting_location": "Quầy vé số 3",
                "meeting_at": "2027-03-10T22:30:00+07:00",
                "departure_at": "2027-03-10T23:00:00+07:00",
                "arrival_at": "2027-03-11T06:00:00+07:00",
                "passenger_count": 4,
                "total_cost": None,
                "total_cost_min": 1_160_000.0,
                "total_cost_max": 1_400_000.0,
                "booking_status": "NOT_BOOKED",
                "selection_state": "SUGGESTED",
                "cost_status": "RANGE",
                "booking_reference": "SECRET-REF-999",
                "notes": "sdt 0901234567 email test@example.com",
            },
            {
                "transport_id": "t_ret",
                "direction": "RETURN",
                "transport_mode": "BUS",
                "provider_name": "Nhà xe A",
                "departure_location": "Bến xe Liên tỉnh Đà Lạt",
                "arrival_location": "Bến xe Miền Đông Mới",
                "meeting_location": "Cổng Bến xe Đà Lạt",
                "meeting_at": "2027-03-12T13:30:00+07:00",
                "departure_at": "2027-03-12T14:00:00+07:00",
                "arrival_at": "2027-03-12T21:00:00+07:00",
                "passenger_count": 4,
                "total_cost": None,
                "total_cost_min": 1_160_000.0,
                "total_cost_max": 1_400_000.0,
                "booking_status": "NOT_BOOKED",
                "selection_state": "SUGGESTED",
                "cost_status": "RANGE",
            },
        ],
        "accommodations": [
            {
                "accommodation_id": "stay_1",
                "place_id": "homestay_001",
                "name": "Homestay Mẫu",
                "accommodation_type": "HOMESTAY",
                "address": "12 Đường Mẫu",
                "checkin_at": "2027-03-11T14:00:00+07:00",
                "checkout_at": "2027-03-12T12:00:00+07:00",
                "nights": 1,
                "room_count": 2,
                "guest_count": 4,
                "room_capacity": 2,
                "latitude": 11.94,
                "longitude": 108.44,
                "total_cost": None,
                "total_cost_min": 600_000.0,
                "total_cost_max": 1_300_000.0,
                "booking_status": "NOT_BOOKED",
                "selection_state": "SUGGESTED",
                "cost_status": "RANGE",
                "booking_reference": "STAY-SECRET-111",
                "notes": "CCCD 079099001234",
            }
        ],
    }


def test_r01_activity_budget_exact_range_lower_bound_unknown_zero_and_exceeded():
    """R01: Mandatory 6M range calculation (1.90M-3.08M), LOWER_BOUND (> vs >=), UNKNOWN, INSUFFICIENT_DATA, 0 budget, exceeded."""
    # Mandatory case: 6M total, 2.32M-2.80M transport, 600k-1.30M stay -> remaining 1.90M-3.08M
    ctx = compute_activity_budget_context(
        total_budget=6_000_000,
        party_size=4,
        logistics=_range_logistics(),
    )
    assert ctx["total_trip_budget_vnd"] == 6_000_000.0
    assert ctx["transport_min_vnd"] == 2_320_000.0
    assert ctx["transport_max_vnd"] == 2_800_000.0
    assert ctx["accommodation_min_vnd"] == 600_000.0
    assert ctx["accommodation_max_vnd"] == 1_300_000.0
    assert ctx["logistics_min_vnd"] == 2_920_000.0
    assert ctx["logistics_max_vnd"] == 4_100_000.0
    assert ctx["remaining_min_vnd"] == 1_900_000.0
    assert ctx["remaining_max_vnd"] == 3_080_000.0
    assert ctx["logistics_cost_status"] == "RANGE"
    assert ctx["lower_bound_operator"] is None
    assert ctx["logistics_exceeds_budget"] is False
    assert ctx["within_budget_certain"] is True

    # LOWER_BOUND strict ">" at boundary -> certainly exceeds budget, never claims within_budget_certain=True
    lb_strict = compute_activity_budget_context(
        total_budget=2_700_000,
        party_size=6,
        logistics={
            "transportation": [],
            "accommodations": [
                {
                    "accommodation_id": "s1",
                    "name": "Resort LB",
                    "guest_count": 6,
                    "room_count": 3,
                    "room_capacity": 2,
                    "total_cost": None,
                    "total_cost_min": 2_700_000.0,
                    "total_cost_max": None,
                    "cost_status": "LOWER_BOUND",
                    "lower_bound_operator": ">",
                    "booking_status": "NOT_BOOKED",
                }
            ],
        },
    )
    assert lb_strict["logistics_cost_status"] == "LOWER_BOUND"
    assert lb_strict["lower_bound_operator"] == ">"
    assert lb_strict["logistics_exceeds_budget"] is True
    assert lb_strict["within_budget_certain"] is False
    assert lb_strict["remaining_max_vnd"] == 0.0

    # LOWER_BOUND non-strict ">=" at boundary -> unbounded upper, within_budget_certain=None (NOT True, NOT False)
    lb_nonstrict = compute_activity_budget_context(
        total_budget=2_700_000,
        party_size=6,
        logistics={
            "transportation": [],
            "accommodations": [
                {
                    "accommodation_id": "s1",
                    "name": "Resort LB",
                    "guest_count": 6,
                    "room_count": 3,
                    "room_capacity": 2,
                    "total_cost": None,
                    "total_cost_min": 2_700_000.0,
                    "total_cost_max": None,
                    "cost_status": "LOWER_BOUND",
                    "lower_bound_operator": ">=",
                    "booking_status": "NOT_BOOKED",
                }
            ],
        },
    )
    assert lb_nonstrict["logistics_cost_status"] == "LOWER_BOUND"
    assert lb_nonstrict["lower_bound_operator"] == ">="
    assert lb_nonstrict["logistics_exceeds_budget"] is False
    assert lb_nonstrict["within_budget_certain"] is None
    assert lb_nonstrict["remaining_min_vnd"] is None

    # INSUFFICIENT_DATA stay -> never treated as 0 VND, within_budget_certain is None
    insuff = compute_activity_budget_context(
        total_budget=5_000_000,
        party_size=6,
        logistics={
            "transportation": [],
            "accommodations": [
                {
                    "accommodation_id": "s_unk",
                    "name": "Homestay Thiếu Sức Chứa",
                    "guest_count": 6,
                    "room_count": None,
                    "room_capacity": None,
                    "total_cost": None,
                    "total_cost_min": None,
                    "total_cost_max": None,
                    "cost_status": "INSUFFICIENT_DATA",
                    "booking_status": "NOT_BOOKED",
                }
            ],
        },
    )
    assert insuff["logistics_cost_status"] == "INSUFFICIENT_DATA"
    assert insuff["has_unknown_logistics_costs"] is True
    assert insuff["logistics_max_vnd"] is None
    assert insuff["remaining_min_vnd"] is None
    assert insuff["within_budget_certain"] is None

    # Zero budget with active logistics -> exceeded, remaining 0, shortfall == logistics_min
    zero_b = compute_activity_budget_context(
        total_budget=0,
        party_size=4,
        logistics=_range_logistics(),
    )
    assert zero_b["total_trip_budget_vnd"] == 0.0
    assert zero_b["logistics_exceeds_budget"] is True
    assert zero_b["shortfall_min_vnd"] == 2_920_000.0
    assert zero_b["remaining_min_vnd"] == 0.0
    assert zero_b["remaining_max_vnd"] == 0.0
    assert zero_b["within_budget_certain"] is False

    # Logistics exceeds tight budget (2.5M < 2.92M)
    tight = compute_activity_budget_context(
        total_budget=2_500_000,
        party_size=4,
        logistics=_range_logistics(),
    )
    assert tight["logistics_exceeds_budget"] is True
    assert tight["shortfall_min_vnd"] == 420_000.0
    assert tight["remaining_min_vnd"] == 0.0
    assert tight["remaining_max_vnd"] == 0.0
    assert tight["within_budget_certain"] is False


@pytest.mark.parametrize("model", ["gemini-2.5-flash", "gemini-3-flash-preview"])
def test_t18_serialized_gemini_payload_includes_activity_budget_and_sanitized_logistics(monkeypatch, model):
    """T18 & R01/R02: Inspect the exact serialized HTTP payload sent to mock Gemini (and verify PII is stripped)."""
    logistics = _range_logistics()
    activity_budget = compute_activity_budget_context(total_budget=6_000_000, party_size=4, logistics=logistics)
    logi_summary = build_logistics_summary_for_ai(logistics)
    # Inject synthetic sensitive fields into logistics_summary to verify defensive allowlist sanitization in planning_service
    noisy_summary = {
        "transportation": [{**logi_summary["transportation"][0], "booking_reference": "LEAK-REF-1", "phone": "0909000111"}],
        "accommodations": [{**logi_summary["accommodations"][0], "notes": "LEAK-CCCD-999999"}],
    }

    monkeypatch.setattr(service.settings, "GEMINI_MODEL", model)
    captured_payloads: list[dict] = []

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert ("thinkingConfig" in body["generationConfig"]) == model.startswith("gemini-3")
        user_payload = json.loads(body["contents"][0]["parts"][0]["text"])
        captured_payloads.append(user_payload)
        return _gemini(
            _draft(
                [],
                [_stop("p_free", "08:00", "09:30")],
                [_stop("p_cafe", "08:30", "10:00")],
            )
        )

    _mock_gemini(monkeypatch, handle)
    context = {
        "origin_city": "TP.HCM",
        "destination_city": "Đà Lạt",
        "start_date": "2027-03-10",
        "end_date": "2027-03-12",
        "number_of_days": 3,
        "party_size": 4,
        "total_budget_vnd": 6_000_000.0,
        "remaining_budget_for_activities_vnd": activity_budget["remaining_max_vnd"],
        "activity_budget_vnd": activity_budget,
        "logistics_summary": noisy_summary,
        "transport_only_days": [1],
        "activity_windows": [
            {"day_number": 2, "start_time": "06:30", "end_time": "14:00"},
            {"day_number": 3, "start_time": "07:00", "end_time": "11:15"},
        ],
        "places": [
            {"id": "p_free", "name": "Công viên", "category": "nature", "open_time": "06:00", "close_time": "20:00", "ticket_price": 0, "verification_status": "verified"},
            {"id": "p_cafe", "name": "Quán Cà Phê", "category": "cafe", "open_time": "07:00", "close_time": "21:00", "ticket_price": 50000, "verification_status": "verified"},
        ],
    }

    res = asyncio.run(
        service.generate_plan(
            context,
            allowed_place_ids={"p_free", "p_cafe"},
            expected_days=3,
        )
    )
    assert res.status == "draft"
    assert res.plan.days[0].stops == []
    assert len(captured_payloads) == 1

    sent = captured_payloads[0]
    assert sent["total_budget_vnd"] == 6_000_000.0
    assert sent["remaining_budget_for_activities_vnd"] == 3_080_000.0
    assert sent["activity_budget_vnd"]["remaining_min_vnd"] == 1_900_000.0
    assert sent["activity_budget_vnd"]["remaining_max_vnd"] == 3_080_000.0
    assert sent["activity_budget_vnd"]["logistics_cost_status"] == "RANGE"
    assert sent["transport_only_days"] == [1]
    assert sent["logistics_summary"]["transportation"][0]["meeting_at"] == "2027-03-10T22:30:00+07:00"
    assert sent["logistics_summary"]["accommodations"][0]["checkin_at"] == "2027-03-11T14:00:00+07:00"
    serialized_raw = json.dumps(sent, ensure_ascii=False)
    assert "LEAK-REF-1" not in serialized_raw
    assert "0909000111" not in serialized_raw
    assert "LEAK-CCCD-999999" not in serialized_raw


def test_r06_rejects_over_budget_gemini_draft_and_transport_only_violations(monkeypatch):
    """R06 & R01: Gemini returning paid activities over remaining activity budget or stops on transport-only day -> 502."""
    places = [
        {"id": "p_exp", "name": "Khu Du Lịch Đắt", "category": "sightseeing", "open_time": "07:00", "close_time": "20:00", "ticket_price": 1_000_000, "verification_status": "verified"},
        {"id": "p_free", "name": "Hồ Công Cộng", "category": "nature", "open_time": "07:00", "close_time": "20:00", "ticket_price": 0, "verification_status": "verified"},
    ]
    ab = compute_activity_budget_context(total_budget=6_000_000, party_size=4, logistics=_range_logistics())
    base_ctx = {
        "start_date": "2027-03-10",
        "party_size": 4,
        "total_budget_vnd": 6_000_000.0,
        "remaining_budget_for_activities_vnd": ab["remaining_max_vnd"],
        "activity_budget_vnd": ab,
        "transport_only_days": [1],
        "activity_windows": [
            {"day_number": 2, "start_time": "08:00", "end_time": "13:00"},
            {"day_number": 3, "start_time": "08:00", "end_time": "11:00"},
        ],
        "places": places,
    }

    # 1. Paid stop costs 1M * 4 = 4M > remaining_max_vnd (3.08M) -> 502
    _mock_gemini(monkeypatch, lambda _: _gemini(_draft([], [_stop("p_exp", "08:30", "10:00")], [_stop("p_free", "08:30", "10:00")])))
    with pytest.raises(HTTPException) as err1:
        asyncio.run(service.generate_plan(base_ctx, allowed_place_ids={"p_exp", "p_free"}, expected_days=3))
    assert err1.value.status_code == 502

    # 2. Stop placed on transport-only day 1 -> 502
    _mock_gemini(monkeypatch, lambda _: _gemini(_draft([_stop("p_free", "08:30", "09:30")], [_stop("p_free", "08:30", "10:00")], [_stop("p_free", "08:30", "10:00")])))
    with pytest.raises(HTTPException) as err2:
        asyncio.run(service.generate_plan(base_ctx, allowed_place_ids={"p_exp", "p_free"}, expected_days=3))
    assert err2.value.status_code == 502

    # 3. Missing required place -> 502
    _mock_gemini(monkeypatch, lambda _: _gemini(_draft([], [_stop("p_free", "08:30", "10:00")], [_stop("p_free", "08:30", "10:00")])))
    with pytest.raises(HTTPException) as err3:
        asyncio.run(
            service.generate_plan(
                base_ctx,
                allowed_place_ids={"p_exp", "p_free"},
                required_place_ids={"p_exp"},
                expected_days=3,
            )
        )
    assert err3.value.status_code == 502

    # 4. Wrong number of days -> 502
    _mock_gemini(monkeypatch, lambda _: _gemini(_draft([], [_stop("p_free", "08:30", "10:00")])))
    with pytest.raises(HTTPException) as err4:
        asyncio.run(service.generate_plan(base_ctx, allowed_place_ids={"p_free"}, expected_days=3))
    assert err4.value.status_code == 502


def test_r04_combined_budget_feasibility_no_double_counting_and_pr33_checks():
    """R04 + PR #33 coverage: combined logistics+activity budget, managed stay not double-counted, unknown != closed, 24:00 delay."""
    managed_stay = {
        "id": "homestay_001",
        "name": "Homestay Mẫu",
        "category": "homestay",
        "open_time": "00:00",
        "close_time": "23:59",
        "ticket_price": 500_000,
        "is_indoor": True,
        "latitude": 11.94,
        "longitude": 108.44,
        "verification_status": "verified",
    }
    museum = {
        "id": "m1",
        "name": "Bảo tàng",
        "category": "culture",
        "open_time": "08:00",
        "close_time": "17:00",
        "ticket_price": 100_000,
        "avg_duration_mins": 90,
        "is_indoor": True,
        "latitude": 11.95,
        "longitude": 108.45,
        "verification_status": "verified",
    }
    unknown_hours_place = {
        "id": "u1",
        "name": "Quán Chưa Rõ Giờ",
        "category": "cafe",
        "open_time": None,
        "close_time": None,
        "ticket_price": 0,
        "is_indoor": True,
        "latitude": 11.951,
        "longitude": 108.451,
        "verification_status": "verified",
    }

    async def fast_route(a, b, mode="driving"):
        return {"distance_km": 1.2, "duration_mins": 10, "verified": True, "traffic_status": "NORMAL"}

    # Managed homestay repeated across Day 1 and Day 2 must NOT double-count its 500k price when in managed_accommodation_place_ids
    rep_ok = asyncio.run(
        check_plan_feasibility(
            [
                [_stop("homestay_001", "08:00", "08:30"), _stop("m1", "09:00", "10:30")],
                [_stop("homestay_001", "08:00", "08:30"), _stop("u1", "09:00", "10:00")],
            ],
            {"homestay_001": managed_stay, "m1": museum, "u1": unknown_hours_place},
            start_date=date(2027, 3, 11),
            total_budget=6_000_000,
            party_size=4,
            route_provider=fast_route,
            hard_constraints={
                "has_logistics_budget": True,
                "logistics_min_cost": 2_920_000,
                "logistics_max_cost": 4_100_000,
                "managed_accommodation_place_ids": ["homestay_001"],
            },
        )
    )
    assert rep_ok.feasible is True
    assert rep_ok.estimated_cost == 400_000.0  # Only 4 * 100k museum, NOT homestay!
    # Unknown hours yields warning, NOT closed issue!
    assert any("chưa xác minh giờ mở cửa" in w for w in rep_ok.warnings)
    assert rep_ok.verified is False

    # Same-day duplicate lodging MUST fail
    rep_same_day = asyncio.run(
        check_plan_feasibility(
            [[_stop("homestay_001", "08:00", "09:00"), _stop("homestay_001", "11:00", "12:00")]],
            {"homestay_001": managed_stay},
            start_date=date(2027, 3, 11),
            total_budget=6_000_000,
            party_size=1,
            route_provider=fast_route,
        )
    )
    assert rep_same_day.feasible is False

    # Very short visit duration (10 mins for 90-min museum) emits warning without blocking feasibility
    rep_short = asyncio.run(
        check_plan_feasibility(
            [[_stop("m1", "09:00", "09:10")]],
            {"m1": museum},
            start_date=date(2027, 3, 11),
            total_budget=1_000_000,
            party_size=1,
            route_provider=fast_route,
        )
    )
    assert rep_short.feasible is True
    assert any("ngắn hơn nhiều" in w for w in rep_short.warnings)

    # Combined logistics + activity cost exceeding total_budget fails feasibility
    rep_over = asyncio.run(
        check_plan_feasibility(
            [[_stop("m1", "09:00", "10:30")]],
            {"m1": museum},
            start_date=date(2027, 3, 11),
            total_budget=3_000_000,
            party_size=4,
            route_provider=fast_route,
            hard_constraints={
                "has_logistics_budget": True,
                "logistics_min_cost": 2_920_000,
                "logistics_max_cost": 4_100_000,
                "managed_accommodation_place_ids": ["homestay_001"],
            },
        )
    )
    assert rep_over.feasible is False
    assert any("vượt ngân sách" in i.casefold() for i in rep_over.issues)

    # PR #33 delay schedule 24:00 boundary & windows_by_day rejection with zero mutation
    late_place = {**museum, "open_time": "08:00", "close_time": "23:59"}
    row = {"id": "a", "day_number": 2, "order_index": 1, "place_id": "m1", "start_time": "21:15", "end_time": "22:15", "status": "PENDING"}
    second = {**row, "id": "b", "order_index": 2, "start_time": "22:25", "end_time": "23:00"}
    updates, _ = propose_delayed_schedule([row], "a", 21 * 60 + 20, {"m1": late_place}, daily_end="24:00")
    assert updates and updates[0]["end_time"] == "22:20"
    blocked, warnings = propose_delayed_schedule(
        [row, second],
        "a",
        21 * 60 + 20,
        {"m1": late_place},
        windows_by_day={2: [(20 * 60, 23 * 60)]},
    )
    assert blocked == []
    assert any("khung rảnh" in w for w in warnings)
    assert row["start_time"] == "21:15"


@pytest.mark.parametrize("price", [None, 0])
def test_deficit_draft_requires_proven_free_activities(price):
    from app.api.trip_routes import _require_draft_feasible
    from app.modules.planning.json_schemas import PlanDraft

    plan = PlanDraft.model_validate(_draft([_stop("visit")])["plan"])
    places = {"visit": {"id": "visit", "name": "Gallery", "ticket_price": price,
                        "is_indoor": True, "verification_status": "verified"}}
    report = asyncio.run(check_plan_feasibility(
        [[_stop("visit")]], places, start_date=date(2027, 3, 11), total_budget=100_000,
        party_size=1, hard_constraints={"has_logistics_budget": True,
                                        "logistics_min_cost": 150_000, "logistics_max_cost": 150_000},
    ))
    assert not report.feasible
    kwargs = dict(plan=plan, selected_snaps=places, activity_budget={"logistics_exceeds_budget": True})
    if price is None:
        with pytest.raises(HTTPException) as err:
            _require_draft_feasible(report, **kwargs)
        assert err.value.status_code == 422
    else:
        _require_draft_feasible(report, **kwargs)
