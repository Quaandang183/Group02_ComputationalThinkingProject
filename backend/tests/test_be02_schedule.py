"""Unit & service-level tests for BE-02 schedule constraints, transport-only days and Gemini validation.

Covers S05, S06, S07, S08, S09, S10, S11, S12, S13, S14, S15, S25, S26, S29, S30
plus legacy DraftDay/PlanDraft context compatibility and buffer non-double-counting.
"""
from __future__ import annotations

import asyncio
import json
from datetime import date

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.modules.planning import json_schemas as schemas
from app.modules.planning import planning_service as service
from app.modules.planning.feasibility_checker import check_plan_feasibility
from app.modules.planning.schedule_constraints import (
    resolve_trip_schedule,
    validate_plan_against_schedule,
    validate_stop_within_schedule,
)

_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _sample_overnight_events() -> list[dict]:
    return [
        {
            "event_id": "meeting-01",
            "event_type": "MEETING",
            "title": "Tập trung tại điểm đón",
            "start_at": "2027-01-10T21:00:00+07:00",
            "end_at": "2027-01-10T21:30:00+07:00",
        },
        {
            "event_id": "bus-01",
            "event_type": "OUTBOUND_TRANSPORT",
            "title": "Di chuyển đến Đà Lạt",
            "start_at": "2027-01-10T22:00:00+07:00",
            "end_at": "2027-01-11T06:00:00+07:00",
        },
        {
            "event_id": "checkin-01",
            "event_type": "HOTEL_CHECKIN",
            "title": "Nhận phòng khách sạn",
            "start_at": "2027-01-11T14:00:00+07:00",
            "end_at": "2027-01-11T15:00:00+07:00",
        },
        {
            "event_id": "return-01",
            "event_type": "RETURN_TRANSPORT",
            "title": "Trở về TP.HCM",
            "start_at": "2027-01-12T15:00:00+07:00",
            "end_at": "2027-01-12T22:00:00+07:00",
        },
    ]


def _gemini_response(payload: dict | str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {
                        "parts": [
                            {"text": payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)}
                        ]
                    },
                }
            ]
        },
    )


def _mock_gemini(monkeypatch, handler):
    monkeypatch.setattr(service.settings, "GEMINI_API_KEY", "mock-be02-key")
    monkeypatch.setattr(
        service.httpx,
        "AsyncClient",
        lambda **kwargs: _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kwargs),
    )


def _places_catalog() -> list[dict]:
    return [
        {
            "id": f"p{i}",
            "name": f"Điểm {i}",
            "category": "culture",
            "open_time": "06:00",
            "close_time": "22:00",
            "ticket_price": 30000,
            "avg_duration_mins": 60,
            "is_indoor": True,
            "verification_status": "verified",
            "latitude": 11.94 + i * 0.001,
            "longitude": 108.44 + i * 0.001,
        }
        for i in range(1, 6)
    ]


def test_s05_overnight_bus_splits_across_two_days_cleanly():
    """S05: Bus departing 22:00 and arriving 06:00 next day splits cleanly with start < end on each day."""
    schedule = resolve_trip_schedule(
        start_date=date(2027, 1, 10),
        end_date=date(2027, 1, 12),
        origin_city="TP.HCM",
        fixed_events=_sample_overnight_events(),
        transport_only_days=[1],
    )
    assert schedule.transport_only_days == (1,)
    assert schedule.day_type(1) == "TRANSPORT_ONLY"
    assert schedule.day_type(2) == "MIXED"
    assert schedule.day_type(3) == "MIXED"

    day1_bus = [s for s in schedule.day_fixed_events(1) if s["event_id"] == "bus-01"][0]
    day2_bus = [s for s in schedule.day_fixed_events(2) if s["event_id"] == "bus-01"][0]
    assert day1_bus["start_time"] == "22:00" and day1_bus["end_time"] == "24:00"
    assert day1_bus["spans_overnight"] is True and day1_bus["continues_next_day"] is True and day1_bus["is_continuation"] is False
    assert day2_bus["start_time"] == "00:00" and day2_bus["end_time"] == "06:00"
    assert day2_bus["spans_overnight"] is True and day2_bus["is_continuation"] is True and day2_bus["continues_next_day"] is False

    # Day 1 has no sightseeing windows; Day 2 has two windows split by HOTEL_CHECKIN; Day 3 ends at 15:00.
    assert schedule.day_activity_windows(1) == []
    assert schedule.day_activity_windows(2) == [
        {"start_time": "06:00", "end_time": "14:00"},
        {"start_time": "15:00", "end_time": "24:00"},
    ]
    assert schedule.day_activity_windows(3) == [{"start_time": "00:00", "end_time": "15:00"}]


