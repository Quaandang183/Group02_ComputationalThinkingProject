"""BE06.1-R Independent Review Regression Tests (R01 T01–T12, R02 B01–B15, R03, R04 D01–D10).

Exercises real POST /api/v1/trips/{trip_id}/assistant/chat against isolated SQLite
seeded offline with real dalat_places_cleaned.json and mocked server clock.
"""
from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.api import assistant_routes, trip_routes
from app.core.security import create_access_token, get_password_hash, limiter
from app.database.models import Itinerary, Place, Trip, User
from app.database.seed import map_place_record
from app.modules.planning.assistant_service import answer_trip_question
from app.modules.planning.prompts import PlanningResponse

LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
RAW_CATALOG_PATH = Path(__file__).resolve().parents[1] / "app" / "database" / "raw_data" / "dalat_places_cleaned.json"


def _create_user(db_session, email: str, full_name: str) -> tuple[User, dict[str, str]]:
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
    db_session.commit()
    return places


def _pick_sightseeing(places: dict[str, Place], count: int = 4) -> list[Place]:
    chosen: list[Place] = []
    for _, p in sorted(places.items()):
        if p.verification_status != "verified" or p.latitude is None or p.longitude is None:
            continue
        cat = (p.category or "").lower()
        if any(tok in cat for tok in ("homestay", "hotel", "khách sạn", "lưu trú", "resort", "villa", "stay")):
            continue
        if (p.opening_schedule or {}).get("status") == "open_24h":
            chosen.append(p)
        if len(chosen) >= count:
            break
    return chosen


def _mock_offline(monkeypatch, sightseeing_ids: list[str]):
    async def fake_route(origin, dest, mode="driving"):
        return {"distance_km": 2.4, "duration_mins": 10, "source": "tomtom_routes", "verified": True, "traffic_status": "NORMAL", "traffic_delay_mins": 0}

    async def fake_weather(lat, lng, start_d, end_d):
        out, cur = [], start_d
        while cur <= end_d:
            out.append({"date": cur.isoformat(), "available": True, "rain_probability_percent": 15.0, "min_temperature_c": 16.0, "max_temperature_c": 24.0, "summary": "nắng nhẹ"})
            cur += timedelta(days=1)
        return out

    async def fake_generate_plan(context, *, allowed_place_ids, expected_days, required_place_ids=None, excluded_place_ids=None):
        transport_days = set(context.get("transport_only_days") or [])
        days_out = []
        idx = 0
        for d in range(1, expected_days + 1):
            if d in transport_days:
                days_out.append({"day_number": d, "stops": []})
            elif d == 2:
                days_out.append({
                    "day_number": 2,
                    "stops": [
                        {"place_id": sightseeing_ids[0], "start_time": "08:30", "end_time": "10:00", "ai_reason": "Sáng ngày 2."},
                        {"place_id": sightseeing_ids[1], "start_time": "16:30", "end_time": "18:00", "ai_reason": "Chiều ngày 2."},
                    ],
                })
                idx += 2
            else:
                days_out.append({
                    "day_number": d,
                    "stops": [{"place_id": sightseeing_ids[idx % len(sightseeing_ids)], "start_time": "08:30", "end_time": "10:00", "ai_reason": f"Sáng ngày {d}."}],
                })
                idx += 1
        return PlanningResponse.model_validate(
            {"status": "draft", "plan": {"days": days_out}, "failure": None},
            context={"transport_only_days": transport_days},
        )

    monkeypatch.setattr(trip_routes, "get_route", fake_route)
    monkeypatch.setattr(trip_routes, "get_daily_forecast", fake_weather)
    monkeypatch.setattr(trip_routes, "generate_plan", fake_generate_plan)


def _ask(client, monkeypatch, trip_id: str, headers: dict[str, str], msg: str, now_dt: datetime | None = None) -> str:
    limiter._storage.reset()
    if now_dt is not None:
        monkeypatch.setattr(assistant_routes, "_local_now", lambda: now_dt)
    r = client.post(f"/api/v1/trips/{trip_id}/assistant/chat", json={"message": msg}, headers=headers)
    assert r.status_code == 200, f"{msg!r} -> {r.status_code}: {r.text}"
    return r.json()["answer"]


# ==============================================================================
# R01 — TIME-AWARE NEXT ACTIVITY (T01 .. T12)
# ==============================================================================

