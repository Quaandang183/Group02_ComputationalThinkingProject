"""BE05.2 Group A regression tests — Weekly opening hours (A01–A12)."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from app.database.models import Place
from app.database.seed import map_place_record
from app.modules.planning.opening_hours_service import (
    available_intervals_for_day,
    evaluate_opening_hours,
    find_open_slot_for_day,
    summarize_day_opening_hours,
)

RAW_CATALOG_PATH = Path(__file__).resolve().parents[1] / "app" / "database" / "raw_data" / "dalat_places_cleaned.json"


def _load_real_place_into_db(db_session, place_id: str) -> Place:
    raw = json.loads(RAW_CATALOG_PATH.read_text(encoding="utf-8"))
    now = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
    mapped = next(m for r in raw if (m := map_place_record(r, now))["id"] == place_id)
    row = Place(**{k: v for k, v in mapped.items() if hasattr(Place, k)})
    db_session.add(row)
    db_session.commit()
    db_session.expire_all()
    persisted = db_session.get(Place, place_id)
    assert persisted is not None
    return persisted


# A01. Normal open day
def test_a01_normal_open_day():
    place = {
        "id": "p_normal",
        "name": "Quán Bình Thường",
        "opening_schedule": {
            "status": "daily_single_shift",
            "shifts": [{"open": "08:00", "close": "17:00", "overnight": False}],
        },
    }
    res_ok = evaluate_opening_hours(place, "09:00", "11:00", visit_date=date(2026, 6, 1))
    assert res_ok.status == "OPEN"
    assert res_ok.fits is True
    assert res_ok.source == "opening_schedule"

    res_early = evaluate_opening_hours(place, "07:30", "09:00", visit_date=date(2026, 6, 1))
    assert res_early.status == "CLOSED"
    assert res_early.fits is False
    assert res_early.reason and "08:00–17:00" in res_early.reason


# A02. Closed day — NEVER falls back to legacy open_time/close_time
def test_a02_closed_day_never_falls_back_to_legacy():
    place = {
        "id": "p_closed_tue",
        "name": "Quán Nghỉ Thứ Ba",
        "open_time": "08:00",
        "close_time": "17:00",
        "opening_schedule": {
            "status": "weekly_variable",
            "days": {
                "mon": {"state": "OPEN", "closed": False, "shifts": [{"open": "08:00", "close": "17:00", "overnight": False}]},
                "tue": {"state": "CLOSED", "closed": True, "shifts": []},
            },
        },
    }
    tuesday = date(2026, 6, 2)  # Tuesday
    assert tuesday.weekday() == 1
    res = evaluate_opening_hours(place, "09:00", "10:00", visit_date=tuesday)
    assert res.status == "CLOSED"
    assert res.fits is False
    assert res.day_status == "CLOSED"
    assert res.day_code == "tue"
    assert "Thứ Ba" in (res.reason or "")
    assert available_intervals_for_day(place, tuesday) == []


# A03. Multiple shifts in one day
def test_a03_multiple_shifts():
    place = {
        "id": "p_multi",
        "name": "Quán Hai Ca",
        "opening_schedule": {
            "status": "daily_multi_shift",
            "shifts": [
                {"open": "08:00", "close": "12:00", "overnight": False},
                {"open": "14:00", "close": "18:00", "overnight": False},
            ],
        },
    }
    assert evaluate_opening_hours(place, "08:30", "11:30", visit_date=date(2026, 6, 1)).fits is True
    assert evaluate_opening_hours(place, "14:00", "17:30", visit_date=date(2026, 6, 1)).fits is True


# A04. Break between two shifts is rejected
def test_a04_break_between_two_shifts_rejected():
    place = {
        "id": "p_multi",
        "name": "Quán Hai Ca",
        "opening_schedule": {
            "status": "daily_multi_shift",
            "shifts": [
                {"open": "08:00", "close": "12:00", "overnight": False},
                {"open": "14:00", "close": "18:00", "overnight": False},
            ],
        },
    }
    res_span = evaluate_opening_hours(place, "11:30", "14:30", visit_date=date(2026, 6, 1))
    assert res_span.fits is False
    assert res_span.status == "CLOSED"

    res_in_break = evaluate_opening_hours(place, "12:15", "13:45", visit_date=date(2026, 6, 1))
    assert res_in_break.fits is False


# A05. Overnight shift
def test_a05_overnight_shift():
    place = {
        "id": "p_night",
        "name": "Chợ Đêm",
        "opening_schedule": {
            "status": "daily_single_shift",
            "shifts": [{"open": "18:00", "close": "02:00", "overnight": True}],
        },
    }
    res_cross = evaluate_opening_hours(place, "23:00", "01:00", visit_date=date(2026, 6, 1))
    assert res_cross.fits is True
    assert res_cross.status == "OPEN"

    res_late_evening = evaluate_opening_hours(place, "19:00", "23:30", visit_date=date(2026, 6, 1))
    assert res_late_evening.fits is True

    res_past_close = evaluate_opening_hours(place, "23:30", "02:30", visit_date=date(2026, 6, 1))
    assert res_past_close.fits is False


# A06. Overnight shift continuing from previous day
def test_a06_previous_day_overnight_continuation():
    place = {
        "id": "p_bar",
        "name": "Bar Đêm",
        "opening_schedule": {
            "status": "weekly_variable",
            "days": {
                "mon": {"state": "OPEN", "closed": False, "shifts": [{"open": "18:00", "close": "02:00", "overnight": True}]},
                "tue": {"state": "CLOSED", "closed": True, "shifts": []},
                "wed": {"state": "OPEN", "closed": False, "shifts": [{"open": "10:00", "close": "22:00", "overnight": False}]},
            },
        },
    }
    tuesday = date(2026, 6, 2)  # Day after Monday's 18:00-02:00 shift
    res_early = evaluate_opening_hours(place, "01:00", "01:30", visit_date=tuesday)
    assert res_early.fits is True
    assert res_early.status == "OPEN"

    # Past 02:00 on Tuesday (when Tuesday itself is CLOSED) must be rejected.
    res_after = evaluate_opening_hours(place, "02:00", "03:00", visit_date=tuesday)
    assert res_after.fits is False
    assert res_after.status == "CLOSED"

    # On Wednesday 01:00-01:30 (Tuesday was CLOSED, no overnight tail) must be rejected.
    wednesday = date(2026, 6, 3)
    res_wed_early = evaluate_opening_hours(place, "01:00", "01:30", visit_date=wednesday)
    assert res_wed_early.fits is False


# A07. Open 24h
def test_a07_open_24h():
    place = {
        "id": "p_24h",
        "name": "Quảng Trường Lâm Viên",
        "opening_schedule": {"status": "open_24h", "days": {}},
    }
    res = evaluate_opening_hours(place, "23:00", "24:00", visit_date=date(2026, 6, 1))
    assert res.fits is True
    assert res.is_24h is True
    summary = summarize_day_opening_hours(place, date(2026, 6, 1))
    assert summary["display"] == "Mở cửa cả ngày"


# A08. Missing schedule & missing weekday in weekly map
def test_a08_missing_schedule_and_missing_weekday():
    empty_place = {"id": "p_empty", "name": "Thiếu Giờ"}
    res_empty = evaluate_opening_hours(empty_place, "09:00", "10:00", visit_date=date(2026, 6, 1))
    assert res_empty.status == "UNKNOWN"
    assert res_empty.fits is None
    assert available_intervals_for_day(empty_place, date(2026, 6, 1)) is None

    # Weekly map missing Wednesday must NOT fall back to legacy open/close or copy another day.
    partial_week = {
        "id": "p_partial",
        "name": "Thiếu Thứ Tư",
        "open_time": "08:00",
        "close_time": "17:00",
        "opening_schedule": {
            "status": "weekly_variable",
            "days": {
                "mon": {"state": "OPEN", "closed": False, "shifts": [{"open": "08:00", "close": "17:00", "overnight": False}]},
            },
        },
    }
    res_wed = evaluate_opening_hours(partial_week, "09:00", "10:00", visit_date=date(2026, 6, 3))
    assert res_wed.status == "UNKNOWN"
    assert res_wed.fits is None
    assert "Thứ Tư" in (res_wed.reason or "")


# A09. Malformed schedule & check-in/out-only schedule
@pytest.mark.parametrize(
    "bad_schedule",
    [
        "not-a-dict",
        {"status": "daily_single_shift", "shifts": "broken"},
        {"status": "daily_single_shift", "shifts": [{"open": "25:99", "close": "26:00"}]},
        {"status": "checkin_checkout_only", "raw": "Nhận phòng: 14:00, Trả phòng: 12:00", "days": {}},
        {"status": "temporary_status_only", "raw": "Đang mở cửa", "days": {}},
    ],
)
def test_a09_malformed_and_non_visit_schedules_return_unknown(bad_schedule):
    place = {
        "id": "p_bad",
        "name": "Lịch Lỗi",
        "open_time": "14:00",
        "close_time": "12:00",
        "opening_schedule": bad_schedule,
    }
    res = evaluate_opening_hours(place, "09:00", "10:00", visit_date=date(2026, 6, 1))
    assert res.status == "UNKNOWN"
    assert res.fits is None


# A10. End time exactly at closing time vs extending past close
def test_a10_end_exactly_at_close_time():
    place = {
        "id": "p_exact",
        "name": "Bảo Tàng",
        "open_time": "08:00",
        "close_time": "17:00",
    }
    assert evaluate_opening_hours(place, "16:00", "17:00", visit_date=date(2026, 6, 1)).fits is True
    assert evaluate_opening_hours(place, "16:30", "17:30", visit_date=date(2026, 6, 1)).fits is False


# A11. Real catalog place dalat_ffb6d08e1b (Anna's Coffee House) persisted in SQLite DB
def test_a11_real_annas_coffee_house_closed_tuesday_persisted(db_session):
    place = _load_real_place_into_db(db_session, "dalat_ffb6d08e1b")
    assert place.name == "Anna's Coffee House"

    tuesday = date(2026, 6, 2)
    wednesday = date(2026, 6, 3)

    tue_eval = evaluate_opening_hours(place, "09:00", "10:30", visit_date=tuesday)
    assert tue_eval.status == "CLOSED"
    assert tue_eval.fits is False
    assert tue_eval.day_code == "tue"
    assert summarize_day_opening_hours(place, tuesday)["display"] == "Đóng cửa"
    assert find_open_slot_for_day(place, 60, [(480, 1080)], visit_date=tuesday) is None

    wed_eval = evaluate_opening_hours(place, "09:00", "10:30", visit_date=wednesday)
    assert wed_eval.status == "OPEN"
    assert wed_eval.fits is True
    assert wed_eval.day_code == "wed"
    assert evaluate_opening_hours(place, "16:30", "17:30", visit_date=wednesday).fits is False


# A12. Real catalog place dalat_858c64b109 (Nhà Thờ Chánh Tòa) persisted in SQLite DB
def test_a12_real_cathedral_weekly_shifts_persisted(db_session):
    place = _load_real_place_into_db(db_session, "dalat_858c64b109")
    assert "Nhà Thờ Chánh Tòa" in place.name

    monday = date(2026, 6, 1)
    saturday = date(2026, 6, 6)
    sunday = date(2026, 6, 7)

    # Mon & Sat: two shifts 05:15-06:15 and 17:15-18:15
    for d in (monday, saturday):
        assert evaluate_opening_hours(place, "05:15", "06:15", visit_date=d).fits is True
        assert evaluate_opening_hours(place, "17:15", "18:15", visit_date=d).fits is True
        midday = evaluate_opening_hours(place, "10:00", "11:00", visit_date=d)
        assert midday.fits is False
        assert midday.status == "CLOSED"
        # Alternative open slot finder finds 17:15-18:15 inside daytime window 08:00-20:00
        alt = find_open_slot_for_day(place, 60, [(480, 1200)], visit_date=d)
        assert alt == (17 * 60 + 15, 18 * 60 + 15)

    # Sunday: Open 24h
    sun_eval = evaluate_opening_hours(place, "10:00", "11:00", visit_date=sunday)
    assert sun_eval.fits is True
    assert sun_eval.is_24h is True
    assert summarize_day_opening_hours(place, sunday)["display"] == "Mở cửa cả ngày"