def test_s06_s07_s08_s09_stop_window_and_fixed_event_violations_rejected():
    """S06/S07/S08/S09: Reject stops before arrival, after return, during hotel check-in, or spanning two windows."""
    schedule = resolve_trip_schedule(
        start_date=date(2027, 1, 10),
        end_date=date(2027, 1, 12),
        origin_city="TP.HCM",
        fixed_events=_sample_overnight_events(),
    )

    # S06: Activity before destination arrival (Day 2 05:00-06:30, arrives 06:00; and Day 1 10:00-11:00).
    err_s06_day1 = validate_stop_within_schedule(schedule, 1, "10:00", "11:00", place_label="Điểm A")
    err_s06_day2 = validate_stop_within_schedule(schedule, 2, "05:00", "06:30", place_label="Điểm A")
    assert err_s06_day1 is not None and "chỉ di chuyển" in err_s06_day1
    assert err_s06_day2 is not None and "trước khi đến" in err_s06_day2

    # S07: Activity after return bus departure (Day 3 14:30-16:00, return starts 15:00).
    err_s07 = validate_stop_within_schedule(schedule, 3, "14:30", "16:00", place_label="Điểm B")
    assert err_s07 is not None and "chặng trở về" in err_s07

    # S08: Activity overlapping HOTEL_CHECKIN (14:00-15:00 on Day 2).
    err_s08 = validate_stop_within_schedule(schedule, 2, "13:30", "14:30", place_label="Điểm C")
    assert err_s08 is not None and "Nhận phòng khách sạn" in err_s08

    # S09: Activity bridging across two activity windows (13:00-16:00 crosses 14:00-15:00 check-in).
    err_s09 = validate_stop_within_schedule(schedule, 2, "13:00", "16:00", place_label="Điểm D")
    assert err_s09 is not None

    # Also verified via AI feasibility_checker.check_plan_feasibility with Backend activity_windows.
    places = {p["id"]: p for p in _places_catalog()}
    report = asyncio.run(
        check_plan_feasibility(
            [
                [],
                [{"place_id": "p1", "start_time": "13:00", "end_time": "16:00"}],
                [{"place_id": "p2", "start_time": "09:00", "end_time": "10:00"}],
            ],
            places,
            start_date=date(2027, 1, 10),
            total_budget=500000,
            party_size=1,
            hard_constraints={"activity_windows": schedule.flat_activity_windows()},
        )
    )
    assert report.feasible is False
    assert any("khung giờ hoạt động" in issue for issue in report.issues)


def test_s10_overlapping_fixed_events_rejected():
    """S10: Overlapping fixed events raise ValueError / ValidationError."""
    overlapping = [
        {
            "event_id": "ev-1",
            "event_type": "MEETING",
            "title": "Tập trung",
            "start_at": "2027-01-10T20:00:00+07:00",
            "end_at": "2027-01-10T21:30:00+07:00",
        },
        {
            "event_id": "ev-2",
            "event_type": "OUTBOUND_TRANSPORT",
            "title": "Lên xe",
            "start_at": "2027-01-10T21:00:00+07:00",
            "end_at": "2027-01-11T05:00:00+07:00",
        },
    ]
    with pytest.raises(ValueError, match="chồng lấn"):
        resolve_trip_schedule(
            start_date=date(2027, 1, 10),
            end_date=date(2027, 1, 12),
            fixed_events=overlapping,
        )
    with pytest.raises(ValidationError):
        schemas.CreateTripRequest.model_validate({
            "destination": "Đà Lạt",
            "start_date": "2027-01-10",
            "end_date": "2027-01-12",
            "budget": 2000000,
            "fixed_events": overlapping,
        })