def test_r01_t01_to_t12_time_aware_next_activity_http(client, db_session, monkeypatch):
    """Covers T01..T12 via real HTTP API with mocked server clock (Asia/Ho_Chi_Minh)."""
    places = _seed_real_dalat_catalog(db_session)
    sight = _pick_sightseeing(places, 4)
    owner, owner_h = _create_user(db_session, "r01_time@example.com", "Chủ R01")
    _mock_offline(monkeypatch, [p.id for p in sight])

    res = client.post(
        "/api/v1/trips/generate",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-12",
            "budget": 6_000_000,
            "num_people": 4,
            "logistics_preferences": {"preferred_transport_mode": "BUS", "preferred_accommodation_type": "HOMESTAY"},
        },
        headers=owner_h,
    )
    assert res.status_code == 201, res.text
    tid = res.json()["trip_id"]
    day2_item0_id = res.json()["days"][1]["items"][0]["item_id"]
    day2_item0_name = res.json()["days"][1]["items"][0]["place_name"]
    day2_item1_name = res.json()["days"][1]["items"][1]["place_name"]
    day3_item0_name = res.json()["days"][2]["items"][0]["place_name"]

    # Client MUST NOT be allowed to pass current_time in request body (extra="forbid" -> 422)
    bad = client.post(
        f"/api/v1/trips/{tid}/assistant/chat",
        json={"message": "Hoạt động tiếp theo là gì?", "current_time": "2027-03-10T21:00:00+07:00"},
        headers=owner_h,
    )
    assert bad.status_code == 422

    # T12: Before trip starts (08/03/2027 10:00) -> pre-trip notice + first upcoming activity with date
    a12 = _ask(client, monkeypatch, tid, owner_h, "Hoạt động tiếp theo là gì?", datetime(2027, 3, 8, 10, 0, tzinfo=LOCAL_TZ))
    assert "chưa bắt đầu" in a12.lower() and "22:30" in a12 and "10/03/2027" in a12

    # T01: 21:00 before 22:30 meeting -> upcoming today 22:30
    a01 = _ask(client, monkeypatch, tid, owner_h, "Hoạt động tiếp theo là gì?", datetime(2027, 3, 10, 21, 0, tzinfo=LOCAL_TZ))
    assert "22:30" in a01 and "tiếp theo" in a01.lower() and "đang diễn ra" not in a01.lower()

    # T02: 22:45 during 22:30-23:00 meeting -> ongoing meeting + next is 23:00 bus
    a02 = _ask(client, monkeypatch, tid, owner_h, "Hoạt động tiếp theo là gì?", datetime(2027, 3, 10, 22, 45, tzinfo=LOCAL_TZ))
    assert "đang diễn ra" in a02.lower() and "22:30" in a02 and "23:00" in a02

    # T03: 23:15 on overnight bus -> ongoing bus (NOT 22:30 meeting!), next is Day 2 08:30
    a03 = _ask(client, monkeypatch, tid, owner_h, "Hoạt động tiếp theo là gì?", datetime(2027, 3, 10, 23, 15, tzinfo=LOCAL_TZ))
    assert "22:30" not in a03
    assert "đang diễn ra" in a03.lower() and "23:00" in a03 and day2_item0_name in a03

    # T04: 02:00 next morning still on overnight bus -> ongoing same unified bus, next is Day 2 08:30
    a04 = _ask(client, monkeypatch, tid, owner_h, "Hoạt động tiếp theo là gì?", datetime(2027, 3, 11, 2, 0, tzinfo=LOCAL_TZ))
    assert "đang diễn ra" in a04.lower() and "06:00" in a04 and day2_item0_name in a04

    # T05: 06:30 bus has arrived -> NOT ongoing bus, next is 08:30 sightseeing
    a05 = _ask(client, monkeypatch, tid, owner_h, "Hoạt động tiếp theo là gì?", datetime(2027, 3, 11, 6, 30, tzinfo=LOCAL_TZ))
    assert "đang diễn ra" not in a05.lower() and "08:30" in a05 and day2_item0_name in a05

    # T06: 16:15 on Day 2 -> MUST NOT return 00:00-06:00 bus or 08:30 morning stop! Next is 16:30 stop!
    a06 = _ask(client, monkeypatch, tid, owner_h, "Hoạt động tiếp theo là gì?", datetime(2027, 3, 11, 16, 15, tzinfo=LOCAL_TZ))
    assert "00:00" not in a06 and "08:30" not in a06 and "16:30" in a06 and day2_item1_name in a06

    # T07: 19:00 on Day 2 (Day 2 finished, Day 3 has 08:30 stop) -> points to tomorrow 12/03/2027
    a07 = _ask(client, monkeypatch, tid, owner_h, "Hoạt động tiếp theo là gì?", datetime(2027, 3, 11, 19, 0, tzinfo=LOCAL_TZ))
    assert "ngày mai" in a07.lower() and "12/03/2027" in a07 and day3_item0_name in a07

    # T09: 22:15 on Day 3 (after 21:00 return arrival) -> trip ended! MUST NOT return 08:30 morning stop!
    a09 = _ask(client, monkeypatch, tid, owner_h, "Hoạt động tiếp theo là gì?", datetime(2027, 3, 12, 22, 15, tzinfo=LOCAL_TZ))
    assert "08:30" not in a09 and "kết thúc" in a09.lower()

    # T11: Exact start/end boundary (22:30 exact start -> meeting ongoing; 23:00 exact end of meeting / start of bus -> bus ongoing, no meeting!)
    a11_start = _ask(client, monkeypatch, tid, owner_h, "Hoạt động tiếp theo là gì?", datetime(2027, 3, 10, 22, 30, tzinfo=LOCAL_TZ))
    assert "đang diễn ra" in a11_start.lower() and "22:30" in a11_start
    a11_end = _ask(client, monkeypatch, tid, owner_h, "Hoạt động tiếp theo là gì?", datetime(2027, 3, 10, 23, 0, tzinfo=LOCAL_TZ))
    assert "22:30" not in a11_end and "đang diễn ra" in a11_end.lower() and "23:00" in a11_end

    # T10: COMPLETED / SKIPPED stop is skipped even before its scheduled time!
    row0 = db_session.get(Itinerary, day2_item0_id)
    row0.status = "COMPLETED"
    db_session.commit()
    a10 = _ask(client, monkeypatch, tid, owner_h, "Hoạt động tiếp theo là gì?", datetime(2027, 3, 11, 7, 0, tzinfo=LOCAL_TZ))
    assert day2_item0_name not in a10 and "14:00" in a10  # Skips COMPLETED 08:30 stop -> next is 14:00 check-in!

    # T08: Tomorrow empty, Day+2 has event -> looks ahead past empty Day 2 to Day 3!
    trip_gap = Trip(
        owner_id=owner.id,
        title="Gap Trip",
        destination_city="Đà Lạt",
        start_date=datetime(2027, 4, 1, 0, 0),
        end_date=datetime(2027, 4, 3, 0, 0),
        total_budget=Decimal("3000000"),
        status="ACTIVE",
        budget_breakdown={"_party_size": 2, "_revision": 1},
    )
    db_session.add(trip_gap)
    db_session.flush()
    db_session.add(Itinerary(trip_id=trip_gap.id, place_id=sight[0].id, day_number=1, order_index=0, start_time="08:00", end_time="09:00", status="PENDING"))
    # Day 2 intentionally has ZERO stops; Day 3 has a stop at 09:30!
    db_session.add(Itinerary(trip_id=trip_gap.id, place_id=sight[1].id, day_number=3, order_index=0, start_time="09:30", end_time="11:00", status="PENDING"))
    db_session.commit()
    a08 = _ask(client, monkeypatch, trip_gap.id, owner_h, "Hoạt động tiếp theo là gì?", datetime(2027, 4, 1, 15, 0, tzinfo=LOCAL_TZ))
    assert "03/04/2027" in a08 and "09:30" in a08 and sight[1].name in a08


