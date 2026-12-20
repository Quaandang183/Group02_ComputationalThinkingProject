"""BE06.3 Phase D offline regression tests for fixed-event transitions, pre-Gemini budget gates,
room capacity, overnight journeys, and persistence safety.

Strictly offline: zero real Gemini, Maps, TomTom, OpenWeather, or Supabase calls.
"""
from __future__ import annotations

import asyncio
from datetime import date
import pytest

from app.core.security import create_access_token, get_password_hash
from app.database.models import Itinerary, Place, Trip, User
from app.database.seed import seed_places_from_file
from app.modules.planning.feasibility_checker import check_plan_feasibility
from app.modules.planning.logistics_service import (
    build_logistics_fixed_events,
    compute_trip_budget_summary,
    normalize_accommodations,
    normalize_transport_legs,
)
from app.modules.planning.schedule_constraints import resolve_trip_schedule


def _create_owner(db_session, uid: str = "be063_d_owner") -> dict[str, str]:
    user = User(
        id=uid,
        email=f"{uid}@tripwise.local",
        hashed_password=get_password_hash("PhaseDPass!123"),
        full_name="Phase D Tester",
    )
    db_session.add(user)
    db_session.commit()
    token = create_access_token({"sub": user.id})
    return {"Authorization": f"Bearer {token}"}


def test_c05_four_case_fixed_event_transition_matrix():
    """Verify all 4 C05 regression cases (diff loc 0m, same loc 0m, unknown loc 0m, sufficient gap)."""
    homestay = {
        "id": "homestay_dalat_001",
        "name": "Nhà Gió Homestay",
        "latitude": 11.9545,
        "longitude": 108.4895,
    }
    quooa = {
        "id": "dalat_dedbfc7916",
        "name": "Quoà - Đặc Sản Đà Lạt",
        "open_time": "08:00",
        "close_time": "21:30",
        "ticket_price": 45_000,
        "latitude": 11.9462,
        "longitude": 108.4384,
        "is_indoor": True,
        "verification_status": "verified",
    }
    same_loc_cafe = {
        **quooa,
        "id": "same_loc_cafe",
        "name": "Cafe tại Nhà Gió",
        "latitude": 11.9545,
        "longitude": 108.4895,
    }
    stays_known = normalize_accommodations(
        [{
            "accommodation_id": "stay-1",
            "place_id": homestay["id"],
            "name": homestay["name"],
            "latitude": homestay["latitude"],
            "longitude": homestay["longitude"],
            "checkin_at": "2027-05-08T14:00:00+07:00",
            "checkout_at": "2027-05-09T12:00:00+07:00",
            "checkin_duration_mins": 60,
            "room_count": 1,
            "room_capacity": 2,
            "guest_count": 2,
            "price_per_room_per_night": 500_000,
        }],
        start_date=date(2027, 5, 8),
        end_date=date(2027, 5, 9),
        default_party_size=2,
    )
    fe_known = build_logistics_fixed_events([], stays_known, start_date=date(2027, 5, 8), end_date=date(2027, 5, 9))
    sched_known = resolve_trip_schedule(start_date=date(2027, 5, 8), end_date=date(2027, 5, 9), fixed_events=fe_known)
    places = {quooa["id"]: quooa, same_loc_cafe["id"]: same_loc_cafe}

    # Case 1: Different locations (~5.6km), 0m gap (15:00 -> 15:00) -> MUST NOT be feasible
    hc_known = {
        "activity_windows": sched_known.flat_activity_windows(),
        "fixed_events": sched_known.serialized_fixed_events(),
        "logistics": {"transportation": [], "accommodations": stays_known},
    }
    rep1 = asyncio.run(check_plan_feasibility(
        [[{"place_id": quooa["id"], "start_time": "15:00", "end_time": "16:00"}], [{"place_id": same_loc_cafe["id"], "start_time": "09:00", "end_time": "10:00"}]],
        places, start_date=date(2027, 5, 8), total_budget=4_000_000, party_size=2, hard_constraints=hc_known,
    ))
    assert rep1.feasible is False
    assert any("không đủ thời gian di chuyển" in msg.lower() for msg in rep1.issues)

    # Case 2: Same location (0 km), 0m gap -> feasible
    rep2 = asyncio.run(check_plan_feasibility(
        [[{"place_id": same_loc_cafe["id"], "start_time": "15:00", "end_time": "16:00"}], [{"place_id": quooa["id"], "start_time": "09:00", "end_time": "10:00"}]],
        places, start_date=date(2027, 5, 8), total_budget=4_000_000, party_size=2, hard_constraints=hc_known,
    ))
    assert rep2.feasible is True

    # Case 3: Unknown accommodation location, 0m gap -> warning emitted & NOT verified
    fe_unknown = [{
        "event_id": "manual-ci",
        "event_type": "HOTEL_CHECKIN",
        "title": "Nhận phòng khách sạn",
        "start_at": "2027-05-08T14:00:00+07:00",
        "end_at": "2027-05-08T15:00:00+07:00",
    }]
    sched_unk = resolve_trip_schedule(start_date=date(2027, 5, 8), end_date=date(2027, 5, 9), fixed_events=fe_unknown)
    rep3 = asyncio.run(check_plan_feasibility(
        [[{"place_id": quooa["id"], "start_time": "15:00", "end_time": "16:00"}], [{"place_id": same_loc_cafe["id"], "start_time": "09:00", "end_time": "10:00"}]],
        places, start_date=date(2027, 5, 8), total_budget=4_000_000, party_size=2,
        hard_constraints={"activity_windows": sched_unk.flat_activity_windows(), "fixed_events": sched_unk.serialized_fixed_events()},
    ))
    assert rep3.verified is False
    assert any("chưa đủ tọa độ" in w.lower() and "0 phút" in w.lower() for w in rep3.warnings)

    # Case 4: Different locations (~5.6km), sufficient 30m gap (15:30) -> feasible
    rep4 = asyncio.run(check_plan_feasibility(
        [[{"place_id": quooa["id"], "start_time": "15:30", "end_time": "16:30"}], [{"place_id": same_loc_cafe["id"], "start_time": "09:00", "end_time": "10:00"}]],
        places, start_date=date(2027, 5, 8), total_budget=4_000_000, party_size=2, hard_constraints=hc_known,
    ))
    assert rep4.feasible is True


def test_d08_manual_edit_rejects_impossible_fixed_event_transitions_and_preserves_db(client, db_session):
    """D08b/D08d/D08e: PUT /manual-edit rejects 0m or insufficient transition gaps to/from fixed events without mutating DB."""
    seed_places_from_file(db_session)
    headers = _create_owner(db_session, "d08_owner")

    resp = client.post("/api/v1/trips", json={
        "title": "D08 Transition Guard",
        "origin_city": "TP.HCM",
        "destination": "Đà Lạt",
        "start_date": "2027-07-23",
        "end_date": "2027-07-24",
        "budget": 5_000_000,
        "num_people": 2,
        "transportation": [
            {
                "transport_id": "d08-out", "direction": "OUTBOUND", "transport_mode": "BUS",
                "departure_at": "2027-07-23T06:00:00+07:00", "arrival_at": "2027-07-23T12:00:00+07:00",
                "arrival_latitude": 11.9255, "arrival_longitude": 108.4455,
                "buffer_after_mins": 30, "passenger_count": 2, "price_per_person": 300_000,
            },
            {
                "transport_id": "d08-ret", "direction": "RETURN", "transport_mode": "BUS",
                "meeting_at": "2027-07-24T14:00:00+07:00", "departure_at": "2027-07-24T14:30:00+07:00",
                "arrival_at": "2027-07-24T20:30:00+07:00",
                "departure_latitude": 11.9255, "departure_longitude": 108.4455,
                "buffer_before_mins": 0, "passenger_count": 2, "price_per_person": 300_000,
            },
        ],
        "accommodations": [{
            "accommodation_id": "d08-stay", "place_id": "homestay_dalat_001",
            "name": "Nhà Gió Homestay (Túi Mơ To Stays)",
            "latitude": 11.9545, "longitude": 108.4895,
            "checkin_at": "2027-07-23T14:00:00+07:00", "checkout_at": "2027-07-24T12:00:00+07:00",
            "checkin_duration_mins": 60, "checkout_duration_mins": 45,
            "room_count": 1, "room_capacity": 2, "guest_count": 2, "price_per_room_per_night": 500_000,
        }],
    }, headers=headers)
    assert resp.status_code == 201, resp.text
    trip_id = resp.json()["trip_id"]
    db_session.add_all([
        Itinerary(id="d08_orig_1", trip_id=trip_id, place_id="dalat_dedbfc7916", day_number=1, order_index=1, start_time="15:30", end_time="16:30", status="PENDING"),
        Itinerary(id="d08_orig_2", trip_id=trip_id, place_id="dalat_e20d6b0f1e", day_number=2, order_index=1, start_time="09:00", end_time="10:00", status="PENDING"),
    ])
    db_session.commit()

    def _rows():
        return [(r.id, r.place_id, r.start_time, r.end_time) for r in db_session.query(Itinerary).filter(Itinerary.trip_id == trip_id).order_by(Itinerary.day_number, Itinerary.order_index).all()]

    before_rows = _rows()

    # D08b: 0m gap after check-in (15:00 -> 15:00)
    r_b = client.put(f"/api/v1/trips/{trip_id}/manual-edit", json={
        "days": [
            {"day_number": 1, "items": [{"place_id": "dalat_dedbfc7916", "start_time": "15:00", "end_time": "16:00"}]},
            {"day_number": 2, "items": [{"place_id": "dalat_e20d6b0f1e", "start_time": "09:00", "end_time": "10:00"}]},
        ]
    }, headers=headers)
    assert r_b.status_code == 409
    assert _rows() == before_rows

    # D08d: 5m gap before return meeting at bus station (~8km away)
    r_d = client.put(f"/api/v1/trips/{trip_id}/manual-edit", json={
        "days": [
            {"day_number": 1, "items": [{"place_id": "dalat_dedbfc7916", "start_time": "15:30", "end_time": "16:30"}]},
            {"day_number": 2, "items": [{"place_id": "dalat_400c6d0a90", "start_time": "12:30", "end_time": "13:55"}]},
        ]
    }, headers=headers)
    assert r_d.status_code == 409
    assert _rows() == before_rows

    # D08e: 5m positive gap after check-in (~5.6km, ~14m drive)
    r_e = client.put(f"/api/v1/trips/{trip_id}/manual-edit", json={
        "days": [
            {"day_number": 1, "items": [{"place_id": "dalat_dedbfc7916", "start_time": "15:05", "end_time": "16:05"}]},
            {"day_number": 2, "items": [{"place_id": "dalat_e20d6b0f1e", "start_time": "09:00", "end_time": "10:00"}]},
        ]
    }, headers=headers)
    assert r_e.status_code == 409
    assert _rows() == before_rows