@pytest.mark.parametrize("bad_days", [[1, 1], [0], [4], [-1], [True]])
def test_s11_invalid_or_duplicate_transport_only_days_rejected(bad_days):
    """S11: Duplicate or out-of-range transport_only_days are rejected."""
    with pytest.raises(ValueError):
        resolve_trip_schedule(
            start_date=date(2027, 1, 10),
            end_date=date(2027, 1, 12),
            transport_only_days=bad_days,
        )


def test_s12_missing_or_expanded_window_rejected_before_gemini(monkeypatch):
    """S12: Missing active-day window or client window expanding past fixed_events is rejected without calling Gemini."""
    _mock_gemini(monkeypatch, lambda req: pytest.fail("Gemini must not be called for invalid windows"))

    # 1. Schedule engine rejects missing window for Day 3 (never infers Day 3 is transport-only).
    with pytest.raises(ValueError, match="Thiếu khung giờ"):
        resolve_trip_schedule(
            start_date=date(2027, 1, 10),
            end_date=date(2027, 1, 12),
            fixed_events=_sample_overnight_events(),
            client_activity_windows=[
                {"day_number": 2, "start_time": "08:00", "end_time": "12:00"},
            ],
        )

    # 2. Schedule engine rejects client trying to expand window past fixed event (before 06:00 arrival).
    with pytest.raises(ValueError, match="vượt quá giới hạn"):
        resolve_trip_schedule(
            start_date=date(2027, 1, 10),
            end_date=date(2027, 1, 12),
            fixed_events=_sample_overnight_events(),
            client_activity_windows=[
                {"day_number": 2, "start_time": "04:00", "end_time": "12:00"},
                {"day_number": 3, "start_time": "08:00", "end_time": "12:00"},
            ],
        )

    # 3. planning_service rejects missing active day window with HTTP 422 before Gemini call.
    with pytest.raises(HTTPException) as err:
        asyncio.run(
            service.generate_plan(
                {
                    "places": _places_catalog(),
                    "transport_only_days": [1],
                    "activity_windows": [{"day_number": 2, "start_time": "08:00", "end_time": "12:00"}],
                },
                allowed_place_ids={"p1", "p2"},
                expected_days=3,
            )
        )
    assert err.value.status_code == 422


@pytest.mark.parametrize(
    "bad_days",
    [
        # S13: Gemini drops Day 3 (only returns 2 days for a 3-day trip).
        [
            {"day_number": 1, "stops": []},
            {"day_number": 2, "stops": [{"place_id": "p1", "start_time": "08:00", "end_time": "09:00", "ai_reason": "Hợp lý."}]},
        ],
        # S14: Gemini adds a stop onto transport-only Day 1.
        [
            {"day_number": 1, "stops": [{"place_id": "p1", "start_time": "08:00", "end_time": "09:00", "ai_reason": "Sai ngày."}]},
            {"day_number": 2, "stops": [{"place_id": "p2", "start_time": "08:00", "end_time": "09:00", "ai_reason": "Hợp lý."}]},
            {"day_number": 3, "stops": [{"place_id": "p3", "start_time": "08:00", "end_time": "09:00", "ai_reason": "Hợp lý."}]},
        ],
        # S15: Gemini returns an unknown/fabricated place ID.
        [
            {"day_number": 1, "stops": []},
            {"day_number": 2, "stops": [{"place_id": "fake_place_999", "start_time": "08:00", "end_time": "09:00", "ai_reason": "ID giả."}]},
            {"day_number": 3, "stops": [{"place_id": "p2", "start_time": "08:00", "end_time": "09:00", "ai_reason": "Hợp lý."}]},
        ],
        # Extra guard: Gemini leaves active sightseeing Day 2 empty.
        [
            {"day_number": 1, "stops": []},
            {"day_number": 2, "stops": []},
            {"day_number": 3, "stops": [{"place_id": "p2", "start_time": "08:00", "end_time": "09:00", "ai_reason": "Hợp lý."}]},
        ],
    ],
    ids=["S13-dropped-day", "S14-stop-on-transport-day", "S15-unknown-place-id", "empty-sightseeing-day"],
)
def test_s13_s14_s15_gemini_invalid_outputs_rejected(monkeypatch, bad_days):
    """S13/S14/S15: planning_service rejects dropped days, stops on transport-only days, and unknown IDs."""
    _mock_gemini(monkeypatch, lambda req: _gemini_response({"status": "draft", "plan": {"days": bad_days}, "failure": None}))
    context = {
        "places": _places_catalog(),
        "transport_only_days": [1],
        "activity_windows": [
            {"day_number": 2, "start_time": "06:00", "end_time": "24:00"},
            {"day_number": 3, "start_time": "00:00", "end_time": "15:00"},
        ],
    }
    with pytest.raises(HTTPException) as err:
        asyncio.run(
            service.generate_plan(
                context,
                allowed_place_ids={"p1", "p2", "p3"},
                expected_days=3,
            )
        )
    assert err.value.status_code == 502