# ==============================================================================
# R02 — COST SCOPE & PER-PERSON PRICING (B01 .. B15)
# ==============================================================================

def test_r02_b01_to_b15_cost_scope_and_per_person_pricing(client, db_session, monkeypatch):
    """Covers B01..B15 across transport/accommodation x outbound/return/roundtrip x group/per-person."""
    places = _seed_real_dalat_catalog(db_session)
    sight = _pick_sightseeing(places, 4)
    _, owner_h = _create_user(db_session, "r02_cost@example.com", "Chủ R02")
    _mock_offline(monkeypatch, [p.id for p in sight])

    # Fixture: 4 guests, outbound & return 290k-350k/person, Củi Homestay 600k-1.3M group
    res = client.post(
        "/api/v1/trips/generate",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-12",
            "budget": 6_000_000,
            "num_people": 4,
            "logistics_preferences": {"preferred_transport_mode": "BUS", "preferred_accommodation_type": "HOMESTAY"},
        },
        headers=owner_h,
    )
    assert res.status_code == 201, res.text
    tid = res.json()["trip_id"]
    now_t = datetime(2027, 3, 10, 18, 0, tzinfo=LOCAL_TZ)

    # B01: Group roundtrip transport: 2,320,000 - 2,800,000
    assert "2.320.000 ₫–2.800.000 ₫" in _ask(client, monkeypatch, tid, owner_h, "Tiền xe cả nhóm hai chiều bao nhiêu?", now_t)
    # B02: Group outbound transport: 1,160,000 - 1,400,000
    assert "1.160.000 ₫–1.400.000 ₫" in _ask(client, monkeypatch, tid, owner_h, "Tiền xe chiều đi bao nhiêu?", now_t)
    # B03: Group return transport: 1,160,000 - 1,400,000
    assert "1.160.000 ₫–1.400.000 ₫" in _ask(client, monkeypatch, tid, owner_h, "Tiền xe chiều về bao nhiêu?", now_t)
    # B04: Per-person roundtrip transport: 580,000 - 700,000
    assert "580.000 ₫–700.000 ₫" in _ask(client, monkeypatch, tid, owner_h, "Tiền xe mỗi người khứ hồi bao nhiêu?", now_t)
    # B05: Per-person outbound transport: 290,000 - 350,000
    assert "290.000 ₫–350.000 ₫" in _ask(client, monkeypatch, tid, owner_h, "Giá vé xe chiều đi mỗi người bao nhiêu?", now_t)
    # B06: Per-person return transport: 290,000 - 350,000
    assert "290.000 ₫–350.000 ₫" in _ask(client, monkeypatch, tid, owner_h, "Mỗi người cần trả bao nhiêu tiền xe chiều về?", now_t)
    # B07: Group accommodation: 600,000 - 1,300,000
    assert "600.000 ₫–1.300.000 ₫" in _ask(client, monkeypatch, tid, owner_h, "Tiền phòng cả nhóm bao nhiêu?", now_t)
    # B08: Per-person accommodation average: 150,000 - 325,000 (notes estimate, not actual debt)
    a_b08 = _ask(client, monkeypatch, tid, owner_h, "Tiền phòng bình quân mỗi người bao nhiêu?", now_t)
    assert "150.000 ₫–325.000 ₫" in a_b08 and "công nợ thực tế" in a_b08.lower()

    # B09, B12, B13: Different outbound/return prices, confirmed manual price, and cancelled leg
    t_mixed = client.post(
        "/api/v1/trips",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-12",
            "budget": 8_000_000,
            "num_people": 4,
            "transportation": [
                {"transport_id": "out1", "direction": "OUTBOUND", "transport_mode": "BUS", "passenger_count": 4, "price_min_per_person": 290000, "price_max_per_person": 350000},
                {"transport_id": "ret1", "direction": "RETURN", "transport_mode": "BUS", "passenger_count": 4, "total_cost": 1_600_000, "booking_status": "CONFIRMED"},
                {"transport_id": "ret_canc", "direction": "RETURN", "transport_mode": "BUS", "passenger_count": 4, "total_cost": 2_000_000, "booking_status": "CANCELLED"},
            ],
        },
        headers=owner_h,
    )
    assert t_mixed.status_code == 201, t_mixed.text
    mtid = t_mixed.json()["trip_id"]
    # B09: per-person roundtrip = (290k..350k) + (1.6M/4 = 400k) = 690,000 - 750,000; cancelled leg excluded (B13)!
    assert "690.000 ₫–750.000 ₫" in _ask(client, monkeypatch, mtid, owner_h, "Tiền xe mỗi người khứ hồi bao nhiêu?", now_t)
    # B12: confirmed manual return total = 1,600,000 exact!
    assert "1.600.000 ₫" in _ask(client, monkeypatch, mtid, owner_h, "Tiền xe chiều về bao nhiêu?", now_t)
    assert "400.000 ₫" in _ask(client, monkeypatch, mtid, owner_h, "Tiền xe chiều về mỗi người bao nhiêu?", now_t)

    # B10 & B11: Only 1 direction stored + 6-person group with only 4 tickets (uses leg passenger_count=4, NOT party_size=6!)
    t_one = client.post(
        "/api/v1/trips",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-12",
            "budget": 6_000_000,
            "num_people": 6,
            "transportation": [
                {"transport_id": "only-out", "direction": "OUTBOUND", "transport_mode": "BUS", "passenger_count": 4, "total_cost": 1_200_000, "booking_status": "CONFIRMED"},
            ],
        },
        headers=owner_h,
    )
    assert t_one.status_code == 201
    otid = t_one.json()["trip_id"]
    a_b11 = _ask(client, monkeypatch, otid, owner_h, "Tiền xe mỗi người bao nhiêu?", now_t)
    assert "300.000 ₫" in a_b11  # 1,200,000 / 4 tickets = 300,000 (NOT 1,200,000 / 6 = 200,000!)
    assert "4 vé" in a_b11 and "6 người" in a_b11
    assert "chưa có dữ liệu chiều về" in a_b11.lower()

    # B14 (lower bound without max) & B15 (unknown guest count -> never divides by 0!)
    async def _load_lb(tid_arg, uid_arg):
        return {
            "trip_id": "lb-trip",
            "transportation": [
                {"direction": "OUTBOUND", "transport_mode": "BUS", "total_cost_min": 1_000_000, "total_cost_max": None, "cost_status": "LOWER_BOUND", "passenger_count": None, "booking_status": "NOT_BOOKED"},
            ],
            "accommodations": [
                {"name": "Villa LB", "total_cost_min": 900_000, "total_cost_max": None, "cost_status": "LOWER_BOUND", "booking_status": "NOT_BOOKED"},
            ],
            "budget_summary": {"total_budget": 5_000_000, "estimated_min_total": 1_900_000, "estimated_max_total": None, "has_lower_bound_costs": True},
        }

    r_b14 = asyncio.run(answer_trip_question("lb-trip", "u1", "Tiền phòng cả nhóm bao nhiêu?", _load_lb))
    assert "từ 900.000 ₫ trở lên" in r_b14.answer
    r_b15_stay = asyncio.run(answer_trip_question("lb-trip", "u1", "Tiền phòng mỗi người bao nhiêu?", _load_lb))
    assert "chưa xác định được số lượng khách" in r_b15_stay.answer.lower()
    r_b15_trans = asyncio.run(answer_trip_question("lb-trip", "u1", "Giá vé xe chiều đi mỗi người bao nhiêu?", _load_lb))
    assert "chưa đủ dữ liệu" in r_b15_trans.answer.lower()


