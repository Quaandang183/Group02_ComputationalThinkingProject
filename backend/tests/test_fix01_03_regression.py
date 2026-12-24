"""Comprehensive Backend Regression Suite for FIX01–FIX03 (A01–A10, B01–B14, D01–D19).

Exercises real FastAPI routes against isolated in-memory SQLite and offline provider stubs.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

import httpx
import pytest

from app.api import trip_routes
from app.database import queries as q
from app.database.models import (
    ActivityCheckin,
    Expense,
    Itinerary,
    Notification,
    Place,
    Trip,
    TripMember,
)
from app.modules.tool_usage import weather_service as ws
from tests.test_be052_smart_notice import (
    _future_weekday,
    _make_user,
)


def _mock_route_and_rain(monkeypatch, start_d: date, *, rain_pct: float = 10.0):
    async def _fast_route(origin, destination, mode="driving"):
        return {
            "distance_km": 2.4,
            "duration_mins": 10,
            "travel_time_mins": 10,
            "verified": True,
            "traffic_status": "NORMAL",
            "traffic_delay_mins": 0,
            "source": "tomtom_routes",
        }

    async def _forecast(lat, lng, s_date, e_date):
        out = []
        cur = s_date
        while cur <= e_date:
            out.append(
                {
                    "date": cur.isoformat(),
                    "available": True,
                    "rain_probability_percent": rain_pct,
                    "rain_samples": [
                        {"time": "09:00", "percent": rain_pct},
                        {"time": "15:00", "percent": rain_pct},
                    ],
                    "min_temperature_c": 17.0,
                    "max_temperature_c": 24.0,
                    "summary": "mưa rào" if rain_pct >= 70 else "trời quang",
                }
            )
            cur += timedelta(days=1)
        return out

    monkeypatch.setattr(trip_routes, "get_route", _fast_route)
    monkeypatch.setattr(trip_routes, "get_daily_forecast", _forecast)


def _create_place(
    pid: str,
    *,
    name: str | None = None,
    city: str = "Đà Lạt",
    category: str = "Culture",
    is_indoor: bool | None = True,
    lat: float = 11.9404,
    lng: float = 108.4583,
    open_time: str = "07:00",
    close_time: str = "21:00",
    ticket_price: float | None = 30000.0,
) -> Place:
    return Place(
        id=pid,
        name=name or f"Địa điểm {pid}",
        city=city,
        category=category,
        address=f"Số 1 {city}",
        latitude=lat,
        longitude=lng,
        open_time=open_time,
        close_time=close_time,
        avg_duration_mins=60,
        ticket_price=ticket_price,
        is_indoor=is_indoor,
        verification_status="verified",
    )


def _seed_two_day_trip(
    db_session,
    owner,
    start_d: date,
    *,
    status: str = "ACTIVE",
    city: str = "Đà Lạt",
    budget: float = 5_000_000.0,
    places: list[Place] | None = None,
    day_stops: dict[int, list[tuple[str, str, str]]] | None = None,
    extra_meta: dict | None = None,
    checklist: list | None = None,
) -> Trip:
    for p in places or []:
        if db_session.get(Place, p.id) is None:
            db_session.add(p)
    db_session.flush()

    max_day = max((day_stops or {1: [], 2: []}).keys(), default=2)
    end_d = start_d + timedelta(days=max_day - 1)
    trip = q.create_trip(
        db_session,
        owner_id=owner.id,
        title=f"Chuyến {city}",
        destination_city=city,
        start_date=datetime.combine(start_d, time.min),
        end_date=datetime.combine(end_d, time.min),
        total_budget=budget,
    )
    trip.status = status
    meta = {"_party_size": 2, "_revision": 1, **(extra_meta or {})}
    trip.budget_breakdown = meta
    if checklist is not None:
        trip.checklist_items = checklist

    for day_num, stops in sorted((day_stops or {}).items()):
        for idx, (pid, st, et) in enumerate(stops):
            p_obj = db_session.get(Place, pid)
            cost = float(p_obj.ticket_price) * 2 if (p_obj and p_obj.ticket_price is not None) else None
            db_session.add(
                Itinerary(
                    trip_id=trip.id,
                    place_id=pid,
                    day_number=day_num,
                    order_index=idx,
                    start_time=st,
                    end_time=et,
                    status="PENDING",
                    ai_reason="Điểm gốc.",
                    estimated_cost=cost,
                )
            )
    db_session.commit()
    return trip


def _days_payload_from_trip_json(trip_json: dict) -> list[dict]:
    return [
        {
            "day_number": d["day_number"],
            "items": [
                {
                    **({"item_id": it["item_id"]} if it.get("item_id") else {}),
                    "place_id": it["place_id"],
                    "start_time": it["start_time"],
                    "end_time": it["end_time"],
                }
                for it in d["items"]
            ],
        }
        for d in trip_json["days"]
    ]


# ==============================================================================
# SECTION A — DATA INTEGRITY (A03, A04, A05, A06, A07 + city mismatch)
# ==============================================================================


def test_a03_a04_reject_foreign_and_deleted_item_ids(client, db_session, monkeypatch):
    """A03 & A04: Backend rejects item_id from Trip A on Trip B, and rejects deleted item_id."""
    start_d = _future_weekday(1)
    _mock_route_and_rain(monkeypatch, start_d, rain_pct=10.0)
    owner, headers = _make_user(db_session, "a03-owner@example.com")

    places = [
        _create_place("p_a1"),
        _create_place("p_b1"),
        _create_place("p_b2"),
        _create_place("p_b3"),
    ]
    trip_a = _seed_two_day_trip(
        db_session,
        owner,
        start_d,
        places=places,
        day_stops={1: [("p_a1", "09:00", "10:30")], 2: [("p_b3", "09:00", "10:30")]},
    )
    trip_b = _seed_two_day_trip(
        db_session,
        owner,
        start_d,
        places=[],
        day_stops={
            1: [("p_b1", "09:00", "10:30"), ("p_b2", "13:30", "15:00")],
            2: [("p_b3", "09:00", "10:30")],
        },
    )

    detail_a = client.get(f"/api/v1/trips/{trip_a.id}", headers=headers).json()
    detail_b = client.get(f"/api/v1/trips/{trip_b.id}", headers=headers).json()
    foreign_item_id = detail_a["days"][0]["items"][0]["item_id"]

    # A03: Attempt to send Trip A's item_id in PUT /trips/{trip_b}/manual-edit
    forged_days = _days_payload_from_trip_json(detail_b)
    forged_days[0]["items"].append(
        {"item_id": foreign_item_id, "place_id": "p_a1", "start_time": "16:00", "end_time": "17:30"}
    )
    res_foreign = client.put(
        f"/api/v1/trips/{trip_b.id}/manual-edit",
        headers=headers,
        json={"expected_revision": detail_b["revision"], "days": forged_days},
    )
    assert res_foreign.status_code == 422, res_foreign.text
    assert res_foreign.json()["error"]["code"] == "FOREIGN_ITEM_ID"

    # Confirm Trip B was NOT modified in DB
    after_foreign = client.get(f"/api/v1/trips/{trip_b.id}", headers=headers).json()
    assert after_foreign["revision"] == detail_b["revision"]
    assert len(after_foreign["days"][0]["items"]) == 2

    # Delete second item on Day 1 of Trip B legitimately, then attempt to reuse its deleted item_id (A04)
    deleted_item_id = detail_b["days"][0]["items"][1]["item_id"]
    valid_delete_days = _days_payload_from_trip_json(detail_b)
    valid_delete_days[0]["items"].pop(1)
    del_res = client.put(
        f"/api/v1/trips/{trip_b.id}/manual-edit",
        headers=headers,
        json={"expected_revision": detail_b["revision"], "days": valid_delete_days},
    )
    assert del_res.status_code == 200, del_res.text
    rev_after_del = del_res.json()["updated_trip"]["revision"]

    # A04: Re-submitting the deleted item_id must NOT recreate a new row silently
    stale_id_days = _days_payload_from_trip_json(del_res.json()["updated_trip"])
    stale_id_days[0]["items"].append(
        {"item_id": deleted_item_id, "place_id": "p_b2", "start_time": "14:00", "end_time": "15:30"}
    )
    res_deleted = client.put(
        f"/api/v1/trips/{trip_b.id}/manual-edit",
        headers=headers,
        json={"expected_revision": rev_after_del, "days": stale_id_days},
    )
    assert res_deleted.status_code == 409, res_deleted.text
    assert res_deleted.json()["error"]["code"] == "STALE_ITEM_ID"
    assert len(client.get(f"/api/v1/trips/{trip_b.id}", headers=headers).json()["days"][0]["items"]) == 1


def test_a05_a06_a07_invalid_days_stale_revision_and_concurrent_members(client, db_session, monkeypatch):
    """A05, A06, A07: Reject invalid day structure, stale revision (409), and concurrent member conflict."""
    start_d = _future_weekday(1)
    _mock_route_and_rain(monkeypatch, start_d, rain_pct=15.0)
    owner, owner_h = _make_user(db_session, "a06-owner@example.com")
    member, member_h = _make_user(db_session, "a07-member@example.com")

    places = [
        _create_place("p1"),
        _create_place("p2"),
        _create_place("p3"),
        _create_place("p4"),
        _create_place("p_hoian", city="Hội An"),
    ]
    trip = _seed_two_day_trip(
        db_session,
        owner,
        start_d,
        places=places,
        day_stops={1: [("p1", "09:00", "10:30")], 2: [("p2", "09:00", "10:30")]},
    )
    db_session.add(TripMember(trip_id=trip.id, user_id=member.id, role="MEMBER"))
    db_session.commit()

    base = client.get(f"/api/v1/trips/{trip.id}", headers=owner_h).json()
    base_rev = base["revision"]

    # A05: Non-existent day_number=3 on a 2-day trip is rejected with 422
    bad_day_payload = _days_payload_from_trip_json(base) + [
        {"day_number": 3, "items": [{"place_id": "p3", "start_time": "09:00", "end_time": "10:30"}]}
    ]
    r_bad_day = client.put(
        f"/api/v1/trips/{trip.id}/manual-edit",
        headers=owner_h,
        json={"expected_revision": base_rev, "days": bad_day_payload},
    )
    assert r_bad_day.status_code == 422

    # Cross-city place rejected with 422 PLACE_CITY_MISMATCH
    wrong_city_days = _days_payload_from_trip_json(base)
    wrong_city_days[1]["items"].append({"place_id": "p_hoian", "start_time": "14:00", "end_time": "15:30"})
    r_city = client.put(
        f"/api/v1/trips/{trip.id}/manual-edit",
        headers=owner_h,
        json={"expected_revision": base_rev, "days": wrong_city_days},
    )
    assert r_city.status_code == 422
    assert r_city.json()["error"]["code"] == "PLACE_CITY_MISMATCH"

    # A07: Owner and Member both read revision=1; Owner saves p3 on Day 2 -> revision becomes 2
    owner_days = _days_payload_from_trip_json(base)
    owner_days[1]["items"].append({"place_id": "p3", "start_time": "14:00", "end_time": "15:30"})
    r_owner = client.put(
        f"/api/v1/trips/{trip.id}/manual-edit",
        headers=owner_h,
        json={"expected_revision": base_rev, "days": owner_days},
    )
    assert r_owner.status_code == 200, r_owner.text
    assert r_owner.json()["updated_trip"]["revision"] == base_rev + 1

    # A06 & A07: Member submits edit using stale base_rev -> HTTP 409 CONCURRENT_MODIFICATION, DB untouched
    member_days = _days_payload_from_trip_json(base)
    member_days[1]["items"].append({"place_id": "p4", "start_time": "15:00", "end_time": "16:30"})
    r_member_stale = client.put(
        f"/api/v1/trips/{trip.id}/manual-edit",
        headers=member_h,
        json={"expected_revision": base_rev, "days": member_days},
    )
    assert r_member_stale.status_code == 409
    assert r_member_stale.json()["error"]["code"] == "CONCURRENT_MODIFICATION"

    stored = client.get(f"/api/v1/trips/{trip.id}", headers=member_h).json()
    assert stored["revision"] == base_rev + 1
    assert [it["place_id"] for it in stored["days"][1]["items"]] == ["p2", "p3"]


# ==============================================================================
# SECTION B — MANUAL EDITING (B01–B12)
# ==============================================================================


def test_b01_to_b12_manual_editing_lifecycle_and_constraints(client, db_session, monkeypatch):
    """B01–B12: Add to Day 2, GET readback, replace, delete, reorder, overlap/hours/travel/checkin/expense/logistics protection."""
    start_d = date.today()
    _mock_route_and_rain(monkeypatch, start_d, rain_pct=10.0)
    owner, headers = _make_user(db_session, "b01-owner@example.com")

    places = [
        _create_place("b_d1_1", lat=11.9400, lng=108.4400),
        _create_place("b_d1_2", lat=11.9420, lng=108.4420),
        _create_place("b_d2_1", lat=11.9440, lng=108.4440),
        _create_place("b_add", name="Bảo tàng Lâm Đồng", lat=11.9450, lng=108.4450, ticket_price=40000.0),
        _create_place("b_rep", name="Dinh I Đà Lạt", lat=11.9460, lng=108.4460, ticket_price=50000.0),
        _create_place("b_early_close", open_time="08:00", close_time="15:00", lat=11.9470, lng=108.4470),
    ]
    logistics_meta = {
        "version": 1,
        "accommodation_required": True,
        "transportation": [
            {
                "transport_id": "tr_out_1",
                "direction": "OUTBOUND",
                "transport_mode": "BUS",
                "provider_name": "Phương Trang",
                "booking_status": "CONFIRMED",
                "total_cost": 600000,
            }
        ],
        "accommodations": [
            {
                "accommodation_id": "acc_stay_1",
                "name": "Homestay Thông Xanh",
                "accommodation_type": "HOMESTAY",
                "booking_status": "CONFIRMED",
                "room_count": 1,
                "room_capacity": 2,
                "total_cost": 900000,
            }
        ],
    }
    initial_checklist = [
        {"checklist_id": "chk_1", "label": "Áo khoác ấm", "category": "Trang phục", "checked": True, "is_custom": True}
    ]
    trip = _seed_two_day_trip(
        db_session,
        owner,
        start_d,
        places=places,
        day_stops={
            1: [("b_d1_1", "08:30", "10:00"), ("b_d1_2", "13:30", "15:00")],
            2: [("b_d2_1", "09:00", "10:30")],
        },
        extra_meta={"_logistics": logistics_meta},
        checklist=initial_checklist,
    )

    # B01 & B02: Add new place (item_id omitted) to Day 2 -> readback via GET confirms persisted data
    t0 = client.get(f"/api/v1/trips/{trip.id}", headers=headers).json()
    days_add = _days_payload_from_trip_json(t0)
    days_add[1]["items"].append({"place_id": "b_add", "start_time": "14:00", "end_time": "15:30"})
    r_add = client.put(
        f"/api/v1/trips/{trip.id}/manual-edit",
        headers=headers,
        json={"expected_revision": t0["revision"], "days": days_add},
    )
    assert r_add.status_code == 200, r_add.text

    t1 = client.get(f"/api/v1/trips/{trip.id}", headers=headers).json()
    assert t1["revision"] == t0["revision"] + 1
    assert [it["place_id"] for it in t1["days"][1]["items"]] == ["b_d2_1", "b_add"]
    added_item = t1["days"][1]["items"][1]
    assert added_item["item_id"]
    assert added_item["start_time"] == "14:00" and added_item["end_time"] == "15:30"

    # B06: Reorder the two stops on Day 2 with valid swapped chronological windows
    days_reorder = _days_payload_from_trip_json(t1)
    first_it, second_it = days_reorder[1]["items"]
    days_reorder[1]["items"] = [
        {"item_id": second_it["item_id"], "place_id": second_it["place_id"], "start_time": "09:00", "end_time": "10:30"},
        {"item_id": first_it["item_id"], "place_id": first_it["place_id"], "start_time": "14:00", "end_time": "15:30"},
    ]
    r_reorder = client.put(
        f"/api/v1/trips/{trip.id}/manual-edit",
        headers=headers,
        json={"expected_revision": t1["revision"], "days": days_reorder},
    )
    assert r_reorder.status_code == 200, r_reorder.text
    t2 = client.get(f"/api/v1/trips/{trip.id}", headers=headers).json()
    assert [it["place_id"] for it in t2["days"][1]["items"]] == ["b_add", "b_d2_1"]

    # B04: Replace a single stop on Day 2 (preserve item_id, change place_id -> b_rep)
    target_item_id = t2["days"][1]["items"][0]["item_id"]
    days_rep = _days_payload_from_trip_json(t2)
    days_rep[1]["items"][0]["place_id"] = "b_rep"
    r_rep = client.put(
        f"/api/v1/trips/{trip.id}/manual-edit",
        headers=headers,
        json={"expected_revision": t2["revision"], "days": days_rep},
    )
    assert r_rep.status_code == 200, r_rep.text
    t3 = client.get(f"/api/v1/trips/{trip.id}", headers=headers).json()
    assert t3["days"][1]["items"][0]["item_id"] == target_item_id
    assert t3["days"][1]["items"][0]["place_id"] == "b_rep"
    assert [it["place_id"] for it in t3["days"][0]["items"]] == ["b_d1_1", "b_d1_2"]

    # B07: Reject overlapping hours on Day 2
    days_overlap = _days_payload_from_trip_json(t3)
    days_overlap[1]["items"][0]["end_time"] = "14:30"
    r_overlap = client.put(
        f"/api/v1/trips/{trip.id}/manual-edit",
        headers=headers,
        json={"expected_revision": t3["revision"], "days": days_overlap},
    )
    assert r_overlap.status_code == 422

    # B08: Reject outside opening hours (b_early_close closes at 15:00, placed at 16:00-17:30)
    days_closed = _days_payload_from_trip_json(t3)
    days_closed[1]["items"].append({"place_id": "b_early_close", "start_time": "16:00", "end_time": "17:30"})
    r_closed = client.put(
        f"/api/v1/trips/{trip.id}/manual-edit",
        headers=headers,
        json={"expected_revision": t3["revision"], "days": days_closed},
    )
    assert r_closed.status_code == 409
    assert "mở cửa" in r_closed.text.lower() or "đóng cửa" in r_closed.text.lower()

    # B09: Reject insufficient travel time when verified route takes 35 mins for a 5-min gap
    async def slow_route(origin, destination, mode="driving"):
        return {
            "distance_km": 18.0,
            "duration_mins": 35,
            "verified": True,
            "traffic_status": "NORMAL",
            "traffic_delay_mins": 0,
            "source": "tomtom_routes",
        }

    monkeypatch.setattr(trip_routes, "get_route", slow_route)
    days_tight = _days_payload_from_trip_json(t3)
    days_tight[1]["items"][1]["start_time"] = "10:35"
    days_tight[1]["items"][1]["end_time"] = "12:00"
    r_tight = client.put(
        f"/api/v1/trips/{trip.id}/manual-edit",
        headers=headers,
        json={"expected_revision": t3["revision"], "days": days_tight},
    )
    assert r_tight.status_code == 409
    assert "di chuyển" in r_tight.text.lower()
    _mock_route_and_rain(monkeypatch, start_d, rain_pct=10.0)

    # B05: Delete one unprotected stop on Day 2
    days_del = _days_payload_from_trip_json(t3)
    days_del[1]["items"].pop(1)
    r_del = client.put(
        f"/api/v1/trips/{trip.id}/manual-edit",
        headers=headers,
        json={"expected_revision": t3["revision"], "days": days_del},
    )
    assert r_del.status_code == 200, r_del.text
    t4 = r_del.json()["updated_trip"]
    assert [it["place_id"] for it in t4["days"][1]["items"]] == ["b_rep"]

    # B10: Check-in Day 1 Stop 1 -> marked protected and cannot be edited or deleted
    d1_stop1_id = t4["days"][0]["items"][0]["item_id"]
    db_session.add(ActivityCheckin(itinerary_id=d1_stop1_id, user_id=owner.id))
    # B11: Attach Expense to Day 1 Stop 2 -> marked has_expense/protected and cannot be edited or deleted
    d1_stop2_id = t4["days"][0]["items"][1]["item_id"]
    q.create_expense_and_splits(
        db_session,
        trip_id=trip.id,
        payer_id=owner.id,
        title="Vé tham quan",
        amount=Decimal("100000"),
        category="tickets",
        split_type="EQUAL",
        shares={owner.id: Decimal("100000")},
        itinerary_id=d1_stop2_id,
    )
    db_session.commit()

    t5 = client.get(f"/api/v1/trips/{trip.id}", headers=headers).json()
    assert t5["days"][0]["items"][0]["is_protected"] is True
    assert t5["days"][0]["items"][1]["has_expense"] is True
    assert t5["days"][0]["items"][1]["is_protected"] is True

    # Attempt to change checked-in stop time -> 409
    bad_checkin_edit = _days_payload_from_trip_json(t5)
    bad_checkin_edit[0]["items"][0]["start_time"] = "09:15"
    assert (
        client.put(
            f"/api/v1/trips/{trip.id}/manual-edit",
            headers=headers,
            json={"expected_revision": t5["revision"], "days": bad_checkin_edit},
        ).status_code
        == 409
    )

    # Attempt to delete expense-protected stop -> 409
    bad_expense_del = _days_payload_from_trip_json(t5)
    bad_expense_del[0]["items"].pop(1)
    assert (
        client.put(
            f"/api/v1/trips/{trip.id}/manual-edit",
            headers=headers,
            json={"expected_revision": t5["revision"], "days": bad_expense_del},
        ).status_code
        == 409
    )

    # B12: Confirm transport, homestay booking CONFIRMED, custom checklist, and expense ledger remained intact
    final_detail = client.get(f"/api/v1/trips/{trip.id}", headers=headers).json()
    assert final_detail["logistics"]["transportation"][0]["booking_status"] == "CONFIRMED"
    assert final_detail["logistics"]["accommodations"][0]["booking_status"] == "CONFIRMED"
    assert any(c["checklist_id"] == "chk_1" and c["checked"] is True for c in final_detail["checklist"])
    ledger = client.get(f"/api/v1/trips/{trip.id}/expenses", headers=headers).json()
    assert len(ledger["expenses"]) == 1 and ledger["expenses"][0]["itinerary_id"] == d1_stop2_id


# ==============================================================================
# SECTION D — AI WEATHER REPLANNING (D01–D19)
# ==============================================================================


def test_d01_d02_d03_d16_d17_multi_day_and_multi_stop_rain_replanning(client, db_session, monkeypatch):
    """D01, D02, D03, D16, D17: 1 rainy day, 3 consecutive rainy days, multi-stop day, sequential apply & conflict."""
    start_d = _future_weekday(1)
    _mock_route_and_rain(monkeypatch, start_d, rain_pct=20.0)
    owner, owner_h = _make_user(db_session, "d02-owner@example.com")
    peer, peer_h = _make_user(db_session, "d17-peer@example.com")

    places = [
        _create_place("out_d1_a", is_indoor=False, lat=11.940, lng=108.440),
        _create_place("out_d1_b", is_indoor=False, lat=11.941, lng=108.441),
        _create_place("out_d2", is_indoor=False, lat=11.942, lng=108.442),
        _create_place("out_d3", is_indoor=False, lat=11.943, lng=108.443),
        _create_place("in_1", name="Bảo tàng 1", is_indoor=True, lat=11.9405, lng=108.4405, ticket_price=30000.0),
        _create_place("in_2", name="Bảo tàng 2", is_indoor=True, lat=11.9415, lng=108.4415, ticket_price=45000.0),
        _create_place("in_3", name="Nhà trưng bày 3", is_indoor=True, lat=11.9425, lng=108.4425, ticket_price=20000.0),
        _create_place("in_4", name="Không gian nghệ thuật 4", is_indoor=True, lat=11.9435, lng=108.4435, ticket_price=0.0),
    ]
    trip = _seed_two_day_trip(
        db_session,
        owner,
        start_d,
        places=places,
        day_stops={
            1: [("out_d1_a", "09:00", "10:30"), ("out_d1_b", "14:00", "15:30")],
            2: [("out_d2", "09:00", "10:30")],
            3: [("out_d3", "14:00", "15:30")],
        },
    )
    db_session.add(TripMember(trip_id=trip.id, user_id=peer.id, role="MEMBER"))
    db_session.commit()

    # D01: Only Day 2 has rain -> only Day 2 has options
    async def one_rainy_day(*_args, **_kwargs):
        return [
            {"date": start_d.isoformat(), "available": True, "rain_probability_percent": 20.0, "rain_samples": [{"time": "09:00", "percent": 20.0}]},
            {"date": (start_d + timedelta(days=1)).isoformat(), "available": True, "rain_probability_percent": 85.0, "rain_samples": [{"time": "09:00", "percent": 85.0}]},
            {"date": (start_d + timedelta(days=2)).isoformat(), "available": True, "rain_probability_percent": 15.0, "rain_samples": [{"time": "14:00", "percent": 15.0}]},
        ]

    monkeypatch.setattr(trip_routes, "get_daily_forecast", one_rainy_day)
    r_d01 = client.get(f"/api/v1/trips/{trip.id}/rain-options", headers=owner_h)
    assert r_d01.status_code == 200
    rainy_d01 = [d for d in r_d01.json()["days"] if d["options"]]
    assert [d["day_number"] for d in rainy_d01] == [2]

    # D02 & D03: 3 consecutive rainy days, and Day 1 has 2 affected outdoor activities
    async def three_rainy_days(*_args, **_kwargs):
        return [
            {
                "date": (start_d + timedelta(days=idx)).isoformat(),
                "available": True,
                "rain_probability_percent": 80.0 + idx * 5,
                "rain_samples": [
                    {"time": "09:00", "percent": 80.0 + idx * 5},
                    {"time": "15:00", "percent": 82.0 + idx * 5},
                ],
            }
            for idx in range(3)
        ]

    monkeypatch.setattr(trip_routes, "get_daily_forecast", three_rainy_days)
    before_preview_rev = client.get(f"/api/v1/trips/{trip.id}", headers=owner_h).json()["revision"]
    r_d02 = client.get(f"/api/v1/trips/{trip.id}/rain-options", headers=owner_h)
    assert r_d02.status_code == 200
    days_opt = r_d02.json()["days"]
    assert [d["day_number"] for d in days_opt] == [1, 2, 3]
    assert len(days_opt[0]["options"]) == 2  # D03: both morning and afternoon outdoor stops on Day 1
    assert len(days_opt[1]["options"]) == 1
    assert len(days_opt[2]["options"]) == 1
    # All 4 options across the 3 days receive distinct indoor alternatives and explicit cost_delta_vnd & reason
    alt_ids = [opt["alternative"]["place_id"] for d in days_opt for opt in d["options"]]
    assert len(set(alt_ids)) == 4
    assert all(opt["reason"] and opt["cost_delta_vnd"] is not None for d in days_opt for opt in d["options"])
    # D09: Preview did not mutate revision
    assert client.get(f"/api/v1/trips/{trip.id}", headers=owner_h).json()["revision"] == before_preview_rev

    # D16: Apply Day 1 replacements -> refresh rain-options -> apply Day 2 -> refresh -> apply Day 3 sequentially
    for target_day_idx in (0, 1, 2):
        live_trip = client.get(f"/api/v1/trips/{trip.id}", headers=owner_h).json()
        live_rain = client.get(f"/api/v1/trips/{trip.id}/rain-options", headers=owner_h).json()
        assert live_rain["revision"] == live_trip["revision"]
        day_entry = next(d for d in live_rain["days"] if d["day_number"] == target_day_idx + 1)
        assert len(day_entry["options"]) >= 1
        chosen_opt = day_entry["options"][0]
        edit_days = _days_payload_from_trip_json(live_trip)
        for it in edit_days[target_day_idx]["items"]:
            if it["item_id"] == chosen_opt["item_id"]:
                it["place_id"] = chosen_opt["alternative"]["place_id"]
        apply_res = client.put(
            f"/api/v1/trips/{trip.id}/manual-edit",
            headers=owner_h,
            json={"expected_revision": live_trip["revision"], "days": edit_days},
        )
        assert apply_res.status_code == 200, apply_res.text

    after_seq = client.get(f"/api/v1/trips/{trip.id}", headers=owner_h).json()
    assert after_seq["revision"] == before_preview_rev + 3

    # D17: Peer attempts to apply remaining Day 1 afternoon option with stale revision -> 409 CONCURRENT_MODIFICATION
    stale_days = _days_payload_from_trip_json(after_seq)
    stale_days[0]["items"][1]["place_id"] = "in_4" if stale_days[0]["items"][1]["place_id"] != "in_4" else "in_3"
    r_stale = client.put(
        f"/api/v1/trips/{trip.id}/manual-edit",
        headers=peer_h,
        json={"expected_revision": before_preview_rev + 2, "days": stale_days},
    )
    assert r_stale.status_code == 409
    assert r_stale.json()["error"]["code"] == "CONCURRENT_MODIFICATION"


def test_d04_d05_d06_d07_weather_modes_and_timezones(client, db_session, monkeypatch):
    """D04, D05, D06, D07: Missing weather, provider timeout, daily-only vs hourly samples & city timezone."""
    start_d = _future_weekday(1)
    _mock_route_and_rain(monkeypatch, start_d, rain_pct=10.0)
    owner, headers = _make_user(db_session, "d04-owner@example.com")

    places = [
        _create_place("w_out", is_indoor=False),
        _create_place("w_in", is_indoor=True),
    ]
    trip = _seed_two_day_trip(
        db_session,
        owner,
        start_d,
        places=places,
        day_stops={1: [("w_out", "09:00", "10:30")], 2: [("w_in", "09:00", "10:30")]},
    )

    # D04: Weather unavailable -> no rain options, no notices invented
    async def no_weather(*_args, **_kwargs):
        return [{"date": start_d.isoformat(), "available": False, "rain_probability_percent": None, "reason": "No data"}]

    monkeypatch.setattr(trip_routes, "get_daily_forecast", no_weather)
    assert client.get(f"/api/v1/trips/{trip.id}/rain-options", headers=headers).json()["days"] == []
    assert client.post(f"/api/v1/trips/{trip.id}/notices/refresh", headers=headers).json()["created"] == 0

    # D05: Weather provider raises httpx.TimeoutException -> graceful degradation, itinerary & manual-edit remain usable
    def timeout_transport(_req):
        raise httpx.ReadTimeout("OpenWeather timeout")

    orig_client = httpx.AsyncClient
    monkeypatch.setattr(ws.settings, "OPENWEATHER_API_KEY", "offline-test-key")
    monkeypatch.setattr(ws.httpx, "AsyncClient", lambda **kw: orig_client(transport=httpx.MockTransport(timeout_transport), **kw))
    monkeypatch.setattr(trip_routes, "get_daily_forecast", ws.get_daily_forecast)

    r_timeout = client.get(f"/api/v1/trips/{trip.id}/rain-options", headers=headers)
    assert r_timeout.status_code == 200
    assert r_timeout.json()["days"] == []

    # D06: Daily-only forecast (no rain_samples) -> scope is DAILY, samples=[], never fabricates an hour
    async def daily_only_weather(*_args, **_kwargs):
        return [{"date": start_d.isoformat(), "available": True, "rain_probability_percent": 80.0}]

    monkeypatch.setattr(trip_routes, "get_daily_forecast", daily_only_weather)
    r_daily = client.get(f"/api/v1/trips/{trip.id}/rain-options", headers=headers).json()
    assert r_daily["days"][0]["forecast_scope"] == "DAILY"
    opt_daily = r_daily["days"][0]["options"][0]
    assert opt_daily["forecast_scope"] == "DAILY"
    assert opt_daily["samples"] == []
    assert opt_daily["rain_probability_percent"] == 80.0

    # Refresh notices on daily-only forecast -> notice message states daily probability, never "lúc 15:00"
    client.post(f"/api/v1/trips/{trip.id}/notices/refresh", headers=headers)
    notifs = client.get(f"/api/v1/notifications?trip_id={trip.id}", headers=headers).json()["notifications"]
    assert len(notifs) == 1
    assert "80.0%" in notifs[0]["message"] and "dự báo theo ngày" in notifs[0]["message"].lower()

    # D07: Provider timezone offset (e.g. UTC+9 = 32400s) converts timestamps accurately to destination local time
    tz_mock = httpx.MockTransport(
        lambda _req: httpx.Response(
            200,
            json={
                "city": {"timezone": 32400},
                "list": [
                    {"dt": int(datetime(2027, 4, 10, 6, 0, tzinfo=timezone.utc).timestamp()), "pop": 0.85},
                ],
            },
        )
    )
    monkeypatch.setattr(ws.httpx, "AsyncClient", lambda **kw: orig_client(transport=tz_mock, **kw))
    parsed_fc = asyncio.run(ws.get_daily_forecast(35.68, 139.76, date(2027, 4, 10), date(2027, 4, 10)))
    assert parsed_fc[0]["rain_samples"] == [{"time": "15:00", "percent": 85.0}]


def test_d09_to_d19_active_vs_draft_bookings_completed_dedup_and_lodging(client, db_session, monkeypatch):
    """D09–D15, D18, D19: Preview read-only, resolve/dismiss, no alternative, ACTIVE blocks DRAFT replan, bookings, completed, dedup, lodging."""
    start_d = _future_weekday(1)
    _mock_route_and_rain(monkeypatch, start_d, rain_pct=88.0)
    owner, headers = _make_user(db_session, "d13-owner@example.com")

    # D19: Trip day containing ONLY lodging/accommodation + indoor stop produces ZERO rain warnings
    lodging_places = [
        _create_place("stay_1", name="Khách sạn Đồi Thông", category="Hotel", is_indoor=False),
        _create_place("cafe_in", name="Cà phê Trong Nhà", category="Cafe", is_indoor=True),
    ]
    lodging_trip = _seed_two_day_trip(
        db_session,
        owner,
        start_d,
        places=lodging_places,
        day_stops={1: [("stay_1", "09:00", "10:30")], 2: [("cafe_in", "09:00", "10:30")]},
    )
    r_d19_rain = client.get(f"/api/v1/trips/{lodging_trip.id}/rain-options", headers=headers).json()
    assert all(d["options"] == [] for d in r_d19_rain["days"])
    r_d19_notifs = client.post(f"/api/v1/trips/{lodging_trip.id}/notices/refresh", headers=headers).json()
    assert r_d19_notifs["created"] == 0

    # D12: Trip with outdoor stop where the ONLY indoor candidate is closed at 09:00-10:30 -> alternative is None
    no_alt_places = [
        _create_place("na_out", city="Nha Trang", is_indoor=False, open_time="07:00", close_time="18:00"),
        _create_place("na_in_closed", city="Nha Trang", is_indoor=True, open_time="17:00", close_time="22:00"),
    ]
    no_alt_trip = _seed_two_day_trip(
        db_session,
        owner,
        start_d,
        city="Nha Trang",
        places=no_alt_places,
        day_stops={1: [("na_out", "09:00", "10:30")]},
    )
    r_d12 = client.get(f"/api/v1/trips/{no_alt_trip.id}/rain-options", headers=headers).json()
    assert r_d12["days"][0]["options"][0]["alternative"] is None
    assert "Chưa tìm được địa điểm thay thế phù hợp trong khung giờ này" in r_d12["days"][0]["options"][0]["reason"]

    # Setup ACTIVE trip with CONFIRMED bookings, 1 COMPLETED outdoor stop (D15), and 2 PENDING outdoor stops
    act_places = [
        _create_place("act_done_out", city="Huế", is_indoor=False, lat=16.463, lng=107.590),
        _create_place("act_pend_out1", city="Huế", is_indoor=False, lat=16.464, lng=107.591),
        _create_place("act_pend_out2", city="Huế", is_indoor=False, lat=16.465, lng=107.592),
        _create_place("act_in1", city="Huế", is_indoor=True, lat=16.4635, lng=107.5905),
        _create_place("act_in2", city="Huế", is_indoor=True, lat=16.4645, lng=107.5915),
    ]
    confirmed_logistics = {
        "version": 1,
        "accommodation_required": True,
        "transportation": [
            {"transport_id": "hue_flight", "direction": "OUTBOUND", "transport_mode": "FLIGHT", "booking_status": "CONFIRMED", "total_cost": 1200000}
        ],
        "accommodations": [
            {"accommodation_id": "hue_hotel", "name": "Khách sạn Kinh Đô", "accommodation_type": "HOTEL", "booking_status": "CONFIRMED", "room_count": 1, "room_capacity": 2, "total_cost": 800000}
        ],
    }
    act_trip = _seed_two_day_trip(
        db_session,
        owner,
        start_d,
        city="Huế",
        places=act_places,
        day_stops={
            1: [("act_done_out", "08:30", "10:00"), ("act_pend_out1", "14:00", "15:30")],
            2: [("act_pend_out2", "09:00", "10:30")],
        },
        extra_meta={"_logistics": confirmed_logistics},
    )
    done_row = (
        db_session.query(Itinerary)
        .filter(Itinerary.trip_id == act_trip.id, Itinerary.place_id == "act_done_out")
        .first()
    )
    done_row.status = "COMPLETED"
    db_session.commit()

    # D13: ACTIVE trip rejects FrontendFeedback DRAFT regeneration with HTTP 409 and stays ACTIVE
    r_draft_api = client.post(
        f"/api/v1/trips/{act_trip.id}/replan-feedback",
        headers=headers,
        json={"selected_reasons": ["Trời mưa"], "custom_feedback": "", "rejected_item_ids": []},
    )
    assert r_draft_api.status_code == 409
    assert client.get(f"/api/v1/trips/{act_trip.id}", headers=headers).json()["status"] == "ACTIVE"

    # D09 & D13: Single-stop previewReplanStop (ReplanFeedbackRequest) succeeds on ACTIVE without writing DB
    snap_before = client.get(f"/api/v1/trips/{act_trip.id}", headers=headers).json()
    preview_payload = {
        "plan": {
            "party_size": 2,
            "expected_revision": snap_before["revision"],
            "days": [
                {
                    "day_number": d["day_number"],
                    "stops": [
                        {"place_id": it["place_id"], "start_time": it["start_time"], "end_time": it["end_time"], "ai_reason": "Gốc."}
                        for it in d["items"]
                    ],
                }
                for d in snap_before["days"]
            ],
        },
        "day_number": 1,
        "stop_index": 1,
        "rejected_place_id": "act_pend_out1",
        "feedback_reason": "Dự báo mưa lớn buổi chiều",
    }
    r_preview = client.post(f"/api/v1/trips/{act_trip.id}/replan-feedback", headers=headers, json=preview_payload)
    assert r_preview.status_code == 200, r_preview.text
    assert r_preview.json()["replacement_place_id"] in {"act_in1", "act_in2"}
    assert client.get(f"/api/v1/trips/{act_trip.id}", headers=headers).json()["revision"] == snap_before["revision"]

    # D15: Completed stop is excluded from rain-options and rejected by single-stop preview (409)
    rain_hue = client.get(f"/api/v1/trips/{act_trip.id}/rain-options", headers=headers).json()
    day1_opt_places = [o["place_id"] for o in rain_hue["days"][0]["options"]]
    assert "act_done_out" not in day1_opt_places
    assert day1_opt_places == ["act_pend_out1"]
    preview_done = {**preview_payload, "stop_index": 0, "rejected_place_id": "act_done_out"}
    assert client.post(f"/api/v1/trips/{act_trip.id}/replan-feedback", headers=headers, json=preview_done).status_code == 409

    # D18: Refreshing Smart Notices twice does NOT duplicate notifications, and links notification_id in rain-options
    first_ref = client.post(f"/api/v1/trips/{act_trip.id}/notices/refresh", headers=headers).json()
    second_ref = client.post(f"/api/v1/trips/{act_trip.id}/notices/refresh", headers=headers).json()
    assert first_ref["created"] == 2
    assert second_ref["created"] == 0
    notifs_hue = client.get(f"/api/v1/notifications?trip_id={act_trip.id}", headers=headers).json()["notifications"]
    assert len(notifs_hue) == 2

    rain_linked = client.get(f"/api/v1/trips/{act_trip.id}/rain-options", headers=headers).json()
    d1_opt = rain_linked["days"][0]["options"][0]
    d2_opt = rain_linked["days"][1]["options"][0]
    assert d1_opt["notification_id"] is not None and d2_opt["notification_id"] is not None

    # D11: Dismiss Day 2 weather notification (accept_alternative=False) -> itinerary & revision unchanged
    rev_pre_dismiss = client.get(f"/api/v1/trips/{act_trip.id}", headers=headers).json()["revision"]
    r_dismiss = client.post(
        f"/api/v1/trips/{act_trip.id}/resolve-conflict",
        headers=headers,
        json={
            "notification_id": int(d2_opt["notification_id"]),
            "item_id": d2_opt["item_id"],
            "accept_alternative": False,
            "expected_revision": rev_pre_dismiss,
        },
    )
    assert r_dismiss.status_code == 200 and r_dismiss.json()["dismissed"] is True
    assert r_dismiss.json()["updated_trip"]["revision"] == rev_pre_dismiss
    assert r_dismiss.json()["updated_trip"]["days"][1]["items"][0]["place_id"] == "act_pend_out2"

    # D10 & D14: Accept Day 1 weather notification -> replaces exact stop, increments revision, preserves CONFIRMED bookings
    r_accept = client.post(
        f"/api/v1/trips/{act_trip.id}/resolve-conflict",
        headers=headers,
        json={
            "notification_id": int(d1_opt["notification_id"]),
            "item_id": d1_opt["item_id"],
            "accept_alternative": True,
            "expected_revision": rev_pre_dismiss,
        },
    )
    assert r_accept.status_code == 200, r_accept.text
    updated_hue = r_accept.json()["updated_trip"]
    assert updated_hue["revision"] == rev_pre_dismiss + 1
    assert updated_hue["days"][0]["items"][0]["place_id"] == "act_done_out"
    assert updated_hue["days"][0]["items"][1]["place_id"] in {"act_in1", "act_in2"}
    assert updated_hue["logistics"]["transportation"][0]["booking_status"] == "CONFIRMED"
    assert updated_hue["logistics"]["accommodations"][0]["booking_status"] == "CONFIRMED"