def test_s25_cross_month_and_cross_year_schedule_dates():
    """S25: Trips crossing month-end and year-end compute exact calendar dates and overnight segments."""
    # Cross-month: Jan 30 -> Feb 2 (4 days)
    cross_month = resolve_trip_schedule(
        start_date=date(2027, 1, 30),
        end_date=date(2027, 2, 2),
        fixed_events=[
            {
                "event_id": "bus-month",
                "event_type": "OUTBOUND_TRANSPORT",
                "title": "Xe đêm cuối tháng",
                "start_at": "2027-01-31T22:00:00+07:00",
                "end_at": "2027-02-01T06:00:00+07:00",
            }
        ],
    )
    assert cross_month.days_count == 4
    assert cross_month.transport_only_days == (1, 2)
    assert cross_month.day_fixed_events(2)[0]["date"] == "2027-01-31"
    assert cross_month.day_fixed_events(3)[0]["date"] == "2027-02-01"
    assert cross_month.day_activity_windows(3) == [{"start_time": "06:00", "end_time": "24:00"}]

    # Cross-year: Dec 31, 2026 -> Jan 2, 2027 (3 days)
    cross_year = resolve_trip_schedule(
        start_date=date(2026, 12, 31),
        end_date=date(2027, 1, 2),
        fixed_events=[
            {
                "event_id": "bus-nye",
                "event_type": "OUTBOUND_TRANSPORT",
                "title": "Xe đêm giao thừa",
                "start_at": "2026-12-31T22:30:00+07:00",
                "end_at": "2027-01-01T05:30:00+07:00",
            }
        ],
    )
    assert cross_year.days_count == 3
    assert cross_year.transport_only_days == (1,)
    assert cross_year.day_fixed_events(1)[0]["date"] == "2026-12-31"
    assert cross_year.day_fixed_events(2)[0]["date"] == "2027-01-01"
    assert cross_year.day_activity_windows(2) == [{"start_time": "05:30", "end_time": "24:00"}]


def test_s26_all_transport_only_trip_skips_gemini_and_preserves_days(monkeypatch):
    """S26 (unit): All-transport-only trip never invokes Gemini and creates no fake places."""
    _mock_gemini(monkeypatch, lambda req: pytest.fail("All-transport-only trip must not call Gemini"))
    monkeypatch.setattr(service.settings, "GEMINI_API_KEY", "")

    result = asyncio.run(
        service.generate_plan(
            {"places": _places_catalog(), "transport_only_days": [1, 2], "activity_windows": []},
            allowed_place_ids={"p1", "p2"},
            expected_days=2,
        )
    )
    assert result.status == "draft"
    assert result.plan is not None
    assert len(result.plan.days) == 2
    assert all(d.stops == [] for d in result.plan.days)

    # If a required place was mandated, return clear no_plan without calling Gemini.
    no_plan = asyncio.run(
        service.generate_plan(
            {"places": _places_catalog(), "transport_only_days": [1, 2], "activity_windows": []},
            allowed_place_ids={"p1"},
            required_place_ids={"p1"},
            expected_days=2,
        )
    )
    assert no_plan.status == "no_plan" and no_plan.plan is None