# ==============================================================================
# R03 — NATURAL VIETNAMESE INTENTS & ABBREVIATIONS
# ==============================================================================

def test_r03_natural_vietnamese_intents_and_abbreviations_http(client, db_session, monkeypatch):
    """Verify all 16 natural Vietnamese phrasings + diacritic/no-diacritic + 'vé' vs 'về'."""
    places = _seed_real_dalat_catalog(db_session)
    sight = _pick_sightseeing(places, 4)
    _, owner_h = _create_user(db_session, "r03_vn@example.com", "Chủ R03")
    _mock_offline(monkeypatch, [p.id for p in sight])

    res = client.post(
        "/api/v1/trips/generate",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-12",
            "budget": 6_000_000,
            "num_people": 4,
            "logistics_preferences": {"preferred_transport_mode": "BUS", "preferred_accommodation_type": "HOMESTAY"},
        },
        headers=owner_h,
    )
    assert res.status_code == 201
    tid = res.json()["trip_id"]
    day2_name = res.json()["days"][1]["items"][0]["place_name"]
    now_t = datetime(2027, 3, 10, 18, 0, tzinfo=LOCAL_TZ)

    # Reviewer's 5 concrete failing examples + all 16 natural variants:
    for q_tmr in ("Mai đi đâu?", "Mai mình đi đâu?", "Mai có lịch gì?"):
        ans = _ask(client, monkeypatch, tid, owner_h, q_tmr, now_t)
        assert "11/03/2027" in ans and day2_name in ans, f"{q_tmr} -> {ans}"

    ans_hnay = _ask(client, monkeypatch, tid, owner_h, "Hnay đi đâu?", now_t)
    assert "22:30" in ans_hnay and "23:00" in ans_hnay

    ans_dep = _ask(client, monkeypatch, tid, owner_h, "Mấy h đi?", now_t)
    assert "23:00 ngày 10/03/2027" in ans_dep

    for q_arr in ("Mấy h tới nơi?", "Cho mình hỏi mấy h tới Đà Lạt vậy?"):
        ans = _ask(client, monkeypatch, tid, owner_h, q_arr, now_t)
        assert "06:00 ngày 11/03/2027" in ans, f"{q_arr} -> {ans}"

    for q_meet in ("Mấy giờ xe đón?", "Tập trung chỗ nào?"):
        ans = _ask(client, monkeypatch, tid, owner_h, q_meet, now_t)
        assert "22:30" in ans and "Bến xe Miền Đông Mới" in ans, f"{q_meet} -> {ans}"

    for q_ret in ("Xe về mấy giờ?", "Về lúc mấy giờ?"):
        ans = _ask(client, monkeypatch, tid, owner_h, q_ret, now_t)
        assert "14:00 ngày 12/03/2027" in ans and "Chiều về" in ans, f"{q_ret} -> {ans}"

    ans_stay = _ask(client, monkeypatch, tid, owner_h, "Ở đâu tối nay?", now_t)
    assert "Củi Homestay" in ans_stay

    for q_rem in ("Tụi mình còn dư bao nhiêu?", "Còn dư bao nhiêu?", "Tụi mình còn bao nhiêu tiền?"):
        ans = _ask(client, monkeypatch, tid, owner_h, q_rem, now_t)
        assert "Còn lại theo dự toán:" in ans and "6.000.000 ₫" in ans, f"{q_rem} -> {ans}"

    ans_pp = _ask(client, monkeypatch, tid, owner_h, "Mỗi đứa bao nhiêu?", now_t)
    assert "4 người" in ans_pp and "₫" in ans_pp

    for q_bk in ("Đã đặt hết vé chưa?", "Đặt hết vé chưa?"):
        ans = _ask(client, monkeypatch, tid, owner_h, q_bk, now_t)
        assert "Bạn muốn xem" not in ans and "chưa đặt" in ans.lower(), f"{q_bk} -> {ans}"

    ans_out_price = _ask(client, monkeypatch, tid, owner_h, "Giá vé xe chiều đi bao nhiêu?", now_t)
    assert "290.000 ₫–350.000 ₫" in ans_out_price and "1.160.000 ₫–1.400.000 ₫" in ans_out_price
    assert "Ngân sách ban đầu" not in ans_out_price

    ans_chk = _ask(client, monkeypatch, tid, owner_h, "Còn thiếu gì chưa chuẩn bị?", now_t)
    assert "việc chưa xong" in ans_chk.lower()


