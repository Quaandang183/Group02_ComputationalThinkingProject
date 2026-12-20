"""BE05.2 Feasibility, 4-state Weather, GPS validation & Reranker tests."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone

from app.api.trip_routes import _PlaceSnapshot
from app.database.models import Place
from app.modules.planning.feasibility_checker import (
    _coordinates,
    check_plan_feasibility,
    propose_delayed_schedule,
)
from app.modules.recommendation.reranker import shortlist_plan_places


async def _verified_route(origin, destination, mode="driving"):
    return {
        "distance_km": 2.5,
        "duration_mins": 10,
        "source": "tomtom_routes",
        "verified": True,
        "traffic_status": "NORMAL",
        "traffic_delay_mins": 0,
    }


def test_place_snapshot_preserves_all_be051_metadata_without_mutation(db_session):
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    place = Place(
        id="snap_meta_1",
        name="Cà Phê Sương Sớm",
        city="Đà Lạt",
        category="Cà phê",
        latitude=11.94,
        longitude=108.44,
        open_time=None,
        close_time=None,
        opening_hours_raw="Thứ Ba Đóng cửa",
        opening_schedule={"status": "weekly_variable", "days": {"tue": {"state": "CLOSED", "closed": True, "shifts": []}}},
        ticket_price=65000.0,
        price_metadata={"price_min": 65000, "price_max": 65000, "unit": "per_person", "price_type": "estimated_per_person", "operator": "="},
        weather_suitability="Cả hai",
        is_indoor=True,
        avg_duration_mins=60,
        source_type="google_maps_enriched",
        verified_at=now,
        verification_status="verified",
    )
    db_session.add(place)
    db_session.commit()

    snap = _PlaceSnapshot.from_orm(place)
    assert snap.opening_hours_raw == "Thứ Ba Đóng cửa"
    assert snap.opening_schedule["status"] == "weekly_variable"
    assert snap.price_metadata["unit"] == "per_person"
    assert snap.weather_suitability == "Cả hai"
    assert snap.is_indoor is True
    assert snap.avg_duration_mins == 60
    assert snap.source_type == "google_maps_enriched"
    assert snap.verified_at is not None

    # Mutating snapshot dict copy must never mutate the ORM object.
    snap.opening_schedule["status"] = "mutated"
    assert place.opening_schedule["status"] == "weekly_variable"


def test_feasibility_weekly_closed_tuesday_vs_open_wednesday():
    anna = {
        "id": "anna",
        "name": "Anna's Coffee House",
        "latitude": 11.94,
        "longitude": 108.44,
        "open_time": None,
        "close_time": None,
        "opening_schedule": {
            "status": "weekly_variable",
            "days": {
                "tue": {"state": "CLOSED", "closed": True, "shifts": []},
                "wed": {"state": "OPEN", "closed": False, "shifts": [{"open": "07:30", "close": "17:00", "overnight": False}]},
            },
        },
        "ticket_price": 65000,
        "price_metadata": {"price_min": 65000, "price_max": 65000, "unit": "per_person", "price_type": "estimated_per_person", "operator": "="},
        "is_indoor": True,
        "weather_suitability": "Cả hai",
        "verification_status": "verified",
    }
    tuesday = date(2026, 6, 2)
    wednesday = date(2026, 6, 3)

    rep_tue = asyncio.run(
        check_plan_feasibility(
            [[{"place_id": "anna", "start_time": "09:00", "end_time": "10:30"}]],
            {"anna": anna},
            start_date=tuesday,
            total_budget=1000000,
            party_size=2,
            route_provider=_verified_route,
        )
    )
    assert rep_tue.feasible is False
    assert any("Thứ Ba" in i or "đóng cửa" in i.lower() for i in rep_tue.issues)

    rep_wed = asyncio.run(
        check_plan_feasibility(
            [[{"place_id": "anna", "start_time": "09:00", "end_time": "10:30"}]],
            {"anna": anna},
            start_date=wednesday,
            total_budget=1000000,
            party_size=2,
            route_provider=_verified_route,
        )
    )
    assert rep_wed.feasible is True
    assert rep_wed.estimated_cost == 130000.0


def test_feasibility_cathedral_suggests_open_shift_when_midday_closed():
    cathedral = {
        "id": "cathedral",
        "name": "Nhà Thờ Chánh Tòa",
        "latitude": 11.936,
        "longitude": 108.437,
        "opening_schedule": {
            "status": "weekly_variable",
            "days": {
                "mon": {
                    "state": "OPEN",
                    "closed": False,
                    "shifts": [
                        {"open": "05:15", "close": "06:15", "overnight": False},
                        {"open": "17:15", "close": "18:15", "overnight": False},
                    ],
                },
                "sun": {"state": "OPEN", "closed": False, "open_24h": True, "shifts": [{"open": "00:00", "close": "23:59", "overnight": False}]},
            },
        },
        "ticket_price": 0,
        "is_indoor": True,
        "weather_suitability": "Trong nhà",
        "verification_status": "verified",
    }
    rep_mon = asyncio.run(
        check_plan_feasibility(
            [[{"place_id": "cathedral", "start_time": "10:00", "end_time": "11:00"}]],
            {"cathedral": cathedral},
            start_date=date(2026, 6, 1),  # Monday
            total_budget=500000,
            party_size=2,
            daily_start="08:00",
            daily_end="20:00",
            route_provider=_verified_route,
        )
    )
    assert rep_mon.feasible is False
    assert any("17:15–18:15" in w for w in rep_mon.warnings)

    rep_sun = asyncio.run(
        check_plan_feasibility(
            [[{"place_id": "cathedral", "start_time": "10:00", "end_time": "11:00"}]],
            {"cathedral": cathedral},
            start_date=date(2026, 6, 7),  # Sunday
            total_budget=500000,
            party_size=2,
            route_provider=_verified_route,
        )
    )
    assert rep_sun.feasible is True


def test_weather_four_states_never_treats_none_as_outdoor():
    day = date(2026, 6, 1)
    rain_forecast = [{"date": day.isoformat(), "available": True, "rain_probability_percent": 85.0}]
    places = {
        "indoor": {"id": "indoor", "name": "Trong Nhà", "latitude": 11.94, "longitude": 108.44, "open_time": "08:00", "close_time": "18:00", "ticket_price": 0, "is_indoor": True, "weather_suitability": "Trong nhà", "verification_status": "verified"},
        "outdoor": {"id": "outdoor", "name": "Ngoài Trời", "latitude": 11.94, "longitude": 108.44, "open_time": "08:00", "close_time": "18:00", "ticket_price": 0, "is_indoor": False, "weather_suitability": "Ngoài trời", "verification_status": "verified"},
        "unknown": {"id": "unknown", "name": "Chưa Rõ Không Gian", "latitude": 11.94, "longitude": 108.44, "open_time": "08:00", "close_time": "18:00", "ticket_price": 0, "is_indoor": None, "weather_suitability": None, "verification_status": "verified"},
    }
    rep_in = asyncio.run(check_plan_feasibility([[{"place_id": "indoor", "start_time": "09:00", "end_time": "10:00"}]], places, start_date=day, total_budget=500000, party_size=1, forecasts=rain_forecast, route_provider=_verified_route))
    assert rep_in.feasible is True and rep_in.verified is True

    rep_out = asyncio.run(check_plan_feasibility([[{"place_id": "outdoor", "start_time": "09:00", "end_time": "10:00"}]], places, start_date=day, total_budget=500000, party_size=1, forecasts=rain_forecast, hard_constraints={"weather_conflicts_are_warnings": True}, route_provider=_verified_route))
    assert any("điểm ngoài trời" in w for w in rep_out.warnings)

    rep_unk = asyncio.run(check_plan_feasibility([[{"place_id": "unknown", "start_time": "09:00", "end_time": "10:00"}]], places, start_date=day, total_budget=500000, party_size=1, forecasts=rain_forecast, hard_constraints={"weather_conflicts_are_warnings": True}, route_provider=_verified_route))
    assert rep_unk.feasible is True
    assert rep_unk.verified is False
    assert any("chưa xác định không gian" in w.lower() for w in rep_unk.warnings)
    assert not any("điểm ngoài trời" in w.lower() for w in rep_unk.warnings)


def test_gps_validation_rejects_null_island_and_half_pairs():
    assert _coordinates({"latitude": 0.0, "longitude": 0.0}) is None
    assert _coordinates({"latitude": 11.94, "longitude": None}) is None
    assert _coordinates({"latitude": True, "longitude": 108.44}) is None
    assert _coordinates({"latitude": 11.94, "longitude": 108.44}) == (11.94, 108.44)

    # Route between a valid-GPS place and a missing-GPS place must stay unverified with warning.
    p1 = {"id": "p1", "name": "Có GPS", "latitude": 11.94, "longitude": 108.44, "open_time": "08:00", "close_time": "18:00", "ticket_price": 0, "is_indoor": True, "verification_status": "verified"}
    p2 = {"id": "p2", "name": "Thiếu GPS", "latitude": None, "longitude": None, "open_time": "08:00", "close_time": "18:00", "ticket_price": 0, "is_indoor": True, "verification_status": "verified"}
    rep = asyncio.run(
        check_plan_feasibility(
            [[{"place_id": "p1", "start_time": "09:00", "end_time": "10:00"}, {"place_id": "p2", "start_time": "10:30", "end_time": "11:30"}]],
            {"p1": p1, "p2": p2},
            start_date=date(2026, 6, 1),
            total_budget=500000,
            party_size=1,
            route_provider=_verified_route,
        )
    )
    assert rep.feasible is True
    assert rep.verified is False
    assert any("thiếu tọa độ" in w.lower() for w in rep.warnings)


def test_propose_delayed_schedule_respects_weekly_hours():
    cathedral = {
        "id": "cathedral",
        "name": "Nhà Thờ Chánh Tòa",
        "opening_schedule": {
            "status": "weekly_variable",
            "days": {
                "mon": {"state": "OPEN", "closed": False, "shifts": [{"open": "17:15", "close": "18:15", "overnight": False}]},
                "sun": {"state": "OPEN", "closed": False, "open_24h": True, "shifts": [{"open": "00:00", "close": "23:59", "overnight": False}]},
            },
        },
    }
    rows = [{"id": "i1", "place_id": "cathedral", "day_number": 1, "order_index": 0, "start_time": "17:15", "end_time": "18:00", "status": "PENDING"}]
    # On Monday, 30 min delay pushes end to 18:30 (past 18:15 close) -> rejected!
    upd_mon, warn_mon = propose_delayed_schedule(rows, "i1", 17 * 60 + 45, {"cathedral": cathedral}, start_date=date(2026, 6, 1))
    assert upd_mon == []
    assert any("giờ mở cửa" in w.lower() for w in warn_mon)

    # On Sunday (24h open), 30 min delay succeeds!
    upd_sun, _ = propose_delayed_schedule(rows, "i1", 17 * 60 + 45, {"cathedral": cathedral}, start_date=date(2026, 6, 7))
    assert len(upd_sun) == 1
    assert upd_sun[0]["start_time"] == "17:45"
    assert upd_sun[0]["end_time"] == "18:30"


def test_reranker_shortlist_excludes_closed_weekday_and_keeps_unknown():
    # Start date = 2026-06-01 (Day 1 Mon, Day 2 Tue, Day 3 Wed)
    context = {
        "start_date": "2026-06-01",
        "places": [
            {
                "id": "tue_closed",
                "name": "Đóng Cửa Thứ Ba",
                "category": "cafe",
                "verification_status": "verified",
                "opening_schedule": {
                    "status": "weekly_variable",
                    "days": {
                        "mon": {"state": "OPEN", "closed": False, "shifts": [{"open": "08:00", "close": "17:00", "overnight": False}]},
                        "tue": {"state": "CLOSED", "closed": True, "shifts": []},
                        "wed": {"state": "OPEN", "closed": False, "shifts": [{"open": "08:00", "close": "17:00", "overnight": False}]},
                    },
                },
                "raw_huge_blob": "SHOULD_NOT_BE_IN_PROMPT",
            },
            {
                "id": "unknown_hours",
                "name": "Thiếu Giờ Mở Cửa",
                "category": "culture",
                "verification_status": "verified",
                "opening_schedule": {"status": "unknown", "days": {}},
            },
        ],
    }
    windows = {1: [(480, 1080)], 2: [(480, 1080)], 3: [(480, 1080)]}
    shortlisted = shortlist_plan_places(context, {"tue_closed", "unknown_hours"}, set(), 3, windows)
    by_id = {p["id"]: p for p in shortlisted}
    assert by_id["tue_closed"]["available_days"] == [1, 3]  # Day 2 (Tuesday) excluded!
    assert "raw_huge_blob" not in by_id["tue_closed"]
    assert by_id["unknown_hours"]["available_days"] == [1, 2, 3]  # Missing hours kept!