def test_d07_pre_gemini_required_place_budget_gate_zero_gemini_calls(client, db_session, monkeypatch):
    """D07b/D07c: Required paid place exceeding remaining activity budget rejects with HTTP 422 before calling Gemini."""
    seed_places_from_file(db_session)
    headers = _create_owner(db_session, "d07_owner")

    called = False
    async def _forbid_gemini(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("Gemini must not be called when required places exceed remaining budget")

    monkeypatch.setattr("app.api.trip_routes.generate_plan", _forbid_gemini)

    resp = client.post("/api/v1/trips", json={
        "title": "D07c Tight Required Budget",
        "origin_city": "TP.HCM",
        "destination": "Đà Lạt",
        "start_date": "2027-07-16",
        "end_date": "2027-07-18",
        "budget": 3_700_000,
        "num_people": 4,
        "transportation": [
            {
                "transport_id": "d07-out", "direction": "OUTBOUND", "transport_mode": "BUS",
                "departure_at": "2027-07-16T06:00:00+07:00", "arrival_at": "2027-07-16T12:00:00+07:00",
                "buffer_after_mins": 30, "passenger_count": 4, "price_per_person": 300_000,
            },
            {
                "transport_id": "d07-ret", "direction": "RETURN", "transport_mode": "BUS",
                "departure_at": "2027-07-18T15:30:00+07:00", "arrival_at": "2027-07-18T21:30:00+07:00",
                "buffer_before_mins": 30, "passenger_count": 4, "price_per_person": 300_000,
            },
        ],
        "accommodations": [{
            "accommodation_id": "d07-stay", "place_id": "homestay_dalat_001",
            "name": "Nhà Gió Homestay (Túi Mơ To Stays)",
            "checkin_at": "2027-07-16T14:00:00+07:00", "checkout_at": "2027-07-18T12:00:00+07:00",
            "room_count": 2, "room_capacity": 2, "guest_count": 4, "price_per_room_per_night": 300_000,
        }],
    }, headers=headers)
    assert resp.status_code == 201, resp.text
    trip_id = resp.json()["trip_id"]
    # Mandatory logistics = 2.4M + 1.2M = 3.6M -> remaining = 100k; required dalat_400c6d0a90 costs 50k*4 = 200k > 100k!
    db_session.add_all([
        Itinerary(id="d07c_1", trip_id=trip_id, place_id="dalat_400c6d0a90", day_number=1, order_index=1, start_time="15:30", end_time="17:00", status="PENDING"),
        Itinerary(id="d07c_2", trip_id=trip_id, place_id="dalat_e20d6b0f1e", day_number=2, order_index=1, start_time="09:00", end_time="10:00", status="PENDING"),
    ])
    db_session.commit()

    r_replan = client.post(
        f"/api/v1/trips/{trip_id}/replan-feedback",
        json={"rejected_item_ids": ["d07c_2"], "custom_feedback": "Đổi quán"},
        headers=headers,
    )
    assert r_replan.status_code == 422
    assert called is False
    # Verify persisted rows untouched
    rows = db_session.query(Itinerary).filter(Itinerary.trip_id == trip_id).order_by(Itinerary.day_number).all()
    assert [(r.id, r.place_id, r.start_time, r.end_time) for r in rows] == [
        ("d07c_1", "dalat_400c6d0a90", "15:30", "17:00"),
        ("d07c_2", "dalat_e20d6b0f1e", "09:00", "10:00"),
    ]


def test_d04_and_overnight_journey_deterministic_calculations():
    """Verify D04 room capacity derivation/warnings and overnight transport crossing midnight."""
    # Overnight outbound (23:00 Day 1 -> 06:00 Day 2) + overnight return (21:00 Day 4 -> 04:00 Day 5)
    start_d, end_d = date(2027, 8, 1), date(2027, 8, 5)
    legs = normalize_transport_legs(
        [
            {
                "transport_id": "ov-out", "direction": "OUTBOUND", "transport_mode": "BUS",
                "meeting_at": "2027-08-01T22:30:00+07:00", "departure_at": "2027-08-01T23:00:00+07:00",
                "arrival_at": "2027-08-02T06:00:00+07:00", "buffer_after_mins": 30,
                "passenger_count": 6, "price_per_person": 300_000,
            },
            {
                "transport_id": "ov-ret", "direction": "RETURN", "transport_mode": "BUS",
                "meeting_at": "2027-08-04T20:30:00+07:00", "departure_at": "2027-08-04T21:00:00+07:00",
                "arrival_at": "2027-08-05T04:00:00+07:00", "buffer_before_mins": 30,
                "passenger_count": 6, "price_per_person": 300_000,
            },
        ],
        start_date=start_d, end_date=end_d, default_party_size=6,
    )
    stays = normalize_accommodations(
        [{
            "accommodation_id": "ov-stay", "name": "Homestay 6 khách",
            "checkin_at": "2027-08-02T14:00:00+07:00", "checkout_at": "2027-08-04T12:00:00+07:00",
            "room_capacity": 4, "guest_count": 6, "price_per_room_per_night": 600_000,
        }],
        start_date=start_d, end_date=end_d, default_party_size=6,
    )
    # 6 guests with cap 4 -> ceil(6/4)=2 rooms x 600k x 2 nights (NOT 4 nights!) = 2,400,000
    assert stays[0]["room_count"] == 2
    assert stays[0]["nights"] == 2
    assert stays[0]["total_cost"] == "2400000.00"

    fe = build_logistics_fixed_events(legs, stays, start_date=start_d, end_date=end_d)
    sched = resolve_trip_schedule(start_date=start_d, end_date=end_d, fixed_events=fe)
    assert set(sched.transport_only_days) == {1, 5}
    assert list(sched.active_days) == [2, 3, 4]

    summary = compute_trip_budget_summary(
        total_budget=12_000_000, party_size=6, itinerary_rows=(), places_by_id={},
        logistics={"transportation": legs, "accommodations": stays},
    )
    assert summary["known_transport_total"] == 3_600_000.0
    assert summary["known_accommodation_total"] == 2_400_000.0
    assert summary["known_estimated_total"] == 6_000_000.0
    assert summary["per_person_estimated"] == 1_000_000.0


# ---------------------------------------------------------------------------
# Phase D-R1 regression tests (R1.1, R1.2, R1.3) — 100% offline, 0 Gemini calls
# ---------------------------------------------------------------------------

def test_r1_1_fixed_to_fixed_transitions_counterexample_overnight_and_missing_coords():
    """R1.1: FIXED->FIXED transitions, ChatGPT counterexample, same-hub handoff,
    fixed-event-only timelines, overnight cross-midnight, missing coords, and non-double-count."""
    cafe = {
        "id": "cafe_stop",
        "name": "Cafe Trung Tâm",
        "open_time": "07:00",
        "close_time": "22:00",
        "ticket_price": 45_000,
        "latitude": 11.9364,
        "longitude": 108.4453,
        "is_indoor": True,
        "verification_status": "verified",
    }
    far_stop = {
        **cafe,
        "id": "far_stop",
        "name": "Đồi Chè Cầu Đất",
        "latitude": 11.8350,
        "longitude": 108.5550,
    }
    places = {cafe["id"]: cafe, far_stop["id"]: far_stop}

    # 1. ChatGPT independent review counterexample:
    #    Meeting (11.95, 108.49) ends 15:30 -> Return (11.90, 108.40) departs 15:30 (0m gap, ~11.3km!)
    fe_counterexample = [
        {
            "event_id": "manual-meeting",
            "event_type": "MEETING",
            "title": "Tập trung nhóm ở ngoại ô",
            "location_name": "Điểm tập trung ngoại ô",
            "start_at": "2027-06-13T15:00:00+07:00",
            "end_at": "2027-06-13T15:30:00+07:00",
            "latitude": 11.95,
            "longitude": 108.49,
        },
        {
            "event_id": "manual-return",
            "event_type": "RETURN_TRANSPORT",
            "title": "Xe khách chiều về",
            "location_name": "Bến xe Liên tỉnh Đà Lạt",
            "start_at": "2027-06-13T15:30:00+07:00",
            "end_at": "2027-06-13T21:30:00+07:00",
            "start_latitude": 11.90,
            "start_longitude": 108.40,
            "end_latitude": 10.8794,
            "end_longitude": 106.8141,
            "buffer_before_mins": 30,
        },
    ]
    rep_ce = asyncio.run(check_plan_feasibility(
        [[{"place_id": cafe["id"], "start_time": "09:00", "end_time": "10:30"}]],
        places,
        start_date=date(2027, 6, 13),
        total_budget=3_000_000,
        party_size=2,
        hard_constraints={"fixed_events": fe_counterexample},
    ))
    assert rep_ce.feasible is False
    assert any("không đủ thời gian di chuyển" in msg.lower() for msg in rep_ce.issues)

    # 2. Same-hub MEETING -> RETURN_TRANSPORT (0m gap, identical coords) MUST PASS without double-counting buffer
    fe_same_hub = [
        {**fe_counterexample[0], "latitude": 11.90, "longitude": 108.40, "location_name": "Bến xe Liên tỉnh Đà Lạt"},
        fe_counterexample[1],
    ]
    rep_hub = asyncio.run(check_plan_feasibility(
        [[{"place_id": cafe["id"], "start_time": "09:00", "end_time": "10:30"}]],
        places,
        start_date=date(2027, 6, 13),
        total_budget=3_000_000,
        party_size=2,
        hard_constraints={"fixed_events": fe_same_hub},
    ))
    assert rep_hub.feasible is True

    # 3. Fixed-event-only timeline (0 sightseeing stops) with impossible OUTBOUND -> HOTEL_CHECKIN (0m gap, ~6km)
    fe_only_impossible = [
        {
            "event_id": "logi:transport:t-out",
            "event_type": "OUTBOUND_TRANSPORT",
            "title": "Xe đi Đà Lạt",
            "start_at": "2027-06-11T08:00:00+07:00",
            "end_at": "2027-06-11T14:00:00+07:00",
            "buffer_after_mins": 0,
        },
        {
            "event_id": "logi:checkin:s-1",
            "event_type": "HOTEL_CHECKIN",
            "title": "Nhận phòng Nhà Gió",
            "start_at": "2027-06-11T14:00:00+07:00",
            "end_at": "2027-06-11T14:45:00+07:00",
        },
    ]
    logi_fx = {
        "transportation": [{
            "transport_id": "t-out",
            "direction": "OUTBOUND",
            "departure_latitude": 10.8794,
            "departure_longitude": 106.8141,
            "arrival_latitude": 11.9255,
            "arrival_longitude": 108.4455,
        }],
        "accommodations": [{
            "accommodation_id": "s-1",
            "latitude": 11.9545,
            "longitude": 108.4895,
            "room_count": 1,
            "room_capacity": 2,
            "guest_count": 2,
        }],
    }
    rep_fx_only = asyncio.run(check_plan_feasibility(
        [[]],
        places,
        start_date=date(2027, 6, 11),
        total_budget=3_000_000,
        party_size=2,
        hard_constraints={"fixed_events": fe_only_impossible, "logistics": logi_fx},
    ))
    assert rep_fx_only.feasible is False
    assert any("không đủ thời gian di chuyển" in msg.lower() for msg in rep_fx_only.issues)

    # 4. HOTEL_CHECKOUT -> MEETING with 5m gap across ~6km -> MUST FAIL
    fe_co_meet = [
        {
            "event_id": "co-1",
            "event_type": "HOTEL_CHECKOUT",
            "title": "Trả phòng Nhà Gió",
            "start_at": "2027-06-13T11:15:00+07:00",
            "end_at": "2027-06-13T12:00:00+07:00",
            "latitude": 11.9545,
            "longitude": 108.4895,
        },
        {
            "event_id": "meet-1",
            "event_type": "MEETING",
            "title": "Tập trung bến xe",
            "start_at": "2027-06-13T12:05:00+07:00",
            "end_at": "2027-06-13T12:35:00+07:00",
            "latitude": 11.9255,
            "longitude": 108.4455,
        },
    ]
    rep_co_meet = asyncio.run(check_plan_feasibility(
        [[]],
        places,
        start_date=date(2027, 6, 13),
        total_budget=3_000_000,
        party_size=2,
        hard_constraints={"fixed_events": fe_co_meet},
    ))
    assert rep_co_meet.feasible is False
    assert any("không đủ thời gian di chuyển" in msg.lower() for msg in rep_co_meet.issues)

    # 5. Overnight cross-midnight FIXED->FIXED transition (23:55 -> 00:05 next day, ~11.3km) -> MUST FAIL
    fe_midnight = [
        {
            "event_id": "late-arr",
            "event_type": "OUTBOUND_TRANSPORT",
            "title": "Xe đêm đến Đà Lạt",
            "start_at": "2027-06-11T18:00:00+07:00",
            "end_at": "2027-06-11T23:55:00+07:00",
            "start_latitude": 10.8794,
            "start_longitude": 106.8141,
            "end_latitude": 11.95,
            "end_longitude": 108.49,
        },
        {
            "event_id": "midnight-ci",
            "event_type": "HOTEL_CHECKIN",
            "title": "Nhận phòng khuya",
            "start_at": "2027-06-12T00:05:00+07:00",
            "end_at": "2027-06-12T00:35:00+07:00",
            "latitude": 11.90,
            "longitude": 108.40,
        },
    ]
    rep_mid = asyncio.run(check_plan_feasibility(
        [[], []],
        places,
        start_date=date(2027, 6, 11),
        total_budget=3_000_000,
        party_size=2,
        hard_constraints={"fixed_events": fe_midnight},
    ))
    assert rep_mid.feasible is False
    assert any("không đủ thời gian di chuyển" in msg.lower() for msg in rep_mid.issues)

    # 6. Missing coordinates with positive gap (30m) AND distinct meeting_location != departure_location -> warning & verified=False
    fe_missing_pos = [
        {
            "event_id": "logi:meeting:t-ret",
            "event_type": "MEETING",
            "title": "Tập trung ở quảng trường",
            "location_name": "Quảng trường Lâm Viên",
            "start_at": "2027-06-13T14:30:00+07:00",
            "end_at": "2027-06-13T15:00:00+07:00",
        },
        {
            "event_id": "logi:transport:t-ret",
            "event_type": "RETURN_TRANSPORT",
            "title": "Xe về TP.HCM",
            "location_name": "Bến xe Liên tỉnh Đà Lạt",
            "start_at": "2027-06-13T15:30:00+07:00",
            "end_at": "2027-06-13T21:30:00+07:00",
        },
    ]
    logi_diff_loc = {
        "transportation": [{
            "transport_id": "t-ret",
            "direction": "RETURN",
            "meeting_location": "Quảng trường Lâm Viên",
            "departure_location": "Bến xe Liên tỉnh Đà Lạt",
            "departure_latitude": 11.9255,
            "departure_longitude": 108.4455,
        }],
        "accommodations": [],
    }
    rep_unk_pos = asyncio.run(check_plan_feasibility(
        [[{"place_id": cafe["id"], "start_time": "09:00", "end_time": "10:00"}]],
        places,
        start_date=date(2027, 6, 13),
        total_budget=3_000_000,
        party_size=2,
        hard_constraints={"fixed_events": fe_missing_pos, "logistics": logi_diff_loc},
    ))
    assert rep_unk_pos.verified is False
    assert any("chưa đủ tọa độ" in w.lower() for w in rep_unk_pos.warnings)

    # 7. Intervening fixed event prevents double-counting direct stop-to-stop travel across the fixed event
    fe_midday_checkin = [{
        "event_id": "ci-mid",
        "event_type": "HOTEL_CHECKIN",
        "title": "Nhận phòng",
        "start_at": "2027-06-11T14:00:00+07:00",
        "end_at": "2027-06-11T14:45:00+07:00",
        "latitude": 11.9364,
        "longitude": 108.4453,
    }]
    rep_no_double = asyncio.run(check_plan_feasibility(
        [[
            {"place_id": cafe["id"], "start_time": "10:00", "end_time": "11:00"},
            {"place_id": far_stop["id"], "start_time": "16:00", "end_time": "17:00"},
        ]],
        places,
        start_date=date(2027, 6, 11),
        total_budget=3_000_000,
        party_size=2,
        hard_constraints={"fixed_events": fe_midday_checkin},
    ))
    assert rep_no_double.feasible is True
    # Only (cafe -> checkin = 0km) + (checkin -> far_stop ~16.5km) should be counted, NOT an extra (cafe -> far_stop)!
    assert rep_no_double.route_distance_km < 22.0


def test_r1_2_checkin_delay_shift_enforces_fixed_event_transitions_and_preserves_db(client, db_session, monkeypatch):
    """R1.2: Check-in-driven schedule shift must pass fixed_events & logistics to check_plan_feasibility
    and reject a shift that creates an impossible travel gap before HOTEL_CHECKOUT without mutating DB."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app.api import trip_routes

    seed_places_from_file(db_session)
    headers = _create_owner(db_session, "r12_checkin_owner")

    resp = client.post("/api/v1/trips", json={
        "title": "R1.2 Check-in Shift Guard",
        "origin_city": "TP.HCM",
        "destination": "Đà Lạt",
        "start_date": "2027-07-23",
        "end_date": "2027-07-24",
        "budget": 5_000_000,
        "num_people": 2,
        "accommodations": [{
            "accommodation_id": "r12-stay",
            "place_id": "homestay_dalat_001",
            "name": "Nhà Gió Homestay",
            "latitude": 11.9545,
            "longitude": 108.4895,
            "checkin_at": "2027-07-23T14:00:00+07:00",
            "checkout_at": "2027-07-24T12:00:00+07:00",
            "checkin_duration_mins": 45,
            "checkout_duration_mins": 45,  # checkout block: 11:15-12:00 at (11.9545, 108.4895)
            "room_count": 1,
            "room_capacity": 2,
            "guest_count": 2,
            "price_per_room_per_night": 500_000,
        }],
    }, headers=headers)
    assert resp.status_code == 201, resp.text
    trip_id = resp.json()["trip_id"]

    # Seed ACTIVE trip with Quoà (~5.6km, ~14m drive from homestay) scheduled 09:00-10:00 on Day 2 (75m before 11:15 checkout)
    trip = db_session.get(Trip, trip_id)
    trip.status = "ACTIVE"
    quooa = db_session.get(Place, "dalat_dedbfc7916")
    assert quooa is not None and quooa.latitude is not None and quooa.longitude is not None
    db_session.add_all([
        Itinerary(id="r12_d1", trip_id=trip_id, place_id="dalat_dedbfc7916", day_number=1, order_index=1, start_time="15:30", end_time="16:30", status="PENDING"),
        Itinerary(id="r12_d2", trip_id=trip_id, place_id="dalat_dedbfc7916", day_number=2, order_index=1, start_time="09:00", end_time="10:00", status="PENDING"),
    ])
    db_session.commit()

    # Freeze server clock to Day 2 10:10+07:00 (70 minutes late):
    # shifted stop would be 10:10-11:10 (inside 00:00-11:15 window,
    # BUT only 5m gap < ~14m drive to 11:15 HOTEL_CHECKOUT!). Must NOT apply the unsafe shift!
    fixed_now = datetime(2027, 7, 24, 10, 10, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))

    class _FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz is None else fixed_now.astimezone(tz)

    monkeypatch.setattr(trip_routes, "datetime", _FrozenDateTime)

    r_ci = client.post(
        f"/api/v1/trips/{trip_id}/items/r12_d2/checkin",
        json={"latitude": float(quooa.latitude), "longitude": float(quooa.longitude), "accuracy_meters": 10},
        headers=headers,
    )
    assert r_ci.status_code == 200, r_ci.text
    body = r_ci.json()
    assert body["checked_in"] is True
    assert body["time_status"] == "DELAYED"
    assert body["schedule_adjusted"] is False
    assert body["updated_items"] == []
    assert any("không đủ thời gian di chuyển" in w.lower() for w in (body.get("warnings") or []))

    # Confirm DB itinerary start/end time was NOT mutated to the impossible 10:10-11:10 slot
    db_session.expire_all()
    row = db_session.get(Itinerary, "r12_d2")
    assert row.start_time == "09:00"
    assert row.end_time == "10:00"


def test_r1_3_d04_accommodation_over_occupancy_and_draft_vs_apply_separation(client, db_session):
    """R1.3: Explicit over-occupancy and uncovered DRAFT accommodation must never be treated as valid ACTIVE trips."""
    seed_places_from_file(db_session)
    headers = _create_owner(db_session, "r13_d04_owner")

    # 1. Explicit over-occupancy (6 guests crammed into 2 rooms x 2 cap = 4):
    #    POST /trips stores DRAFT with warnings & within_budget_certain=None,
    #    while POST /apply MUST reject activation with HTTP 409 and leave DB status=DRAFT.
    r_over = client.post("/api/v1/trips", json={
        "title": "D04c Over-Occupancy",
        "origin_city": "TP.HCM",
        "destination": "Đà Lạt",
        "start_date": "2027-06-25",
        "end_date": "2027-06-27",
        "budget": 14_000_000,
        "num_people": 6,
        "accommodations": [{
            "accommodation_id": "d04c-stay",
            "place_id": "homestay_dalat_001",
            "name": "Nhà Gió Homestay",
            "latitude": 11.9545,
            "longitude": 108.4895,
            "checkin_at": "2027-06-25T14:00:00+07:00",
            "checkout_at": "2027-06-27T12:00:00+07:00",
            "room_count": 2,
            "room_capacity": 2,
            "guest_count": 6,
            "price_per_room_per_night": 500_000,
        }],
    }, headers=headers)
    assert r_over.status_code == 201, r_over.text
    tid_over = r_over.json()["trip_id"]
    detail_over = client.get(f"/api/v1/trips/{tid_over}", headers=headers).json()
    assert detail_over["status"] == "DRAFT"
    assert detail_over["budget_summary"]["within_budget_certain"] is None

    db_session.add_all([
        Itinerary(id="r13_1", trip_id=tid_over, place_id="dalat_dedbfc7916", day_number=1, order_index=1, start_time="15:30", end_time="16:30", status="PENDING"),
        Itinerary(id="r13_2", trip_id=tid_over, place_id="dalat_e20d6b0f1e", day_number=2, order_index=1, start_time="09:00", end_time="10:00", status="PENDING"),
        Itinerary(id="r13_3", trip_id=tid_over, place_id="dalat_4f9f51695e", day_number=3, order_index=1, start_time="09:00", end_time="10:00", status="PENDING"),
    ])
    db_session.commit()

    r_apply_over = client.post(f"/api/v1/trips/{tid_over}/apply", json={}, headers=headers)
    assert r_apply_over.status_code == 409
    db_session.expire_all()
    assert db_session.get(Trip, tid_over).status == "DRAFT"

    # 2. Incomplete DRAFT coverage (stay covers 4 of 6 guests cleanly: 2 rooms x 2 cap, guest_count=4, trip num_people=6):
    #    DRAFT exists with warnings, while POST /apply MUST reject activation with HTTP 409!
    r_inc = client.post("/api/v1/trips", json={
        "title": "D04 Incomplete Coverage",
        "origin_city": "TP.HCM",
        "destination": "Đà Lạt",
        "start_date": "2027-06-25",
        "end_date": "2027-06-27",
        "budget": 14_000_000,
        "num_people": 6,
        "accommodations": [{
            "accommodation_id": "d04-partial",
            "place_id": "homestay_dalat_001",
            "name": "Nhà Gió Homestay",
            "latitude": 11.9545,
            "longitude": 108.4895,
            "checkin_at": "2027-06-25T14:00:00+07:00",
            "checkout_at": "2027-06-27T12:00:00+07:00",
            "room_count": 2,
            "room_capacity": 2,
            "guest_count": 4,
            "price_per_room_per_night": 500_000,
            "booking_status": "CONFIRMED",
        }],
    }, headers=headers)
    assert r_inc.status_code == 201, r_inc.text
    tid_inc = r_inc.json()["trip_id"]
    db_session.add_all([
        Itinerary(id="r13i_1", trip_id=tid_inc, place_id="dalat_dedbfc7916", day_number=1, order_index=1, start_time="15:30", end_time="16:30", status="PENDING"),
        Itinerary(id="r13i_2", trip_id=tid_inc, place_id="dalat_e20d6b0f1e", day_number=2, order_index=1, start_time="09:00", end_time="10:00", status="PENDING"),
        Itinerary(id="r13i_3", trip_id=tid_inc, place_id="dalat_4f9f51695e", day_number=3, order_index=1, start_time="09:00", end_time="10:00", status="PENDING"),
    ])
    db_session.commit()

    r_apply_inc = client.post(f"/api/v1/trips/{tid_inc}/apply", json={}, headers=headers)
    assert r_apply_inc.status_code == 409
    assert "không đủ cho 6 khách" in r_apply_inc.text.lower()
    db_session.expire_all()
    assert db_session.get(Trip, tid_inc).status == "DRAFT"

    # 3. Unknown room_count & room_capacity -> cost stays UNKNOWN (None, never 0)
    unk_stay = normalize_accommodations([{
        "accommodation_id": "d04-unk",
        "name": "Homestay Chưa Rõ Sức Chứa",
        "checkin_at": "2027-06-25T14:00:00+07:00",
        "checkout_at": "2027-06-27T12:00:00+07:00",
        "guest_count": 6,
        "price_per_room_per_night": 500_000,
    }], start_date=date(2027, 6, 25), end_date=date(2027, 6, 27), default_party_size=6)[0]
    assert unk_stay["room_count"] is None
    assert unk_stay["total_cost"] is None
    assert unk_stay["cost_status"] == "INSUFFICIENT_DATA"


# ---------------------------------------------------------------------------
# Phase D-R2 regression tests (R2.1, R2.3, R2.4, R2.6) — 100% offline, 0 Gemini calls
# ---------------------------------------------------------------------------

def test_r2_1_buffer_semantics_case_a_case_b_and_d05_preservation():
    """R2.1: Synchronize _required_transition_gap() with documented R1 buffer rules (Case A=45m, Case B=60m),
    preserving valid same-hub handoffs and D05 non-double-counting behavior."""
    from app.modules.planning.feasibility_checker import _required_transition_gap

    # Case A: OUTBOUND_TRANSPORT (buffer_after=30) -> HOTEL_CHECKIN (buffer_before=15), travel=10 -> 45m
    prev_a = {"event_type": "OUTBOUND_TRANSPORT", "buffer_after_mins": 30, "buffer_before_mins": 0}
    next_a = {"event_type": "HOTEL_CHECKIN", "buffer_after_mins": 0, "buffer_before_mins": 15}
    assert _required_transition_gap(prev_a, next_a, 10) == 45
    assert _required_transition_gap(prev_a, next_a, 40) == 55

    # Case B: HOTEL_CHECKOUT (buffer_after=10) -> RETURN_TRANSPORT (buffer_before=30), travel=20 -> 60m
    prev_b = {"event_type": "HOTEL_CHECKOUT", "buffer_after_mins": 10, "buffer_before_mins": 0}
    next_b = {"event_type": "RETURN_TRANSPORT", "buffer_after_mins": 0, "buffer_before_mins": 30}
    assert _required_transition_gap(prev_b, next_b, 20) == 60

    # Same-hub MEETING -> RETURN_TRANSPORT (buffer_before=30, travel=0) -> 0m (no double-count)
    prev_m = {"event_type": "MEETING", "buffer_after_mins": 0, "buffer_before_mins": 0}
    assert _required_transition_gap(prev_m, next_b, 0) == 0
    assert _required_transition_gap(prev_m, next_b, 25) == 25

    # D05 non-double-counting: OUTBOUND_TRANSPORT (buffer_after=30) -> SIGHTSEEING_ACTIVITY (buffer_before=0), travel=4 -> 30m
    next_act = {"event_type": "SIGHTSEEING_ACTIVITY", "buffer_after_mins": 0, "buffer_before_mins": 0}
    assert _required_transition_gap(prev_a, next_act, 4) == 30

    # Full check_plan_feasibility verification with deterministic mocked verified route provider
    async def _route_10m(a, b, mode="driving"):
        return {"distance_km": 4.0, "duration_mins": 10, "verified": True, "traffic_status": "NORMAL"}

    async def _route_20m(a, b, mode="driving"):
        return {"distance_km": 8.0, "duration_mins": 20, "verified": True, "traffic_status": "NORMAL"}

    cafe = {
        "id": "cafe_r21", "name": "Cafe Trung Tâm", "open_time": "07:00", "close_time": "22:00",
        "ticket_price": 45_000, "latitude": 11.9364, "longitude": 108.4453,
        "is_indoor": True, "verification_status": "verified",
    }

    # Case A in check_plan_feasibility: gap 35m (< 45m) MUST FAIL; gap 45m MUST PASS
    fe_case_a_fail = [
        {
            "event_id": "out-a", "event_type": "OUTBOUND_TRANSPORT", "title": "Xe đi",
            "start_at": "2027-06-11T06:00:00+07:00", "end_at": "2027-06-11T12:00:00+07:00",
            "start_latitude": 10.8794, "start_longitude": 106.8141,
            "end_latitude": 11.9255, "end_longitude": 108.4455,
            "buffer_after_mins": 30,
        },
        {
            "event_id": "ci-a", "event_type": "HOTEL_CHECKIN", "title": "Nhận phòng",
            "start_at": "2027-06-11T12:35:00+07:00", "end_at": "2027-06-11T13:15:00+07:00",
            "latitude": 11.9545, "longitude": 108.4895,
            "buffer_before_mins": 15,
        },
    ]
    rep_a_fail = asyncio.run(check_plan_feasibility(
        [[]], {cafe["id"]: cafe}, start_date=date(2027, 6, 11), total_budget=3_000_000,
        party_size=2, route_provider=_route_10m, hard_constraints={"fixed_events": fe_case_a_fail},
    ))
    assert rep_a_fail.feasible is False
    assert any("35 phút < 45 phút" in m for m in rep_a_fail.issues)

    fe_case_a_pass = [
        fe_case_a_fail[0],
        {**fe_case_a_fail[1], "start_at": "2027-06-11T12:45:00+07:00", "end_at": "2027-06-11T13:30:00+07:00"},
    ]
    rep_a_pass = asyncio.run(check_plan_feasibility(
        [[]], {cafe["id"]: cafe}, start_date=date(2027, 6, 11), total_budget=3_000_000,
        party_size=2, route_provider=_route_10m, hard_constraints={"fixed_events": fe_case_a_pass},
    ))
    assert rep_a_pass.feasible is True

    # Case B in check_plan_feasibility: gap 50m (< 60m) MUST FAIL; gap 60m MUST PASS
    fe_case_b_fail = [
        {
            "event_id": "co-b", "event_type": "HOTEL_CHECKOUT", "title": "Trả phòng",
            "start_at": "2027-06-13T11:15:00+07:00", "end_at": "2027-06-13T12:00:00+07:00",
            "latitude": 11.9545, "longitude": 108.4895,
            "buffer_after_mins": 10,
        },
        {
            "event_id": "ret-b", "event_type": "RETURN_TRANSPORT", "title": "Xe về",
            "start_at": "2027-06-13T12:50:00+07:00", "end_at": "2027-06-13T18:50:00+07:00",
            "start_latitude": 11.9255, "start_longitude": 108.4455,
            "end_latitude": 10.8794, "end_longitude": 106.8141,
            "buffer_before_mins": 30,
        },
    ]
    rep_b_fail = asyncio.run(check_plan_feasibility(
        [[]], {cafe["id"]: cafe}, start_date=date(2027, 6, 13), total_budget=3_000_000,
        party_size=2, route_provider=_route_20m, hard_constraints={"fixed_events": fe_case_b_fail},
    ))
    assert rep_b_fail.feasible is False
    assert any("50 phút < 60 phút" in m for m in rep_b_fail.issues)

    fe_case_b_pass = [
        fe_case_b_fail[0],
        {**fe_case_b_fail[1], "start_at": "2027-06-13T13:00:00+07:00", "end_at": "2027-06-13T19:00:00+07:00"},
    ]
    rep_b_pass = asyncio.run(check_plan_feasibility(
        [[]], {cafe["id"]: cafe}, start_date=date(2027, 6, 13), total_budget=3_000_000,
        party_size=2, route_provider=_route_20m, hard_constraints={"fixed_events": fe_case_b_pass},
    ))
    assert rep_b_pass.feasible is True


def test_r2_3_fixed_transition_verification_propagation():
    """R2.3: Propagate verification state honestly across verified routes, haversine fallback,
    missing coordinates, and genuine same-location fixed-event transitions."""
    indoor_stop = {
        "id": "stop_verified",
        "name": "Quoà - Đặc Sản Đà Lạt",
        "open_time": "08:00",
        "close_time": "21:30",
        "ticket_price": 45_000,
        "latitude": 11.9462,
        "longitude": 108.4384,
        "is_indoor": True,
        "verification_status": "verified",
    }
    same_loc_stop = {
        **indoor_stop,
        "id": "stop_same_loc",
        "name": "Cafe tại Nhà Gió",
        "latitude": 11.9545,
        "longitude": 108.4895,
    }
    places = {indoor_stop["id"]: indoor_stop, same_loc_stop["id"]: same_loc_stop}

    fe_checkin = [{
        "event_id": "ci-v",
        "event_type": "HOTEL_CHECKIN",
        "title": "Nhận phòng Nhà Gió",
        "start_at": "2027-06-11T14:00:00+07:00",
        "end_at": "2027-06-11T14:45:00+07:00",
        "latitude": 11.9545,
        "longitude": 108.4895,
    }]
    fe_checkin_no_coords = [{
        "event_id": "ci-nocoords",
        "event_type": "HOTEL_CHECKIN",
        "title": "Nhận phòng chưa rõ tọa độ",
        "start_at": "2027-06-11T14:00:00+07:00",
        "end_at": "2027-06-11T14:45:00+07:00",
    }]

    async def _verified_route(a, b, mode="driving"):
        return {"distance_km": 5.5, "duration_mins": 14, "verified": True, "traffic_status": "NORMAL"}

    async def _estimated_route(a, b, mode="driving"):
        return {"distance_km": 5.5, "duration_mins": 14, "verified": False, "traffic_status": None}

    async def _failing_route(a, b, mode="driving"):
        raise TimeoutError("Maps provider unavailable")

    # 1. Verified route provider -> report.verified=True, route & stop verified=True
    rep_verified = asyncio.run(check_plan_feasibility(
        [[{"place_id": indoor_stop["id"], "start_time": "15:30", "end_time": "16:30"}]],
        places, start_date=date(2027, 6, 11), total_budget=2_000_000, party_size=2,
        route_provider=_verified_route, hard_constraints={"fixed_events": fe_checkin},
    ))
    assert rep_verified.feasible is True
    assert rep_verified.verified is True
    assert rep_verified._route_verified.get((1, 0)) is True
    assert rep_verified._stop_verified.get((1, 0)) is True
    assert rep_verified.replacement_is_verified(1, 0, 50_000) is True

    # 2. Haversine fallback (both explicit verified=False and provider exception) -> report.verified=False
    #    and applicable route/stop verification states MUST be False (never a no-op pass!)
    for provider in (_estimated_route, _failing_route):
        rep_est = asyncio.run(check_plan_feasibility(
            [[{"place_id": indoor_stop["id"], "start_time": "15:30", "end_time": "16:30"}]],
            places, start_date=date(2027, 6, 11), total_budget=2_000_000, party_size=2,
            route_provider=provider, hard_constraints={"fixed_events": fe_checkin},
        ))
        assert rep_est.feasible is True
        assert rep_est.verified is False
        assert rep_est._route_verified.get((1, 0)) is False
        assert rep_est._stop_verified.get((1, 0)) is False
        assert rep_est.replacement_is_verified(1, 0, 50_000) is False
        assert any("chưa xác minh" in w.lower() for w in rep_est.warnings)

    # Also verify STOP -> FIXED haversine fallback propagates to leaving leg (1, 1) & stop (1, 0)
    fe_checkout = [{
        "event_id": "co-v", "event_type": "HOTEL_CHECKOUT", "title": "Trả phòng Nhà Gió",
        "start_at": "2027-06-11T17:30:00+07:00", "end_at": "2027-06-11T18:15:00+07:00",
        "latitude": 11.9545, "longitude": 108.4895,
    }]
    rep_stop_to_fixed_est = asyncio.run(check_plan_feasibility(
        [[{"place_id": indoor_stop["id"], "start_time": "15:30", "end_time": "16:30"}]],
        places, start_date=date(2027, 6, 11), total_budget=2_000_000, party_size=2,
        route_provider=_estimated_route, hard_constraints={"fixed_events": fe_checkout},
    ))
    assert rep_stop_to_fixed_est.feasible is True
    assert rep_stop_to_fixed_est.verified is False
    assert rep_stop_to_fixed_est._route_verified.get((1, 1)) is False
    assert rep_stop_to_fixed_est._stop_verified.get((1, 0)) is False
    assert rep_stop_to_fixed_est.replacement_is_verified(1, 0, 50_000) is False

    # 3a. Missing fixed-event coordinates with 0m/tight gap -> report.verified=False, route & stop verified=False
    rep_missing_tight = asyncio.run(check_plan_feasibility(
        [[{"place_id": indoor_stop["id"], "start_time": "14:45", "end_time": "15:45"}]],
        places, start_date=date(2027, 6, 11), total_budget=2_000_000, party_size=2,
        route_provider=_verified_route, hard_constraints={"fixed_events": fe_checkin_no_coords},
    ))
    assert rep_missing_tight.feasible is True
    assert rep_missing_tight.verified is False
    assert rep_missing_tight._route_verified.get((1, 0)) is False
    assert rep_missing_tight._stop_verified.get((1, 0)) is False
    assert rep_missing_tight.replacement_is_verified(1, 0, 50_000) is False

    # 3b. Missing fixed-event coordinates with generous 45m gap -> report.verified MUST still be False + warning
    rep_missing_gap = asyncio.run(check_plan_feasibility(
        [[{"place_id": indoor_stop["id"], "start_time": "15:30", "end_time": "16:30"}]],
        places, start_date=date(2027, 6, 11), total_budget=2_000_000, party_size=2,
        route_provider=_verified_route, hard_constraints={"fixed_events": fe_checkin_no_coords},
    ))
    assert rep_missing_gap.feasible is True
    assert rep_missing_gap.verified is False
    assert any("chưa đủ tọa độ" in w.lower() for w in rep_missing_gap.warnings)

    # 3c. Missing stop coordinates (even with 45m gap) -> report.verified=False, route & stop verified=False
    no_coord_stop = {**indoor_stop, "id": "stop_no_coords", "latitude": None, "longitude": None}
    rep_missing_stop = asyncio.run(check_plan_feasibility(
        [[{"place_id": no_coord_stop["id"], "start_time": "15:30", "end_time": "16:30"}]],
        {**places, no_coord_stop["id"]: no_coord_stop}, start_date=date(2027, 6, 11), total_budget=2_000_000, party_size=2,
        route_provider=_verified_route, hard_constraints={"fixed_events": fe_checkin},
    ))
    assert rep_missing_stop.feasible is True
    assert rep_missing_stop.verified is False
    assert rep_missing_stop._route_verified.get((1, 0)) is False
    assert rep_missing_stop._stop_verified.get((1, 0)) is False
    assert rep_missing_stop.replacement_is_verified(1, 0, 50_000) is False

    # 4. Genuine same-location transition (0 km, 0m gap) -> feasible=True, verified=True
    rep_same = asyncio.run(check_plan_feasibility(
        [[{"place_id": same_loc_stop["id"], "start_time": "14:45", "end_time": "15:45"}]],
        places, start_date=date(2027, 6, 11), total_budget=2_000_000, party_size=2,
        route_provider=_failing_route, hard_constraints={"fixed_events": fe_checkin},
    ))
    assert rep_same.feasible is True
    assert rep_same.verified is True
    assert rep_same._route_verified.get((1, 0)) is True
    assert rep_same._stop_verified.get((1, 0)) is True
    assert rep_same.replacement_is_verified(1, 0, 50_000) is True


def test_r2_4_nightly_accommodation_capacity_across_different_nights(client, db_session):
    """R2.4: Never sum accommodation capacity across unrelated stay periods (night 1 cap=4 + night 2 cap=4 != 8).
    Preserve incomplete DRAFT behavior, reject definitely insufficient coverage on apply, preserve explicit UNKNOWN."""
    from app.modules.planning.feasibility_checker import evaluate_accommodation_nightly_capacity

    seed_places_from_file(db_session)
    headers = _create_owner(db_session, "r24_nightly_owner")

    # 1. Exact review counterexample: Party=6, Hotel A (night 1, cap 4) + Hotel B (night 2, cap 4)
    #    MUST NOT sum to 8 guests/night!
    r_split = client.post("/api/v1/trips", json={
        "title": "R2.4 Split Nights Insufficient Capacity",
        "origin_city": "TP.HCM",
        "destination": "Đà Lạt",
        "start_date": "2027-06-25",
        "end_date": "2027-06-27",
        "budget": 15_000_000,
        "num_people": 6,
        "accommodations": [
            {
                "accommodation_id": "hotel-a-n1",
                "name": "Hotel A (Đêm 1)",
                "latitude": 11.9545,
                "longitude": 108.4895,
                "checkin_at": "2027-06-25T14:00:00+07:00",
                "checkout_at": "2027-06-26T12:00:00+07:00",
                "room_count": 2,
                "room_capacity": 2,
                "guest_count": 4,
                "price_per_room_per_night": 500_000,
                "booking_status": "CONFIRMED",
            },
            {
                "accommodation_id": "hotel-b-n2",
                "name": "Hotel B (Đêm 2)",
                "latitude": 11.9410,
                "longitude": 108.4520,
                "checkin_at": "2027-06-26T14:00:00+07:00",
                "checkout_at": "2027-06-27T12:00:00+07:00",
                "room_count": 2,
                "room_capacity": 2,
                "guest_count": 4,
                "price_per_room_per_night": 500_000,
                "booking_status": "CONFIRMED",
            },
        ],
    }, headers=headers)
    assert r_split.status_code == 201, r_split.text
    tid_split = r_split.json()["trip_id"]
    # Incomplete DRAFT is preserved on creation
    assert db_session.get(Trip, tid_split).status == "DRAFT"

    # Seed valid itinerary stops away from check-in/out times
    db_session.add_all([
        Itinerary(id="r24_1", trip_id=tid_split, place_id="dalat_dedbfc7916", day_number=1, order_index=1, start_time="15:30", end_time="16:30", status="PENDING"),
        Itinerary(id="r24_2", trip_id=tid_split, place_id="dalat_e20d6b0f1e", day_number=2, order_index=1, start_time="09:00", end_time="10:00", status="PENDING"),
        Itinerary(id="r24_3", trip_id=tid_split, place_id="dalat_4f9f51695e", day_number=3, order_index=1, start_time="09:00", end_time="10:00", status="PENDING"),
    ])
    db_session.commit()

    # Applying MUST be rejected with HTTP 409 and report BOTH insufficient nights at 4/6
    r_apply = client.post(f"/api/v1/trips/{tid_split}/apply", json={}, headers=headers)
    assert r_apply.status_code == 409, r_apply.text
    err_detail = r_apply.json()["detail"]
    assert err_detail["code"] == "INSUFFICIENT_ACCOMMODATION_CAPACITY"
    assert err_detail["accommodation_capacity_status"] == "INSUFFICIENT"
    insuff_by_night = {x["night"]: x["known_capacity"] for x in err_detail["insufficient_nights"]}
    assert insuff_by_night == {"2027-06-25": 4, "2027-06-26": 4}
    db_session.expire_all()
    assert db_session.get(Trip, tid_split).status == "DRAFT"

    # 2. Same-night combined capacity (night 1: Hotel A cap 4 + Hotel B cap 2 = 6 >= 6) -> SUFFICIENT
    same_night_res = evaluate_accommodation_nightly_capacity(
        {
            "accommodations": [
                {
                    "accommodation_id": "n1-a", "name": "Hotel A",
                    "checkin_at": "2027-06-25T14:00:00+07:00", "checkout_at": "2027-06-26T12:00:00+07:00",
                    "room_count": 2, "room_capacity": 2, "guest_count": 4, "booking_status": "CONFIRMED",
                },
                {
                    "accommodation_id": "n1-b", "name": "Hotel B",
                    "checkin_at": "2027-06-25T15:00:00+07:00", "checkout_at": "2027-06-26T11:00:00+07:00",
                    "room_count": 1, "room_capacity": 2, "guest_count": 2, "booking_status": "CONFIRMED",
                },
            ]
        },
        party_size=6,
        start_date=date(2027, 6, 25),
        days_count=2,
    )
    assert same_night_res["status"] == "SUFFICIENT"
    assert same_night_res["has_insufficient_coverage"] is False

    # 3. Missing capacity data -> explicit UNKNOWN status (not falsely SUFFICIENT, not falsely INSUFFICIENT)
    unk_res = evaluate_accommodation_nightly_capacity(
        {
            "accommodations": [{
                "accommodation_id": "unk-n1", "name": "Hotel Missing Cap",
                "checkin_at": "2027-06-25T14:00:00+07:00", "checkout_at": "2027-06-27T12:00:00+07:00",
                "room_count": None, "room_capacity": None, "guest_count": 6, "booking_status": "NOT_BOOKED",
            }]
        },
        party_size=6,
        start_date=date(2027, 6, 25),
        days_count=3,
    )
    assert unk_res["status"] == "UNKNOWN"
    assert unk_res["has_unknown_capacity"] is True
    assert unk_res["has_insufficient_coverage"] is False
    assert len(unk_res["unknown_nights"]) == 2


def test_r2_6_d02_travel_aware_prompt_annotation_and_boundary_stops(client, db_session, monkeypatch):
    """R2.6: Verify D02 prompt serialization annotates windows adjacent to fixed logistics events,
    preserves valid same-location boundary stops, rejects invalid off-site boundary stops,
    and performs zero automatic extra Gemini requests."""
    import copy
    import json
    import httpx
    from app.core.config import settings
    from app.modules.planning.prompts import annotate_activity_window_transitions, build_planning_messages

    # 1. Prompt serialization unit test (D02 schedule)
    d02_fixed_events = [
        {
            "event_id": "logi:transport:out",
            "event_type": "OUTBOUND_TRANSPORT",
            "title": "Xe đi Đà Lạt",
            "location_name": "Bến xe Liên tỉnh Đà Lạt",
            "start_at": "2027-06-11T05:30:00+07:00",
            "end_at": "2027-06-11T11:30:00+07:00",
            "buffer_after_mins": 30,
        },
        {
            "event_id": "logi:checkin:stay-1",
            "event_type": "HOTEL_CHECKIN",
            "title": "Nhận phòng Nhà Gió",
            "location_name": "Nhà Gió Homestay (Túi Mơ To Stays)",
            "start_at": "2027-06-11T14:00:00+07:00",
            "end_at": "2027-06-11T14:45:00+07:00",
            "buffer_before_mins": 0,
            "buffer_after_mins": 0,
        },
        {
            "event_id": "logi:checkout:stay-1",
            "event_type": "HOTEL_CHECKOUT",
            "title": "Trả phòng Nhà Gió",
            "location_name": "Nhà Gió Homestay (Túi Mơ To Stays)",
            "start_at": "2027-06-13T11:15:00+07:00",
            "end_at": "2027-06-13T12:00:00+07:00",
            "buffer_before_mins": 0,
            "buffer_after_mins": 0,
        },
        {
            "event_id": "logi:meeting:ret",
            "event_type": "MEETING",
            "title": "Tập trung chiều về",
            "location_name": "Bến xe Liên tỉnh Đà Lạt",
            "start_at": "2027-06-13T15:00:00+07:00",
            "end_at": "2027-06-13T15:30:00+07:00",
            "buffer_before_mins": 0,
            "buffer_after_mins": 0,
        },
    ]
    d02_windows = [
        {"day_number": 1, "start_time": "12:00", "end_time": "14:00"},
        {"day_number": 1, "start_time": "14:45", "end_time": "24:00"},
        {"day_number": 2, "start_time": "00:00", "end_time": "24:00"},
        {"day_number": 3, "start_time": "00:00", "end_time": "11:15"},
        {"day_number": 3, "start_time": "12:00", "end_time": "15:00"},
    ]
    ctx = {
        "start_date": "2027-06-11",
        "activity_windows": d02_windows,
        "fixed_events": d02_fixed_events,
    }
    ctx_orig = copy.deepcopy(ctx)
    guidance = annotate_activity_window_transitions(ctx)
    assert ctx == ctx_orig  # Never mutate caller dict

    by_win = {(g["day_number"], g["window"]): g for g in guidance}
    # Day 1 12:00-14:00: OUTBOUND has 30m buffer_after (no redundant after_note), before HOTEL_CHECKIN <= 13:30
    assert "after_fixed_event" not in by_win[(1, "12:00-14:00")]
    assert by_win[(1, "12:00-14:00")]["before_fixed_event"]["same_location_latest_end"] == "14:00"
    assert by_win[(1, "12:00-14:00")]["before_fixed_event"]["offsite_recommended_latest_end"] == "13:30"
    # Day 1 14:45-24:00: exact boundary 14:45 preserved for same-location, >= 15:15 for off-site!
    assert by_win[(1, "14:45-24:00")]["after_fixed_event"]["event_type"] == "HOTEL_CHECKIN"
    assert by_win[(1, "14:45-24:00")]["after_fixed_event"]["same_location_earliest_start"] == "14:45"
    assert by_win[(1, "14:45-24:00")]["after_fixed_event"]["offsite_recommended_earliest_start"] == "15:15"
    # Day 2 has no adjacent fixed events
    assert all(g["day_number"] != 2 for g in guidance)
    # Day 3 boundaries annotated around HOTEL_CHECKOUT and MEETING
    assert by_win[(3, "00:00-11:15")]["before_fixed_event"]["offsite_recommended_latest_end"] == "10:45"
    assert by_win[(3, "12:00-15:00")]["after_fixed_event"]["offsite_recommended_earliest_start"] == "12:30"
    assert by_win[(3, "12:00-15:00")]["before_fixed_event"]["offsite_recommended_latest_end"] == "14:30"

    msgs = build_planning_messages(ctx, include_schema=False)
    assert "activity_window_travel_guidance" in msgs[0]["content"]
    user_payload = json.loads(msgs[1]["content"])
    assert user_payload["activity_windows"] == d02_windows
    assert len(user_payload["activity_window_travel_guidance"]) == 4

    # 2. Offline POST /trips/generate test with mocked Gemini:
    #    - Off-site boundary stop at 14:45 -> rejected HTTP 422 with EXACTLY 1 Gemini call (0 extra retries!)
    #    - Off-site stop at 15:15 -> accepted HTTP 201 with EXACTLY 1 Gemini call!
    seed_places_from_file(db_session)
    headers = _create_owner(db_session, "r26_d02_owner")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "mock-offline-r26-key")

    d02_req = {
        "title": "D02 Offline Boundary Test",
        "origin_city": "TP.HCM",
        "destination": "Đà Lạt",
        "start_date": "2027-06-11",
        "end_date": "2027-06-12",
        "budget": 6_500_000,
        "num_people": 2,
        "transportation": [
            {
                "transport_id": "d02-out", "direction": "OUTBOUND", "transport_mode": "BUS",
                "departure_at": "2027-06-11T05:30:00+07:00", "arrival_at": "2027-06-11T11:30:00+07:00",
                "arrival_latitude": 11.9255, "arrival_longitude": 108.4455,
                "buffer_after_mins": 30, "passenger_count": 2, "price_per_person": 320_000,
            },
            {
                "transport_id": "d02-ret", "direction": "RETURN", "transport_mode": "BUS",
                "meeting_at": "2027-06-12T15:00:00+07:00", "departure_at": "2027-06-12T15:30:00+07:00",
                "arrival_at": "2027-06-12T21:30:00+07:00",
                "departure_latitude": 11.9255, "departure_longitude": 108.4455,
                "buffer_before_mins": 30, "passenger_count": 2, "price_per_person": 320_000,
            },
        ],
        "accommodations": [{
            "accommodation_id": "d02-stay", "place_id": "homestay_dalat_001",
            "name": "Nhà Gió Homestay (Túi Mơ To Stays)",
            "latitude": 11.9545, "longitude": 108.4895,
            "checkin_at": "2027-06-11T14:00:00+07:00", "checkout_at": "2027-06-12T12:00:00+07:00",
            "checkin_duration_mins": 45, "checkout_duration_mins": 45,
            "room_count": 1, "room_capacity": 2, "guest_count": 2, "price_per_room_per_night": 650_000,
        }],
    }

    real_client = httpx.AsyncClient

    def _run_with_mocked_start_time(day1_start: str, day1_end: str):
        calls = 0
        seen_guidance = []

        def _handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            body = json.loads(request.content.decode("utf-8"))
            u_payload = json.loads(body["contents"][0]["parts"][0]["text"])
            seen_guidance.append(u_payload.get("activity_window_travel_guidance"))
            # Pick two shortlisted non-accommodation places open during both 09:00-10:00 and 14:45-16:30
            shortlist = [
                p for p in u_payload["places"]
                if p.get("id") != "homestay_dalat_001"
                and (p.get("open_time") or "09:00") <= "09:00"
                and (p.get("close_time") or "17:00") >= "17:00"
            ]
            if len(shortlist) < 2:
                shortlist = [p for p in u_payload["places"] if p.get("id") != "homestay_dalat_001"]
            p1, p2 = shortlist[0]["id"], shortlist[1]["id"]
            draft = {
                "status": "draft",
                "plan": {
                    "days": [
                        {"day_number": 1, "stops": [{"place_id": p1, "start_time": day1_start, "end_time": day1_end, "ai_reason": "Điểm tham quan chiều ngày 1."}]},
                        {"day_number": 2, "stops": [{"place_id": p2, "start_time": "09:00", "end_time": "10:00", "ai_reason": "Điểm tham quan sáng ngày 2."}]},
                    ]
                },
                "failure": None,
            }
            return httpx.Response(200, json={
                "candidates": [{"content": {"parts": [{"text": json.dumps(draft, ensure_ascii=False)}]}, "finishReason": "STOP"}],
            }, request=request)

        from app.modules.planning import planning_service as ps
        monkeypatch.setattr(ps.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(_handler), **kw))
        resp = client.post("/api/v1/trips/generate", json=d02_req, headers=headers)
        return resp, calls, seen_guidance

    # Invalid off-site boundary stop at exact 14:45 -> rejected HTTP 422 (with fallback off), ONLY 1 Gemini call
    from app.core.config import settings as _cfg
    monkeypatch.setattr(_cfg, "PLANNING_FALLBACK_ENABLED", False)
    resp_bad, calls_bad, guidance_bad = _run_with_mocked_start_time("14:45", "16:00")
    assert resp_bad.status_code == 422, resp_bad.text
    assert calls_bad == 1
    assert guidance_bad[0] is not None and any(
        g.get("after_fixed_event", {}).get("offsite_recommended_earliest_start") == "15:15"
        for g in guidance_bad[0]
    )

    # Valid off-site stop at 15:15 -> accepted HTTP 201, ONLY 1 Gemini call
    resp_ok, calls_ok, _ = _run_with_mocked_start_time("15:15", "16:30")
    assert resp_ok.status_code == 201, resp_ok.text
    assert calls_ok == 1


# ---------------------------------------------------------------------------
# Phase D-R3 regression tests (Budget Reserves Integration) — 0 Gemini calls
# ---------------------------------------------------------------------------

def test_r3_1_budget_reserves_schema_validation_and_backward_compatibility():
    """D-R3.1: Validate BudgetReservesInput rejects invalid values and omitting budget_reserves preserves legacy behavior."""
    from pydantic import ValidationError
    from app.modules.planning.json_schemas import BudgetReservesInput, BudgetReservesUpdateRequest, GenerateTripRequest

    # Valid input
    valid = BudgetReservesInput.model_validate({
        "meals_vnd": 1_800_000,
        "local_transport_vnd": 600_000,
        "contingency_vnd": 500_000,
        "meals_includes_itinerary_food": True,
    })
    assert str(valid.meals_vnd) == "1800000"
    assert valid.meals_includes_itinerary_food is True

    # Invalid values MUST be rejected
    bad_payloads = [
        {"meals_vnd": -1},
        {"local_transport_vnd": -100},
        {"contingency_vnd": float("nan")},
        {"meals_vnd": float("inf")},
        {"meals_vnd": float("-inf")},
        {"meals_vnd": "NaN"},
        {"meals_vnd": "Infinity"},
        {"meals_vnd": True},
        {"meals_vnd": "not_a_number"},
        {"meals_vnd": 10_000_000_000},  # exceeds max_digits=12
        {"meals_includes_itinerary_food": "true"},
        {"meals_includes_itinerary_food": 1},
        {"meals_vnd": 100, "unknown_field": 1},
    ]
    for bad in bad_payloads:
        with pytest.raises(ValidationError):
            BudgetReservesInput.model_validate(bad)

    # BudgetReservesUpdateRequest requires at least one of budget_reserves or total_budget
    with pytest.raises(ValidationError):
        BudgetReservesUpdateRequest.model_validate({"expected_revision": 1})

    # Legacy GenerateTripRequest backward compatibility (omitted budget_reserves not emitted in model_dump)
    assert GenerateTripRequest().model_dump() == {"notes": "", "party_size": 1}

    # Legacy budget_summary backward compatibility when budget_reserves is omitted
    legacy_summary = compute_trip_budget_summary(
        total_budget=8_500_000,
        party_size=4,
        itinerary_rows=(),
        places_by_id={},
        logistics={
            "transportation": [
                {"direction": "OUTBOUND", "passenger_count": 4, "total_cost": "1160000.00"},
                {"direction": "RETURN", "passenger_count": 4, "total_cost": "1160000.00"},
            ],
            "accommodations": [
                {"nights": 2, "room_count": 2, "room_capacity": 2, "guest_count": 4, "total_cost": "1800000.00"},
            ],
        },
    )
    assert legacy_summary["budget_reserves"] is None
    assert legacy_summary["meal_accounting_mode"] is None
    assert legacy_summary["estimate_scope"] == "known_trip_costs_complete"
    assert legacy_summary["known_estimated_total"] == 4_120_000.0
    assert legacy_summary["remaining_budget"] == 4_380_000.0


def test_r3_3_d03_mandatory_reserves_regression_and_meal_accounting_modes():
    """D-R3.3: Verify mandatory D03 numbers (remaining=1.48M, 2M non-food -> 9.02M allocated / 520k overrun),
    exact boundary, both meal accounting modes (ENVELOPE_MAX vs ADDITIVE), and honest unknown food prices."""
    from types import SimpleNamespace
    from app.modules.planning.logistics_service import compute_activity_budget_context

    d03_logistics = {
        "transportation": [
            {"direction": "OUTBOUND", "passenger_count": 4, "total_cost": "1160000.00"},
            {"direction": "RETURN", "passenger_count": 4, "total_cost": "1160000.00"},
        ],
        "accommodations": [
            {"nights": 2, "room_count": 2, "room_capacity": 2, "guest_count": 4, "total_cost": "1800000.00"},
        ],
    }
    reserves_env = {
        "meals_vnd": 1_800_000,
        "local_transport_vnd": 600_000,
        "contingency_vnd": 500_000,
        "meals_includes_itinerary_food": True,
    }
    reserves_add = {**reserves_env, "meals_includes_itinerary_food": False}

    # 1. Remaining discretionary activity budget = 1,480,000 VND
    ab = compute_activity_budget_context(
        total_budget=8_500_000, party_size=4, logistics=d03_logistics, budget_reserves=reserves_env,
    )
    assert ab["logistics_min_vnd"] == 4_120_000.0
    assert ab["total_reserves_vnd"] == 2_900_000.0
    assert ab["committed_min_vnd"] == 7_020_000.0
    assert ab["remaining_min_vnd"] == 1_480_000.0
    assert ab["remaining_max_vnd"] == 1_480_000.0
    assert ab["meal_accounting_mode"] == "ENVELOPE_MAX"

    # Helper places (per_person ticket_price * 4 travelers)
    non_food_2m = {
        "id": "act_2m", "name": "Công viên giải trí VIP", "category": "Vui chơi",
        "open_time": "08:00", "close_time": "18:00", "ticket_price": 500_000,  # 500k * 4 = 2,000,000
        "latitude": 11.94, "longitude": 108.44, "is_indoor": True, "verification_status": "verified",
    }
    non_food_148m = {
        **non_food_2m, "id": "act_148m", "name": "Bảo tàng nghệ thuật", "ticket_price": 370_000,  # 370k * 4 = 1,480,000
    }
    food_400k = {
        "id": "food_400k", "name": "Nhà hàng Đà Lạt", "category": "Nhà hàng",
        "open_time": "08:00", "close_time": "22:00", "ticket_price": 100_000,  # 100k * 4 = 400,000
        "latitude": 11.94, "longitude": 108.44, "is_indoor": True, "verification_status": "verified",
    }
    food_2m = {
        **food_400k, "id": "food_2m", "name": "Nhà hàng Fine Dining", "ticket_price": 500_000,  # 500k * 4 = 2,000,000
    }
    food_unknown = {
        **food_400k, "id": "food_unk", "name": "Quán ăn chưa rõ giá", "ticket_price": None,
        "price_metadata": {"price_type": "unknown", "unit": "unknown"},
    }
    places = {p["id"]: p for p in (non_food_2m, non_food_148m, food_400k, food_2m, food_unknown)}

    # 2. Mandatory D03 overrun: 2,000,000 non-food -> expected=8,520,000, allocated=9,020,000, overrun=520,000 -> REJECT!
    row_2m = [SimpleNamespace(place_id="act_2m", estimated_cost=2_000_000.0)]
    sum_over = compute_trip_budget_summary(
        total_budget=8_500_000, party_size=4, itinerary_rows=row_2m, places_by_id=places,
        logistics=d03_logistics, budget_reserves=reserves_env,
    )
    assert sum_over["expected_expenditure_total"] == 8_520_000.0  # excludes 500k contingency
    assert sum_over["allocated_budget_total"] == 9_020_000.0      # includes 500k contingency
    assert sum_over["remaining_budget"] == -520_000.0
    assert sum_over["within_budget_certain"] is False

    hc_base = {
        "has_logistics_budget": True,
        "logistics_min_cost": 4_120_000.0,
        "logistics_max_cost": 4_120_000.0,
        "logistics_has_unknown": False,
        "logistics_has_lower_bound": False,
        "logistics_has_strict_lower_bound": False,
        "budget_reserves": reserves_env,
    }
    rep_over = asyncio.run(check_plan_feasibility(
        [[{"place_id": "act_2m", "start_time": "09:00", "end_time": "11:00"}]],
        places, start_date=date(2027, 6, 18), total_budget=8_500_000, party_size=4, hard_constraints=hc_base,
    ))
    assert rep_over.feasible is False
    assert any("ngân sách" in m.lower() or "vượt" in m.lower() for m in rep_over.issues)

    # 3. Exact boundary (1,480,000 non-food) + 400,000 scheduled restaurant under ENVELOPE_MAX (no double-counting!)
    rows_env_ok = [
        SimpleNamespace(place_id="act_148m", estimated_cost=1_480_000.0),
        SimpleNamespace(place_id="food_400k", estimated_cost=400_000.0),
    ]
    sum_env_ok = compute_trip_budget_summary(
        total_budget=8_500_000, party_size=4, itinerary_rows=rows_env_ok, places_by_id=places,
        logistics=d03_logistics, budget_reserves=reserves_env,
    )
    assert sum_env_ok["effective_food_total"] == 1_800_000.0  # max(1.8M, 400k) = 1.8M (NOT 2.2M!)
    assert sum_env_ok["expected_expenditure_total"] == 8_000_000.0
    assert sum_env_ok["allocated_budget_total"] == 8_500_000.0
    assert sum_env_ok["remaining_budget"] == 0.0
    assert sum_env_ok["within_budget_certain"] is True

    rep_env_ok = asyncio.run(check_plan_feasibility(
        [[
            {"place_id": "act_148m", "start_time": "09:00", "end_time": "11:00"},
            {"place_id": "food_400k", "start_time": "12:00", "end_time": "13:00"},
        ]],
        places, start_date=date(2027, 6, 18), total_budget=8_500_000, party_size=4, hard_constraints=hc_base,
    ))
    assert rep_env_ok.feasible is True

    # 4. Same stops under ADDITIVE (meals_includes_itinerary_food=False) -> 8,900,000 > 8,500,000 -> REJECT!
    sum_add_over = compute_trip_budget_summary(
        total_budget=8_500_000, party_size=4, itinerary_rows=rows_env_ok, places_by_id=places,
        logistics=d03_logistics, budget_reserves=reserves_add,
    )
    assert sum_add_over["effective_food_total"] == 2_200_000.0  # 1.8M + 400k
    assert sum_add_over["allocated_budget_total"] == 8_900_000.0
    assert sum_add_over["within_budget_certain"] is False

    rep_add_over = asyncio.run(check_plan_feasibility(
        [[
            {"place_id": "act_148m", "start_time": "09:00", "end_time": "11:00"},
            {"place_id": "food_400k", "start_time": "12:00", "end_time": "13:00"},
        ]],
        places, start_date=date(2027, 6, 18), total_budget=8_500_000, party_size=4,
        hard_constraints={**hc_base, "budget_reserves": reserves_add},
    ))
    assert rep_add_over.feasible is False

    # 5. Scheduled food exceeding meal envelope (2,000,000 > 1,800,000) + 1,480,000 non-food -> 8,700,000 -> REJECT!
    rep_food_overshoot = asyncio.run(check_plan_feasibility(
        [[
            {"place_id": "act_148m", "start_time": "09:00", "end_time": "11:00"},
            {"place_id": "food_2m", "start_time": "12:00", "end_time": "13:00"},
        ]],
        places, start_date=date(2027, 6, 18), total_budget=8_500_000, party_size=4, hard_constraints=hc_base,
    ))
    assert rep_food_overshoot.feasible is False

    # 6. Unknown food price under ENVELOPE_MAX -> never treated as zero (within_budget_certain=None)!
    sum_unk_food = compute_trip_budget_summary(
        total_budget=8_500_000, party_size=4,
        itinerary_rows=[SimpleNamespace(place_id="food_unk", estimated_cost=None)],
        places_by_id=places, logistics=d03_logistics, budget_reserves=reserves_env,
    )
    assert sum_unk_food["has_unknown_costs"] is True
    assert sum_unk_food["within_budget_certain"] is None


def test_r3_2_and_r3_4_reserves_persistence_occ_and_workflow_integration(client, db_session, monkeypatch):
    """D-R3.2 & D-R3.4: End-to-end reserves persistence, OCC, update/clear, preservation on regeneration,
    pre-Gemini gate, post-Gemini meal non-double-counting, manual-edit rejection, and apply gating."""
    import json
    import httpx
    from app.core.config import settings
    from app.modules.planning import planning_service as ps

    seed_places_from_file(db_session)
    headers = _create_owner(db_session, "r3_workflow_owner")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "mock-offline-r3-key")

    # Seed deterministic verified test places (high rating so reranker shortlists them reliably)
    p_nonfood = Place(
        id="r3_expensive_park", name="Khu du lịch R3", city="Đà Lạt", category="Vui chơi",
        latitude=11.9400, longitude=108.4400, open_time="08:00", close_time="20:00",
        ticket_price=500_000, rating_score=5.0, is_indoor=True, verification_status="verified",
    )
    p_food = Place(
        id="r3_restaurant", name="Nhà hàng Đặc sản R3", city="Đà Lạt", category="Nhà hàng",
        latitude=11.9410, longitude=108.4410, open_time="08:00", close_time="21:00",
        ticket_price=200_000, rating_score=5.0, is_indoor=True, verification_status="verified",
    )
    p_cheap = Place(
        id="r3_cheap_cafe", name="Cafe R3", city="Đà Lạt", category="Cafe",
        latitude=11.9420, longitude=108.4420, open_time="08:00", close_time="21:00",
        ticket_price=50_000, rating_score=5.0, is_indoor=True, verification_status="verified",
    )
    p_day3 = Place(
        id="r3_museum", name="Bảo tàng R3", city="Đà Lạt", category="Văn hóa",
        latitude=11.9430, longitude=108.4430, open_time="08:00", close_time="21:00",
        ticket_price=50_000, rating_score=5.0, is_indoor=True, verification_status="verified",
    )
    db_session.add_all([p_nonfood, p_food, p_cheap, p_day3])
    db_session.commit()

    # 1. Create trip with D03 mandatory logistics + budget_reserves (remaining discretionary = 1,480,000)
    r_create = client.post("/api/v1/trips", json={
        "title": "R3 Full Workflow",
        "origin_city": "TP.HCM",
        "destination": "Đà Lạt",
        "start_date": "2027-06-18",
        "end_date": "2027-06-20",
        "budget": 8_500_000,
        "num_people": 4,
        "transportation": [
            {
                "transport_id": "r3-out", "direction": "OUTBOUND", "transport_mode": "BUS",
                "departure_at": "2027-06-18T06:00:00+07:00", "arrival_at": "2027-06-18T12:00:00+07:00",
                "arrival_latitude": 11.9255, "arrival_longitude": 108.4455,
                "buffer_after_mins": 30, "passenger_count": 4, "price_per_person": 290_000,
            },
            {
                "transport_id": "r3-ret", "direction": "RETURN", "transport_mode": "BUS",
                "meeting_at": "2027-06-20T15:00:00+07:00", "departure_at": "2027-06-20T15:30:00+07:00",
                "arrival_at": "2027-06-20T21:30:00+07:00",
                "departure_latitude": 11.9255, "departure_longitude": 108.4455,
                "buffer_before_mins": 30, "passenger_count": 4, "price_per_person": 290_000,
            },
        ],
        "accommodations": [{
            "accommodation_id": "r3-stay", "place_id": "homestay_dalat_011",
            "name": "Củi Homestay", "latitude": 11.9545, "longitude": 108.4895,
            "checkin_at": "2027-06-18T14:00:00+07:00", "checkout_at": "2027-06-20T12:00:00+07:00",
            "room_count": 2, "room_capacity": 2, "guest_count": 4, "price_per_room_per_night": 450_000,
        }],
        "budget_reserves": {
            "meals_vnd": 1_800_000,
            "local_transport_vnd": 600_000,
            "contingency_vnd": 500_000,
            "meals_includes_itinerary_food": True,
        },
    }, headers=headers)
    assert r_create.status_code == 201, r_create.text
    created = r_create.json()
    tid = created["trip_id"]
    rev1 = created["revision"]
    assert created["budget_reserves"]["meals_vnd"] == 1_800_000.0
    assert created["budget_reserves"]["total_reserves_vnd"] == 2_900_000.0
    assert created["budget_summary"]["remaining_budget"] == 1_480_000.0

    # Verify GET /logistics exposes reserves identically
    r_logi = client.get(f"/api/v1/trips/{tid}/logistics", headers=headers)
    assert r_logi.status_code == 200
    assert r_logi.json()["budget_reserves"] == created["budget_reserves"]

    # 2. Regeneration (POST /trips/{id}/generate with OMITTED budget_reserves) MUST preserve reserves!
    #    Mock Gemini schedules r3_restaurant (800k, covered by 1.8M meal reserve!) + r3_cheap_cafe (200k).
    real_client = httpx.AsyncClient
    captured_contexts = []

    def _mock_gen_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        u_ctx = json.loads(body["contents"][0]["parts"][0]["text"])
        captured_contexts.append(u_ctx)
        shortlisted_ids = {p["id"] for p in u_ctx["places"]}
        d1_pid = "r3_restaurant" if "r3_restaurant" in shortlisted_ids else next(p["id"] for p in u_ctx["places"] if p["id"] != "homestay_dalat_011")
        d2_pid = "r3_cheap_cafe" if "r3_cheap_cafe" in shortlisted_ids else next(p["id"] for p in u_ctx["places"] if p["id"] not in ("homestay_dalat_011", d1_pid))
        d3_pid = "r3_museum" if "r3_museum" in shortlisted_ids else next(p["id"] for p in u_ctx["places"] if p["id"] not in ("homestay_dalat_011", d1_pid, d2_pid))
        draft = {
            "status": "draft",
            "plan": {
                "days": [
                    {"day_number": 1, "stops": [{"place_id": d1_pid, "start_time": "15:30", "end_time": "17:00", "ai_reason": "Ăn uống địa phương."}]},
                    {"day_number": 2, "stops": [{"place_id": d2_pid, "start_time": "09:00", "end_time": "10:30", "ai_reason": "Cà phê sáng."}]},
                    {"day_number": 3, "stops": [{"place_id": d3_pid, "start_time": "09:00", "end_time": "10:00", "ai_reason": "Tham quan sáng."}]},
                ]
            },
            "failure": None,
        }
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": json.dumps(draft, ensure_ascii=False)}]}, "finishReason": "STOP"}],
        }, request=request)

    monkeypatch.setattr(ps.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(_mock_gen_handler), **kw))
    r_gen = client.post(f"/api/v1/trips/{tid}/generate", json={"notes": "Tạo lịch", "party_size": 4}, headers=headers)
    assert r_gen.status_code == 200, r_gen.text
    gen_body = r_gen.json()
    assert gen_body["budget_reserves"]["meals_vnd"] == 1_800_000.0  # Preserved!
    assert captured_contexts[0]["activity_budget_vnd"]["remaining_max_vnd"] == 1_480_000.0
    assert captured_contexts[0]["activity_budget_vnd"]["meals_includes_itinerary_food"] is True
    rev2 = gen_body["revision"]
    assert rev2 == rev1 + 1

    # 3. Manual edit adding r3_expensive_park (2,000,000 > 1,480,000 remaining) -> REJECTED HTTP 409, DB untouched!
    before_trip = db_session.get(Trip, tid)
    before_meta = dict(before_trip.budget_breakdown or {})
    before_rows = [(r.id, r.place_id, r.start_time, r.end_time) for r in db_session.query(Itinerary).filter(Itinerary.trip_id == tid).order_by(Itinerary.day_number, Itinerary.order_index).all()]
    r_bad_edit = client.put(f"/api/v1/trips/{tid}/manual-edit", json={
        "days": [
            {"day_number": 1, "items": [{"place_id": "r3_expensive_park", "start_time": "15:30", "end_time": "17:00"}]},
            {"day_number": 2, "items": [{"place_id": "r3_cheap_cafe", "start_time": "09:00", "end_time": "10:30"}]},
            {"day_number": 3, "items": [{"place_id": "dalat_e20d6b0f1e", "start_time": "09:00", "end_time": "10:00"}]},
        ]
    }, headers=headers)
    assert r_bad_edit.status_code == 409
    db_session.expire_all()
    assert dict(db_session.get(Trip, tid).budget_breakdown or {}) == before_meta
    assert [(r.id, r.place_id, r.start_time, r.end_time) for r in db_session.query(Itinerary).filter(Itinerary.trip_id == tid).order_by(Itinerary.day_number, Itinerary.order_index).all()] == before_rows

    # 4. PATCH /budget-reserves: stale revision -> 409; over-budget reserve increase -> 409 (DB untouched!)
    r_stale = client.patch(
        f"/api/v1/trips/{tid}/budget-reserves",
        json={"budget_reserves": {"meals_vnd": 1_800_000, "local_transport_vnd": 600_000, "contingency_vnd": 600_000}, "expected_revision": rev1},
        headers=headers,
    )
    assert r_stale.status_code == 409
    assert r_stale.json()["error"]["code"] == "CONCURRENT_MODIFICATION"

    r_over_res = client.patch(
        f"/api/v1/trips/{tid}/budget-reserves",
        json={"budget_reserves": {"meals_vnd": 4_000_000, "local_transport_vnd": 1_000_000, "contingency_vnd": 500_000}, "expected_revision": rev2},
        headers=headers,
    )
    assert r_over_res.status_code == 409
    assert r_over_res.json()["error"]["code"] == "BUDGET_EXCEEDED"
    db_session.expire_all()
    assert db_session.get(Trip, tid).budget_breakdown["_revision"] == rev2
    assert db_session.get(Trip, tid).budget_breakdown["_budget_reserves"]["meals_vnd"] == "1800000.00"

    # 5. Pre-Gemini required-place budget gate with reserves:
    #    Seed r3_expensive_park (2M > 1.48M) into DRAFT, trigger replan-feedback rejecting Day 2 -> HTTP 422 with 0 Gemini calls!
    called_after_gate = False
    def _forbid_handler(request: httpx.Request) -> httpx.Response:
        nonlocal called_after_gate
        called_after_gate = True
        raise AssertionError("Pre-Gemini reserve budget gate must block before calling Gemini")

    monkeypatch.setattr(ps.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(_forbid_handler), **kw))
    d1_row = db_session.query(Itinerary).filter(Itinerary.trip_id == tid, Itinerary.day_number == 1).first()
    d2_row = db_session.query(Itinerary).filter(Itinerary.trip_id == tid, Itinerary.day_number == 2).first()
    orig_d1_pid = d1_row.place_id
    d1_row.place_id = "r3_expensive_park"
    db_session.commit()
    r_gate = client.post(
        f"/api/v1/trips/{tid}/replan-feedback",
        json={"rejected_item_ids": [d2_row.id], "custom_feedback": "Đổi quán"},
        headers=headers,
    )
    assert r_gate.status_code == 422
    assert called_after_gate is False
    # Restore valid Day 1 stop (r3_restaurant, covered by meal reserve) and verify POST /apply succeeds -> ACTIVE!
    d1_row.place_id = orig_d1_pid
    db_session.commit()
    r_apply = client.post(f"/api/v1/trips/{tid}/apply", json={"expected_revision": rev2}, headers=headers)
    assert r_apply.status_code == 200, r_apply.text
    applied = r_apply.json()
    assert applied["status"] == "ACTIVE"
    assert applied["budget_reserves"]["meals_vnd"] == 1_800_000.0
    rev3 = applied["revision"]

    # 6. Explicit clear via PATCH /budget-reserves (budget_reserves: null) cleanly removes _budget_reserves
    r_clear = client.patch(
        f"/api/v1/trips/{tid}/budget-reserves",
        json={"budget_reserves": None, "expected_revision": rev3},
        headers=headers,
    )
    assert r_clear.status_code == 200, r_clear.text
    cleared = r_clear.json()
    assert cleared["budget_reserves"] is None
    assert cleared["revision"] == rev3 + 1
    db_session.expire_all()
    assert "_budget_reserves" not in (db_session.get(Trip, tid).budget_breakdown or {})

    # 7. Direct planning_service.generate_plan() post-Gemini meal non-double-counting check:
    #    1,000,000 restaurant + 1,200,000 non-food = 2,200,000 raw > 1,480,000 remaining:
    #    - Under meals_includes_itinerary_food=True (meals_vnd=1,800,000): MUST SUCCEED (discretionary=1.2M <= 1.48M)!
    #    - Under meals_includes_itinerary_food=False (ADDITIVE): MUST REJECT HTTP 502 (2.2M > 1.48M)!
    from fastapi import HTTPException
    mini_places = [
        {"id": "mp_food", "name": "Nhà hàng Mini", "category": "Nhà hàng", "open_time": "08:00", "close_time": "22:00", "ticket_price": 250_000, "verification_status": "verified"},
        {"id": "mp_act", "name": "Công viên Mini", "category": "Vui chơi", "open_time": "08:00", "close_time": "22:00", "ticket_price": 300_000, "verification_status": "verified"},
    ]

    def _mini_handler(request: httpx.Request) -> httpx.Response:
        draft = {
            "status": "draft",
            "plan": {"days": [{"day_number": 1, "stops": [
                {"place_id": "mp_food", "start_time": "12:00", "end_time": "13:00", "ai_reason": "Ăn trưa."},
                {"place_id": "mp_act", "start_time": "14:00", "end_time": "16:00", "ai_reason": "Tham quan."},
            ]}]},
            "failure": None,
        }
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": json.dumps(draft, ensure_ascii=False)}]}, "finishReason": "STOP"}],
        }, request=request)

    monkeypatch.setattr(ps.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(_mini_handler), **kw))
    ctx_env = {
        "start_date": "2027-06-18",
        "party_size": 4,
        "places": mini_places,
        "activity_budget_vnd": {
            "remaining_max_vnd": 1_480_000.0,
            "meals_reserve_vnd": 1_800_000.0,
            "meals_includes_itinerary_food": True,
            "budget_reserves": {"meals_vnd": 1_800_000.0, "local_transport_vnd": 600_000.0, "contingency_vnd": 500_000.0, "meals_includes_itinerary_food": True},
        },
    }
    res_env = asyncio.run(ps.generate_plan(ctx_env, allowed_place_ids={"mp_food", "mp_act"}, expected_days=1))
    assert res_env.status == "draft" and len(res_env.plan.days[0].stops) == 2

    ctx_add = {
        **ctx_env,
        "activity_budget_vnd": {
            **ctx_env["activity_budget_vnd"],
            "meals_includes_itinerary_food": False,
            "budget_reserves": {**ctx_env["activity_budget_vnd"]["budget_reserves"], "meals_includes_itinerary_food": False},
        },
    }
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(ps.generate_plan(ctx_add, allowed_place_ids={"mp_food", "mp_act"}, expected_days=1))
    assert exc_info.value.status_code == 502


def test_r3_hotfix_logistics_update_preserves_and_enforces_existing_reserves(
    client, db_session
):
    """Phase D Final Hotfix Item 1: PUT /logistics enforces effective reserves even when budget_reserves is omitted."""
    import copy
    from app.database.models import Trip

    headers = _create_owner(db_session, "r3_hotfix_logistics_owner")
    base_reserves = {
        "meals_vnd": 1_800_000,
        "local_transport_vnd": 600_000,
        "contingency_vnd": 500_000,
        "meals_includes_itinerary_food": True,
    }
    base_transport = [
        {
            "transport_id": "hf-out", "direction": "OUTBOUND", "transport_mode": "BUS",
            "departure_at": "2027-06-18T06:00:00+07:00", "arrival_at": "2027-06-18T12:00:00+07:00",
            "arrival_latitude": 11.9255, "arrival_longitude": 108.4455,
            "buffer_after_mins": 30, "passenger_count": 4, "price_per_person": 290_000,
        },
        {
            "transport_id": "hf-ret", "direction": "RETURN", "transport_mode": "BUS",
            "meeting_at": "2027-06-20T15:00:00+07:00", "departure_at": "2027-06-20T15:30:00+07:00",
            "arrival_at": "2027-06-20T21:30:00+07:00",
            "departure_latitude": 11.9255, "departure_longitude": 108.4455,
            "buffer_before_mins": 30, "passenger_count": 4, "price_per_person": 290_000,
        },
    ]  # 2,320,000 VND
    stay_1800k = [{
        "accommodation_id": "hf-stay", "name": "Củi Homestay",
        "latitude": 11.9545, "longitude": 108.4895,
        "checkin_at": "2027-06-18T14:00:00+07:00", "checkout_at": "2027-06-20T12:00:00+07:00",
        "room_count": 2, "room_capacity": 2, "guest_count": 4, "price_per_room_per_night": 450_000,
    }]  # 1,800,000 VND

    # 1. Create trip: budget 8.5M, reserves 2.9M, initial logistics 4.12M (total 7.02M -> 1.48M remaining).
    r_create = client.post("/api/v1/trips", json={
        "destination": "Đà Lạt", "origin_city": "TP. Hồ Chí Minh",
        "start_date": "2027-06-18", "end_date": "2027-06-20",
        "budget": 8_500_000, "num_people": 4,
        "transportation": base_transport,
        "accommodations": stay_1800k,
        "budget_reserves": base_reserves,
    }, headers=headers)
    assert r_create.status_code == 201, r_create.text
    tid = r_create.json()["trip_id"]
    rev1 = r_create.json()["revision"]

    before_trip = db_session.get(Trip, tid)
    before_meta = copy.deepcopy(dict(before_trip.budget_breakdown or {}))
    before_checklist = copy.deepcopy(before_trip.checklist_items)
    before_budget = before_trip.total_budget
    before_status = before_trip.status

    # 2. Mandatory regression case: PUT /logistics OMITTING budget_reserves with logistics = 5,720,000
    #    (2,320,000 transport + 3,400,000 accommodation). Existing reserves = 2,900,000.
    #    Total allocation = 8,620,000 > 8,500,000 (0 itinerary costs). Must reject HTTP 409 and leave DB unchanged!
    stay_3400k = [{**stay_1800k[0], "price_per_room_per_night": 850_000}]  # 2 rooms * 2 nights * 850k = 3,400,000
    r_over = client.put(f"/api/v1/trips/{tid}/logistics", json={
        "transportation": base_transport,
        "accommodations": stay_3400k,
        "expected_revision": rev1,
    }, headers=headers)
    assert r_over.status_code == 409, r_over.text
    err_body = r_over.json()
    assert err_body["error"]["code"] == "BUDGET_EXCEEDED"
    assert err_body["detail"]["budget_summary"]["allocated_budget_total"] == 8_620_000.0
    assert err_body["detail"]["budget_summary"]["within_budget_certain"] is False

    db_session.expire_all()
    after_trip = db_session.get(Trip, tid)
    assert dict(after_trip.budget_breakdown or {}) == before_meta
    assert after_trip.budget_breakdown["_revision"] == rev1
    assert after_trip.checklist_items == before_checklist
    assert after_trip.total_budget == before_budget
    assert after_trip.status == before_status

    # 3. Positive case: valid PUT /logistics OMITTING budget_reserves (5,000,000 + 2,900,000 = 7,900,000 <= 8,500,000)
    #    MUST succeed and preserve existing stored reserves identically.
    stay_2680k = [{**stay_1800k[0], "price_per_room_per_night": 670_000}]  # 2 * 2 * 670k = 2,680,000
    r_ok = client.put(f"/api/v1/trips/{tid}/logistics", json={
        "transportation": base_transport,
        "accommodations": stay_2680k,
        "expected_revision": rev1,
    }, headers=headers)
    assert r_ok.status_code == 200, r_ok.text
    ok_body = r_ok.json()
    assert ok_body["revision"] == rev1 + 1
    assert ok_body["budget_reserves"]["total_reserves_vnd"] == 2_900_000.0
    assert ok_body["budget_reserves"]["meals_vnd"] == 1_800_000.0
    assert ok_body["budget_summary"]["allocated_budget_total"] == 7_900_000.0
    assert ok_body["budget_summary"]["within_budget_certain"] is True
    rev2 = ok_body["revision"]

    # 4. Explicit replacement reserves in PUT /logistics:
    #    - Over-budget replacement (5,000,000 + 3,600,000 = 8,600,000 > 8,500,000) -> HTTP 409, DB untouched!
    r_over_rep = client.put(f"/api/v1/trips/{tid}/logistics", json={
        "transportation": base_transport,
        "accommodations": stay_2680k,
        "budget_reserves": {
            "meals_vnd": 2_500_000, "local_transport_vnd": 600_000,
            "contingency_vnd": 500_000, "meals_includes_itinerary_food": True,
        },
        "expected_revision": rev2,
    }, headers=headers)
    assert r_over_rep.status_code == 409
    assert r_over_rep.json()["error"]["code"] == "BUDGET_EXCEEDED"
    db_session.expire_all()
    assert db_session.get(Trip, tid).budget_breakdown["_revision"] == rev2
    assert db_session.get(Trip, tid).budget_breakdown["_budget_reserves"]["meals_vnd"] == "1800000.00"

    #    - Valid replacement (5,720,000 + 2,500,000 = 8,220,000 <= 8,500,000) -> HTTP 200!
    r_valid_rep = client.put(f"/api/v1/trips/{tid}/logistics", json={
        "transportation": base_transport,
        "accommodations": stay_3400k,
        "budget_reserves": {
            "meals_vnd": 1_500_000, "local_transport_vnd": 500_000,
            "contingency_vnd": 500_000, "meals_includes_itinerary_food": True,
        },
        "expected_revision": rev2,
    }, headers=headers)
    assert r_valid_rep.status_code == 200, r_valid_rep.text
    assert r_valid_rep.json()["budget_reserves"]["total_reserves_vnd"] == 2_500_000.0
    assert r_valid_rep.json()["budget_summary"]["allocated_budget_total"] == 8_220_000.0
    rev3 = r_valid_rep.json()["revision"]

    # 5. Explicit null in PUT /logistics intentionally clears reserves -> HTTP 200, _budget_reserves deleted.
    r_clear = client.put(f"/api/v1/trips/{tid}/logistics", json={
        "transportation": base_transport,
        "accommodations": stay_3400k,
        "budget_reserves": None,
        "expected_revision": rev3,
    }, headers=headers)
    assert r_clear.status_code == 200, r_clear.text
    assert r_clear.json()["budget_reserves"] is None
    assert r_clear.json()["revision"] == rev3 + 1
    db_session.expire_all()
    assert "_budget_reserves" not in (db_session.get(Trip, tid).budget_breakdown or {})


def test_r3_hotfix_consistent_budget_violations_strict_lower_bound_unknown_and_create_trip(
    client, db_session
):
    """Phase D Final Hotfix Item 2: authoritative within_budget_certain across PATCH, PUT /logistics, and POST /trips."""
    from app.database.models import Itinerary, Place, Trip

    headers = _create_owner(db_session, "r3_hotfix_budget_owner")

    # Seed non-food catalog stops: strict > lower bound, non-strict >= lower bound, and UNKNOWN price.
    strict_lb_place = Place(
        id="hf_strict_lb", name="Trải nghiệm cận dưới chặt", city="Đà Lạt", category="Vui chơi",
        verification_status="verified", open_time="08:00", close_time="20:00",
        ticket_price=None,
        price_metadata={"price_type": "ticket", "unit": "per_person", "operator": ">", "price_min": 370_000, "price_max": None},
        latitude=11.9410, longitude=108.4380, rating_score=4.8,
    )  # 4 * >370k = >1,480,000 VND
    nonstrict_lb_place = Place(
        id="hf_nonstrict_lb", name="Trải nghiệm cận dưới không chặt", city="Đà Lạt", category="Vui chơi",
        verification_status="verified", open_time="08:00", close_time="20:00",
        ticket_price=None,
        price_metadata={"price_type": "ticket", "unit": "per_person", "operator": ">=", "price_min": 370_000, "price_max": None},
        latitude=11.9420, longitude=108.4390, rating_score=4.8,
    )  # 4 * >=370k = >=1,480,000 VND
    unknown_place = Place(
        id="hf_unknown_price", name="Điểm chưa rõ giá", city="Đà Lạt", category="Tham quan",
        verification_status="verified", open_time="08:00", close_time="20:00",
        ticket_price=None,
        price_metadata={"price_type": "unknown", "unit": "unknown"},
        latitude=11.9430, longitude=108.4400, rating_score=4.7,
    )
    for p in (strict_lb_place, nonstrict_lb_place, unknown_place):
        db_session.merge(p)
    db_session.commit()

    base_transport = [
        {
            "transport_id": "hf2-out", "direction": "OUTBOUND", "transport_mode": "BUS",
            "departure_at": "2027-06-18T06:00:00+07:00", "arrival_at": "2027-06-18T12:00:00+07:00",
            "arrival_latitude": 11.9255, "arrival_longitude": 108.4455,
            "buffer_after_mins": 30, "passenger_count": 4, "price_per_person": 290_000,
        },
        {
            "transport_id": "hf2-ret", "direction": "RETURN", "transport_mode": "BUS",
            "meeting_at": "2027-06-20T15:00:00+07:00", "departure_at": "2027-06-20T15:30:00+07:00",
            "arrival_at": "2027-06-20T21:30:00+07:00",
            "departure_latitude": 11.9255, "departure_longitude": 108.4455,
            "buffer_before_mins": 30, "passenger_count": 4, "price_per_person": 290_000,
        },
    ]  # 2,320,000 VND
    stay_1800k = [{
        "accommodation_id": "hf2-stay", "name": "Củi Homestay",
        "latitude": 11.9545, "longitude": 108.4895,
        "checkin_at": "2027-06-18T14:00:00+07:00", "checkout_at": "2027-06-20T12:00:00+07:00",
        "room_count": 2, "room_capacity": 2, "guest_count": 4, "price_per_room_per_night": 450_000,
    }]  # 1,800,000 VND

    # 1. Audit POST /trips creation:
    #    1a. Definitely impossible reserve + logistics allocation -> HTTP 422 BUDGET_EXCEEDED, 0 trips created.
    trip_count_before = db_session.query(Trip).count()
    r_bad_create = client.post("/api/v1/trips", json={
        "destination": "Đà Lạt", "origin_city": "TP. Hồ Chí Minh",
        "start_date": "2027-06-18", "end_date": "2027-06-20",
        "budget": 8_500_000, "num_people": 4,
        "transportation": base_transport,
        "accommodations": [{**stay_1800k[0], "price_per_room_per_night": 850_000}],  # 5,720,000
        "budget_reserves": {
            "meals_vnd": 1_800_000, "local_transport_vnd": 600_000,
            "contingency_vnd": 500_000, "meals_includes_itinerary_food": True,
        },  # + 2,900,000 = 8,620,000 > 8,500,000
    }, headers=headers)
    assert r_bad_create.status_code == 422, r_bad_create.text
    assert r_bad_create.json()["error"]["code"] == "BUDGET_EXCEEDED"
    assert db_session.query(Trip).count() == trip_count_before

    #    1b. Reserves alone > budget -> HTTP 422 BUDGET_EXCEEDED, 0 trips created.
    r_bad_res_only = client.post("/api/v1/trips", json={
        "destination": "Đà Lạt", "start_date": "2027-06-18", "end_date": "2027-06-20",
        "budget": 2_000_000, "num_people": 2,
        "budget_reserves": {"meals_vnd": 1_500_000, "local_transport_vnd": 600_000, "contingency_vnd": 500_000},
    }, headers=headers)
    assert r_bad_res_only.status_code == 422
    assert r_bad_res_only.json()["error"]["code"] == "BUDGET_EXCEEDED"
    assert db_session.query(Trip).count() == trip_count_before

    #    1c. Reserve-enabled POST /trips with unpriced (UNKNOWN) logistics -> HTTP 201, UNKNOWN preserved!
    unpriced_bus = [{**base_transport[0], "price_per_person": None}]
    r_unk_create = client.post("/api/v1/trips", json={
        "destination": "Đà Lạt", "origin_city": "TP. Hồ Chí Minh",
        "start_date": "2027-06-18", "end_date": "2027-06-20",
        "budget": 8_500_000, "num_people": 4,
        "transportation": unpriced_bus,
        "budget_reserves": {"meals_vnd": 1_800_000, "local_transport_vnd": 600_000, "contingency_vnd": 500_000},
    }, headers=headers)
    assert r_unk_create.status_code == 201, r_unk_create.text
    assert r_unk_create.json()["budget_summary"]["has_unknown_costs"] is True
    assert r_unk_create.json()["budget_summary"]["within_budget_certain"] is None

    #    1d. Legacy POST /trips OMITTING budget_reserves preserves legacy incomplete-DRAFT creation even if logistics > budget.
    r_legacy_create = client.post("/api/v1/trips", json={
        "destination": "Đà Lạt", "origin_city": "TP. Hồ Chí Minh",
        "start_date": "2027-06-18", "end_date": "2027-06-20",
        "budget": 4_000_000, "num_people": 4,
        "transportation": base_transport,
        "accommodations": stay_1800k,  # 4,120,000 > 4,000,000 without reserves
    }, headers=headers)
    assert r_legacy_create.status_code == 201, r_legacy_create.text
    assert r_legacy_create.json()["budget_reserves"] is None

    # 2. Strict lower-bound equality (> 1,480,000) on PATCH /budget-reserves AND PUT /logistics:
    #    Create valid trip with budget 8.5M, logistics 4.12M, initial reserves 2.0M (total min = 6.12M).
    r_trip = client.post("/api/v1/trips", json={
        "destination": "Đà Lạt", "origin_city": "TP. Hồ Chí Minh",
        "start_date": "2027-06-18", "end_date": "2027-06-20",
        "budget": 8_500_000, "num_people": 4,
        "transportation": base_transport,
        "accommodations": stay_1800k,
        "budget_reserves": {"meals_vnd": 1_000_000, "local_transport_vnd": 500_000, "contingency_vnd": 500_000},
    }, headers=headers)
    assert r_trip.status_code == 201, r_trip.text
    tid = r_trip.json()["trip_id"]
    rev = r_trip.json()["revision"]

    # Attach strict lower-bound itinerary stop (> 1,480,000): 4.12M + >1.48M + 2.9M = >8.5M (estimated_min_total == 8.5M!).
    stop_row = Itinerary(
        trip_id=tid, place_id="hf_strict_lb", day_number=2, order_index=0,
        start_time="09:00", end_time="11:00", status="PENDING",
    )
    db_session.add(stop_row)
    db_session.commit()

    # 2a. PATCH /budget-reserves raising reserves to 2.9M -> estimated_min_total == 8,500,000 with strict > -> MUST reject 409!
    r_patch_strict = client.patch(
        f"/api/v1/trips/{tid}/budget-reserves",
        json={
            "budget_reserves": {"meals_vnd": 1_800_000, "local_transport_vnd": 600_000, "contingency_vnd": 500_000},
            "expected_revision": rev,
        },
        headers=headers,
    )
    assert r_patch_strict.status_code == 409, r_patch_strict.text
    assert r_patch_strict.json()["error"]["code"] == "BUDGET_EXCEEDED"
    bs_strict = r_patch_strict.json()["detail"]["budget_summary"]
    assert bs_strict["estimated_min_total"] == 8_500_000.0
    assert bs_strict["within_budget_certain"] is False
    db_session.expire_all()
    assert db_session.get(Trip, tid).budget_breakdown["_revision"] == rev

    # 2b. PUT /logistics omitting budget_reserves when updated logistics makes min == 8.5M with strict > -> MUST reject 409!
    #     Existing reserves = 2.0M, stop = >1.48M, updated logistics = 5.02M (2.32M + 2.70M) -> min == 8.5M, strict > -> 409!
    stay_2700k = [{**stay_1800k[0], "price_per_room_per_night": 675_000}]  # 2 * 2 * 675k = 2,700,000
    r_put_strict = client.put(
        f"/api/v1/trips/{tid}/logistics",
        json={"transportation": base_transport, "accommodations": stay_2700k, "expected_revision": rev},
        headers=headers,
    )
    assert r_put_strict.status_code == 409, r_put_strict.text
    assert r_put_strict.json()["error"]["code"] == "BUDGET_EXCEEDED"
    assert r_put_strict.json()["detail"]["budget_summary"]["estimated_min_total"] == 8_500_000.0
    assert r_put_strict.json()["detail"]["budget_summary"]["within_budget_certain"] is False
    db_session.expire_all()
    assert db_session.get(Trip, tid).budget_breakdown["_revision"] == rev

    # 3. Non-strict >= lower bound at equality (min == 8,500,000, operator >=) -> UNKNOWN (None), MUST NOT falsely reject!
    row_ref = db_session.query(Itinerary).filter(Itinerary.trip_id == tid).first()
    row_ref.place_id = "hf_nonstrict_lb"
    db_session.commit()

    r_patch_ge = client.patch(
        f"/api/v1/trips/{tid}/budget-reserves",
        json={
            "budget_reserves": {"meals_vnd": 1_800_000, "local_transport_vnd": 600_000, "contingency_vnd": 500_000},
            "expected_revision": rev,
        },
        headers=headers,
    )
    assert r_patch_ge.status_code == 200, r_patch_ge.text
    assert r_patch_ge.json()["budget_summary"]["estimated_min_total"] == 8_500_000.0
    assert r_patch_ge.json()["budget_summary"]["within_budget_certain"] is None
    rev = r_patch_ge.json()["revision"]

    r_put_ge = client.put(
        f"/api/v1/trips/{tid}/logistics",
        json={"transportation": base_transport, "accommodations": stay_1800k, "expected_revision": rev},
        headers=headers,
    )
    assert r_put_ge.status_code == 200, r_put_ge.text
    assert r_put_ge.json()["budget_summary"]["within_budget_certain"] is None
    rev = r_put_ge.json()["revision"]

    # 4. Truly UNKNOWN stop price -> PATCH and PUT MUST preserve UNKNOWN (within_budget_certain=None, has_unknown_costs=True).
    row_ref = db_session.query(Itinerary).filter(Itinerary.trip_id == tid).first()
    row_ref.place_id = "hf_unknown_price"
    db_session.commit()

    r_patch_unk = client.patch(
        f"/api/v1/trips/{tid}/budget-reserves",
        json={
            "budget_reserves": {"meals_vnd": 1_700_000, "local_transport_vnd": 600_000, "contingency_vnd": 500_000},
            "expected_revision": rev,
        },
        headers=headers,
    )
    assert r_patch_unk.status_code == 200, r_patch_unk.text
    assert r_patch_unk.json()["budget_summary"]["has_unknown_costs"] is True
    assert r_patch_unk.json()["budget_summary"]["within_budget_certain"] is None
    rev = r_patch_unk.json()["revision"]

    r_put_unk = client.put(
        f"/api/v1/trips/{tid}/logistics",
        json={"transportation": base_transport, "accommodations": stay_1800k, "expected_revision": rev},
        headers=headers,
    )
    assert r_put_unk.status_code == 200, r_put_unk.text
    assert r_put_unk.json()["budget_summary"]["has_unknown_costs"] is True
    assert r_put_unk.json()["budget_summary"]["within_budget_certain"] is None