# ==============================================================================
# R04 — MISSING COST DATA IS NOT FREE (D01 .. D10)
# ==============================================================================

def test_r04_d01_to_d10_missing_cost_data_is_not_free_http(client, db_session, monkeypatch):
    """Covers D01..D10 via HTTP API + SQLite: never reports 0 VND when cost data is missing."""
    owner, owner_h = _create_user(db_session, "r04_empty@example.com", "Chủ R04")
    now_t = datetime(2027, 5, 1, 10, 0, tzinfo=LOCAL_TZ)

    # D01, D02, D03, D10: Legacy completely empty trip with budget=2,000,000
    legacy = Trip(
        owner_id=owner.id,
        title="Legacy Empty Trip",
        destination_city="Đà Lạt",
        start_date=datetime(2027, 5, 1, 0, 0),
        end_date=datetime(2027, 5, 2, 0, 0),
        total_budget=Decimal("2000000"),
        status="DRAFT",
        budget_breakdown={"_party_size": 2, "_revision": 1},
    )
    db_session.add(legacy)
    db_session.commit()

    # D03: No accommodation -> MUST NOT say "0 ₫"!
    a_d03 = _ask(client, monkeypatch, legacy.id, owner_h, "Tiền phòng bao nhiêu?", now_t)
    assert "chưa có thông tin lưu trú" in a_d03.lower() and "0 ₫" not in a_d03

    # D02: No transport -> MUST NOT say "0 ₫"!
    a_d02 = _ask(client, monkeypatch, legacy.id, owner_h, "Chi phí di chuyển bao nhiêu?", now_t)
    assert "chưa có thông tin phương tiện" in a_d02.lower() and "0 ₫" not in a_d02

    # D01 & D10: Overall budget on empty trip -> reports initial 2M & actual 0, NEVER "Chi phí dự kiến: 0 ₫" or "Còn lại theo dự toán: 2.000.000 ₫"!
    a_d01 = _ask(client, monkeypatch, legacy.id, owner_h, "Ngân sách còn bao nhiêu?", now_t)
    assert "2.000.000 ₫" in a_d01
    assert "Chi phí dự kiến: 0 ₫" not in a_d01
    assert "Còn lại theo dự toán: 2.000.000 ₫" not in a_d01
    assert "chưa thể khẳng định" in a_d01.lower()

    # D04: accommodation_required=False -> explicitly says accommodation not required!
    t_no_stay = client.post(
        "/api/v1/trips",
        json={
            "destination": "Đà Lạt",
            "start_date": "2027-05-01",
            "end_date": "2027-05-01",
            "budget": 1_000_000,
            "num_people": 2,
            "accommodation_required": False,
        },
        headers=owner_h,
    )
    assert t_no_stay.status_code == 201
    a_d04 = _ask(client, monkeypatch, t_no_stay.json()["trip_id"], owner_h, "Tiền homestay bao nhiêu?", now_t)
    assert "không cần lưu trú" in a_d04.lower()

    # D05 & D09: Genuinely free place (ticket_price=0) -> valid 0 VND IS preserved!
    free_place = Place(
        id="p_free_r04",
        name="Hồ Xuân Hương",
        city="Đà Lạt",
        category="Thiên nhiên",
        latitude=11.94,
        longitude=108.44,
        ticket_price=0.0,
        price_metadata={"price_min": 0, "price_max": 0, "unit": "free", "price_type": "free", "operator": "="},
        verification_status="verified",
    )
    unk_place = Place(
        id="p_unk_r04",
        name="Điểm Chưa Rõ Giá",
        city="Đà Lạt",
        category="Tham quan",
        latitude=11.95,
        longitude=108.45,
        ticket_price=None,
        price_metadata=None,
        verification_status="verified",
    )
    db_session.add_all([free_place, unk_place])
    db_session.commit()

    t_free = client.post(
        "/api/v1/trips",
        json={"destination": "Đà Lạt", "start_date": "2027-05-01", "end_date": "2027-05-01", "budget": 1_000_000, "num_people": 2},
        headers=owner_h,
    )
    tid_free = t_free.json()["trip_id"]
    db_session.add(Itinerary(trip_id=tid_free, place_id="p_free_r04", day_number=1, order_index=0, start_time="08:00", end_time="09:30", estimated_cost=0.0, status="PENDING"))
    db_session.commit()
    a_d05 = _ask(client, monkeypatch, tid_free, owner_h, "Tổng chi phí chuyến đi bao nhiêu?", now_t)
    assert "Chi phí dự kiến: 0 ₫" in a_d05 and "Còn lại theo dự toán: 1.000.000 ₫" in a_d05

    # D06 & D07: Service exists with unknown price (or partial data) -> NEVER reports 0 VND or guaranteed fit!
    t_unk = client.post(
        "/api/v1/trips",
        json={
            "destination": "Đà Lạt",
            "start_date": "2027-05-01",
            "end_date": "2027-05-02",
            "budget": 3_000_000,
            "num_people": 2,
            "transportation": [{"transport_id": "t-noprice", "direction": "OUTBOUND", "transport_mode": "BUS", "passenger_count": 2}],
            "accommodations": [{"accommodation_id": "s-noprice", "name": "Homestay Chưa Có Giá", "guest_count": 2}],
        },
        headers=owner_h,
    )
    tid_unk = t_unk.json()["trip_id"]
    db_session.add(Itinerary(trip_id=tid_unk, place_id="p_unk_r04", day_number=1, order_index=0, start_time="09:00", end_time="10:30", estimated_cost=None, status="PENDING"))
    db_session.commit()
    a_d06_t = _ask(client, monkeypatch, tid_unk, owner_h, "Tiền xe bao nhiêu?", now_t)
    assert "chưa có dữ liệu giá vé" in a_d06_t.lower() and "0 ₫" not in a_d06_t
    a_d06_s = _ask(client, monkeypatch, tid_unk, owner_h, "Tiền phòng bao nhiêu?", now_t)
    assert "chưa đủ dữ liệu giá" in a_d06_s.lower() and "0 ₫" not in a_d06_s
    a_d07 = _ask(client, monkeypatch, tid_unk, owner_h, "Ngân sách còn bao nhiêu?", now_t)
    assert "chưa xác định" in a_d07.lower()

    # D08: All bookings CANCELLED -> reports cancelled, NEVER 0 VND!
    t_canc = client.post(
        "/api/v1/trips",
        json={
            "destination": "Đà Lạt",
            "start_date": "2027-05-01",
            "end_date": "2027-05-02",
            "budget": 3_000_000,
            "num_people": 2,
            "transportation": [{"transport_id": "tc1", "direction": "OUTBOUND", "transport_mode": "BUS", "total_cost": 500000, "booking_status": "CANCELLED"}],
            "accommodations": [{"accommodation_id": "sc1", "name": "Homestay Hủy", "total_cost": 800000, "booking_status": "CANCELLED"}],
        },
        headers=owner_h,
    )
    tid_canc = t_canc.json()["trip_id"]
    a_d08_t = _ask(client, monkeypatch, tid_canc, owner_h, "Tiền xe bao nhiêu?", now_t)
    assert "đã bị hủy" in a_d08_t.lower() and "0 ₫" not in a_d08_t
    a_d08_s = _ask(client, monkeypatch, tid_canc, owner_h, "Tiền phòng bao nhiêu?", now_t)
    assert "đã hủy" in a_d08_s.lower() and "0 ₫" not in a_d08_s