def test_s29_multiple_activity_windows_in_same_day():
    """S29: Multiple windows on one day allow stops inside each window and reject bridging stops."""
    schedule = resolve_trip_schedule(
        start_date=date(2027, 1, 10),
        end_date=date(2027, 1, 10),
        fixed_events=[
            {
                "event_id": "drop-1",
                "event_type": "LUGGAGE_DROP",
                "title": "Gửi hành lý",
                "start_at": "2027-01-10T09:00:00+07:00",
                "end_at": "2027-01-10T09:30:00+07:00",
            },
            {
                "event_id": "checkin-1",
                "event_type": "HOTEL_CHECKIN",
                "title": "Nhận phòng",
                "start_at": "2027-01-10T14:00:00+07:00",
                "end_at": "2027-01-10T15:00:00+07:00",
            },
        ],
    )
    assert schedule.day_activity_windows(1) == [
        {"start_time": "00:00", "end_time": "09:00"},
        {"start_time": "09:30", "end_time": "14:00"},
        {"start_time": "15:00", "end_time": "24:00"},
    ]
    valid_issues = validate_plan_against_schedule(
        [[
            {"place_id": "p1", "start_time": "07:00", "end_time": "08:30"},
            {"place_id": "p2", "start_time": "10:00", "end_time": "12:00"},
            {"place_id": "p3", "start_time": "16:00", "end_time": "18:00"},
        ]],
        schedule,
    )
    assert valid_issues == []

    bridging_issues = validate_plan_against_schedule(
        [[{"place_id": "p1", "start_time": "13:00", "end_time": "16:00"}]],
        schedule,
    )
    assert len(bridging_issues) == 1


def test_s30_boundary_touching_events_and_windows_no_false_conflict():
    """S30: Events starting at 00:00, ending at 24:00, touching adjacent events, or stops at exact edges have zero false conflicts."""
    schedule = resolve_trip_schedule(
        start_date=date(2027, 1, 10),
        end_date=date(2027, 1, 11),
        fixed_events=[
            {
                "event_id": "ev-start-boundary",
                "event_type": "OUTBOUND_TRANSPORT",
                "title": "Chuyến đi từ 00:00",
                "start_at": "2027-01-10T00:00:00+07:00",
                "end_at": "2027-01-10T06:00:00+07:00",
            },
            {
                "event_id": "ev-touch-1",
                "event_type": "TRANSFER",
                "title": "Trung chuyển liền kề",
                "start_at": "2027-01-10T06:00:00+07:00",
                "end_at": "2027-01-10T06:30:00+07:00",
            },
            {
                "event_id": "ev-end-boundary",
                "event_type": "RETURN_TRANSPORT",
                "title": "Chuyến về kết thúc 24:00",
                "start_at": "2027-01-11T18:00:00+07:00",
                "end_at": "2027-01-12T00:00:00+07:00",
            },
        ],
    )
    assert schedule.day_activity_windows(1) == [{"start_time": "06:30", "end_time": "24:00"}]
    assert schedule.day_activity_windows(2) == [{"start_time": "00:00", "end_time": "18:00"}]
    # Exact boundary stops [06:30, 08:00] and [16:00, 18:00] must pass without false conflict.
    assert validate_stop_within_schedule(schedule, 1, "06:30", "08:00") is None
    assert validate_stop_within_schedule(schedule, 2, "16:00", "18:00") is None
    # 24:00 must never be allowed as a start_time.
    with pytest.raises(ValidationError):
        schemas.ActivityWindowInput.model_validate({"day_number": 1, "start_time": "24:00", "end_time": "24:00"})


def test_draft_day_legacy_rejection_vs_backend_context_and_single_buffer_application():
    """Legacy DraftDay rejects empty stops without context; explicit event buffer is applied once."""
    with pytest.raises(ValidationError):
        schemas.DraftDay.model_validate({"day_number": 1, "stops": []})

    ok_day = schemas.DraftDay.model_validate(
        {"day_number": 1, "stops": []},
        context={"transport_only_days": {1}},
    )
    assert ok_day.stops == []

    # Buffer is applied once (30 mins after 06:00 arrival -> 06:30, NOT 07:00).
    schedule = resolve_trip_schedule(
        start_date=date(2027, 1, 10),
        end_date=date(2027, 1, 10),
        fixed_events=[
            {
                "event_id": "bus-buf",
                "event_type": "OUTBOUND_TRANSPORT",
                "title": "Xe đến Đà Lạt",
                "start_at": "2027-01-10T00:00:00+07:00",
                "end_at": "2027-01-10T06:00:00+07:00",
                "buffer_after_mins": 30,
            }
        ],
    )
    assert schedule.day_activity_windows(1) == [{"start_time": "06:30", "end_time": "24:00"}]