# ==============================================================================
# R05 — CORRECT ONE-WAY TRANSPORT COST LABEL (R05-01 .. R05-06)
# ==============================================================================

def test_r05_01_to_06_one_way_transport_cost_label_http(client, db_session, monkeypatch):
    """Covers R05-01..R05-06 via HTTP API for both per-person and group transport cost queries."""
    _, owner_h = _create_user(db_session, "r05_label@example.com", "Chủ R05")
    now_t = datetime(2027, 3, 10, 18, 0, tzinfo=LOCAL_TZ)

    # R05-01 & R05-06: Only OUTBOUND (1,200,000 for 4 tickets, 6 guests) -> "chiều đi", NEVER "hai chiều", warns missing 2 tickets!
    t_out_only = client.post(
        "/api/v1/trips",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-12",
            "budget": 6_000_000,
            "num_people": 6,
            "transportation": [
                {"transport_id": "o1", "direction": "OUTBOUND", "transport_mode": "BUS", "passenger_count": 4, "total_cost": 1_200_000, "booking_status": "CONFIRMED"},
            ],
        },
        headers=owner_h,
    ).json()["trip_id"]
    a_pp = _ask(client, monkeypatch, t_out_only, owner_h, "Tiền xe mỗi người bao nhiêu?", now_t)
    assert "chiều đi" in a_pp and "hai chiều" not in a_pp and "300.000 ₫" in a_pp and "thiếu 2 vé" in a_pp
    a_grp = _ask(client, monkeypatch, t_out_only, owner_h, "Tiền xe bao nhiêu?", now_t)
    assert "chiều đi" in a_grp and "hai chiều" not in a_grp and "1.200.000 ₫" in a_grp and "thiếu 2 vé" in a_grp

    # R05-02 & R05-06: Only RETURN -> "chiều về", NEVER "hai chiều"
    t_ret_only = client.post(
        "/api/v1/trips",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-12",
            "budget": 6_000_000,
            "num_people": 4,
            "transportation": [
                {"transport_id": "r1", "direction": "RETURN", "transport_mode": "BUS", "passenger_count": 4, "total_cost": 1_400_000, "booking_status": "CONFIRMED"},
            ],
        },
        headers=owner_h,
    ).json()["trip_id"]
    a_r_pp = _ask(client, monkeypatch, t_ret_only, owner_h, "Tiền xe mỗi người bao nhiêu?", now_t)
    assert "chiều về" in a_r_pp and "hai chiều" not in a_r_pp and "350.000 ₫" in a_r_pp
    a_r_grp = _ask(client, monkeypatch, t_ret_only, owner_h, "Tiền xe bao nhiêu?", now_t)
    assert "chiều về" in a_r_grp and "hai chiều" not in a_r_grp and "1.400.000 ₫" in a_r_grp

    # R05-03: OUTBOUND active (1.2M), RETURN cancelled (1.5M) -> excludes cancelled, labels "chiều đi", mentions cancelled return!
    t_out_ret_canc = client.post(
        "/api/v1/trips",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-12",
            "budget": 6_000_000,
            "num_people": 4,
            "transportation": [
                {"transport_id": "oc1", "direction": "OUTBOUND", "transport_mode": "BUS", "passenger_count": 4, "total_cost": 1_200_000, "booking_status": "CONFIRMED"},
                {"transport_id": "rc1", "direction": "RETURN", "transport_mode": "BUS", "passenger_count": 4, "total_cost": 1_500_000, "booking_status": "CANCELLED"},
            ],
        },
        headers=owner_h,
    ).json()["trip_id"]
    a_orc_pp = _ask(client, monkeypatch, t_out_ret_canc, owner_h, "Tiền xe mỗi người bao nhiêu?", now_t)
    assert "chiều đi" in a_orc_pp and "hai chiều" not in a_orc_pp and "300.000 ₫" in a_orc_pp and "chiều về đã bị hủy" in a_orc_pp.lower()
    a_orc_grp = _ask(client, monkeypatch, t_out_ret_canc, owner_h, "Tiền xe bao nhiêu?", now_t)
    assert "chiều đi" in a_orc_grp and "hai chiều" not in a_orc_grp and "1.200.000 ₫" in a_orc_grp and "2.700.000" not in a_orc_grp

    # R05-04: RETURN active (1.4M), OUTBOUND cancelled (1.2M) -> excludes cancelled, labels "chiều về", mentions cancelled outbound!
    t_ret_out_canc = client.post(
        "/api/v1/trips",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-12",
            "budget": 6_000_000,
            "num_people": 4,
            "transportation": [
                {"transport_id": "oc2", "direction": "OUTBOUND", "transport_mode": "BUS", "passenger_count": 4, "total_cost": 1_200_000, "booking_status": "CANCELLED"},
                {"transport_id": "rc2", "direction": "RETURN", "transport_mode": "BUS", "passenger_count": 4, "total_cost": 1_400_000, "booking_status": "CONFIRMED"},
            ],
        },
        headers=owner_h,
    ).json()["trip_id"]
    a_roc_pp = _ask(client, monkeypatch, t_ret_out_canc, owner_h, "Tiền xe mỗi người bao nhiêu?", now_t)
    assert "chiều về" in a_roc_pp and "hai chiều" not in a_roc_pp and "350.000 ₫" in a_roc_pp and "chiều đi đã bị hủy" in a_roc_pp.lower()
    a_roc_grp = _ask(client, monkeypatch, t_ret_out_canc, owner_h, "Tiền xe bao nhiêu?", now_t)
    assert "chiều về" in a_roc_grp and "hai chiều" not in a_roc_grp and "1.400.000 ₫" in a_roc_grp and "2.600.000" not in a_roc_grp

    # R05-05: Both OUTBOUND & RETURN active -> labels "hai chiều" and sums accurately!
    t_both = client.post(
        "/api/v1/trips",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-12",
            "budget": 6_000_000,
            "num_people": 4,
            "transportation": [
                {"transport_id": "ob", "direction": "OUTBOUND", "transport_mode": "BUS", "passenger_count": 4, "price_min_per_person": 290000, "price_max_per_person": 350000},
                {"transport_id": "rb", "direction": "RETURN", "transport_mode": "BUS", "passenger_count": 4, "price_min_per_person": 290000, "price_max_per_person": 350000},
            ],
        },
        headers=owner_h,
    ).json()["trip_id"]
    a_b_pp = _ask(client, monkeypatch, t_both, owner_h, "Tiền xe mỗi người bao nhiêu?", now_t)
    assert "hai chiều" in a_b_pp and "580.000 ₫–700.000 ₫" in a_b_pp
    a_b_grp = _ask(client, monkeypatch, t_both, owner_h, "Tiền xe bao nhiêu?", now_t)
    assert "hai chiều" in a_b_grp and "2.320.000 ₫–2.800.000 ₫" in a_b_grp
