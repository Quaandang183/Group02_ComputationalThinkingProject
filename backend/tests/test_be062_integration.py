"""BE06.2 End-to-End HTTP Integration Tests on SQLite (T01–T10, T14–T15, T17–T20)."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from app.api import trip_routes
from app.core.security import create_access_token, get_password_hash
from app.database.models import Place, RouteCluster, Trip, User
from app.database.seed import map_place_record
from app.modules.planning import planning_service
from app.modules.planning.feasibility_checker import opening_hours_fit
from app.modules.planning.place_cost_service import estimate_place_cost

RAW_DATA_DIR = Path(__file__).resolve().parents[1] / "app" / "database" / "raw_data"
RAW_CATALOG_PATH = RAW_DATA_DIR / "dalat_places_cleaned.json"
RAW_CLUSTERS_PATH = RAW_DATA_DIR / "dalat_route_clusters.json"
_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _create_user(db_session, email: str, full_name: str) -> tuple[User, dict[str, str]]:
    user = User(email=email, full_name=full_name, hashed_password=get_password_hash("Pass12345!"))
    db_session.add(user)
    db_session.commit()
    return user, {"Authorization": f"Bearer {create_access_token({'sub': user.id})}"}


def _seed_real_dalat_catalog_and_clusters(db_session) -> dict[str, Place]:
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


def _pick_free_24h_sightseeing(db_session, places: dict[str, Place], count: int = 2) -> list[str]:
    picked = []
    for p in places.values():
        cost_est = estimate_place_cost(p, party_size=1)
        is_free = cost_est.is_free or p.ticket_price == 0.0
        fits_days = (
            opening_hours_fit(p, 9 * 60, 10 * 60, visit_date=date(2027, 3, 10)) is True
            and opening_hours_fit(p, 9 * 60, 10 * 60, visit_date=date(2027, 3, 11)) is True
            and opening_hours_fit(p, 9 * 60, 10 * 60, visit_date=date(2027, 3, 12)) is True
        )
        if (
            p.verification_status == "verified"
            and p.latitude is not None
            and p.longitude is not None
            and is_free
            and fits_days
            and not any(tok in (p.category or "").lower() for tok in ("homestay", "hotel", "lưu trú", "stay", "villa", "resort"))
        ):
            picked.append(p.id)
            if len(picked) >= count:
                break
    # Supplement with a verified free park fixture if the real catalog only has 1 GPS-verified 0-VND spot
    idx = 1
    while len(picked) < count:
        fid = f"dl_free_park_{idx}"
        if fid not in places:
            row = Place(
                id=fid,
                name=f"Công viên Công cộng Đà Lạt {idx}",
                city="Đà Lạt",
                category="Thiên nhiên",
                latitude=11.940 + idx * 0.005,
                longitude=108.440 + idx * 0.005,
                open_time="06:00",
                close_time="22:00",
                avg_duration_mins=60,
                ticket_price=0.0,
                is_indoor=False,
                rating_score=4.5,
                verification_status="verified",
            )
            db_session.add(row)
            db_session.commit()
            places[fid] = row
        picked.append(fid)
        idx += 1
    return picked


def _mock_providers(
    monkeypatch,
    *,
    gemini_handler,
    route_duration_mins: int = 12,
    route_verified: bool = True,
    rain_pct: float = 15.0,
):
    monkeypatch.setattr(planning_service.settings, "GEMINI_API_KEY", "mock-be062-key")
    monkeypatch.setattr(
        planning_service.httpx,
        "AsyncClient",
        lambda **kwargs: _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(gemini_handler), **kwargs),
    )

    async def fake_route(origin, dest, mode="driving"):
        return {
            "distance_km": 3.0,
            "duration_mins": route_duration_mins,
            "source": "tomtom_routes" if route_verified else "estimate",
            "verified": route_verified,
            "traffic_status": "NORMAL" if route_verified else None,
            "traffic_delay_mins": 0,
        }

    async def fake_weather(lat, lng, start_d, end_d):
        out = []
        cur = start_d
        while cur <= end_d:
            out.append(
                {
                    "date": cur.isoformat(),
                    "available": True,
                    "rain_probability_percent": rain_pct,
                    "min_temperature_c": 16.0,
                    "max_temperature_c": 24.0,
                    "summary": "Ít mây",
                }
            )
            cur += timedelta(days=1)
        return out

    monkeypatch.setattr(trip_routes, "get_route", fake_route)
    monkeypatch.setattr(trip_routes, "get_daily_forecast", fake_weather)


def _gemini_json_response(payload: dict | str) -> httpx.Response:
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


def _window_plan_from_request(request: httpx.Request, captured_out: list[dict]) -> httpx.Response:
    body = json.loads(request.content)
    user_payload = json.loads(body["contents"][0]["parts"][0]["text"])
    captured_out.append(user_payload)

    days_count = user_payload["number_of_days"]
    transport_only = set(user_payload.get("transport_only_days") or ())
    windows_by_day: dict[int, list[dict]] = {}
    for w in user_payload.get("activity_windows") or ():
        windows_by_day.setdefault(w["day_number"], []).append(w)

    # Pick distinct free/affordable candidates available for each active day
    used: set[str] = set()
    days_payload = []
    for d in range(1, days_count + 1):
        if d in transport_only:
            days_payload.append({"day_number": d, "stops": []})
            continue
        chosen_place = None
        for p in user_payload["places"]:
            if p["id"] in used:
                continue
            avail = p.get("available_days")
            if avail is not None and d not in avail:
                continue
            if p.get("estimated_group_cost_min_vnd") in (None, 0.0) or p.get("ticket_price") in (None, 0.0):
                chosen_place = p
                break
        if chosen_place is None:
            for p in user_payload["places"]:
                if p["id"] not in used and (p.get("available_days") is None or d in p["available_days"]):
                    chosen_place = p
                    break
        chosen_pid = chosen_place["id"]
        used.add(chosen_pid)
        w = (windows_by_day.get(d) or [{"start_time": "08:30", "end_time": "11:00"}])[0]
        sh, sm = map(int, w["start_time"].split(":"))
        eh, em = map(int, w["end_time"].split(":"))
        win_start, win_end = sh * 60 + sm, eh * 60 + em
        open_m, close_m = win_start, win_end
        if chosen_place.get("open_time") and chosen_place.get("close_time"):
            oh, om = map(int, chosen_place["open_time"].split(":"))
            ch, cm = map(int, chosen_place["close_time"].split(":"))
            if oh * 60 + om < ch * 60 + cm:
                open_m = max(win_start, oh * 60 + om)
                close_m = min(win_end, ch * 60 + cm)
        start_m = max(open_m, min(9 * 60, close_m - 60)) if close_m - open_m >= 60 else open_m
        end_m = min(close_m, start_m + 60)
        days_payload.append(
            {
                "day_number": d,
                "stops": [
                    {
                        "place_id": chosen_pid,
                        "start_time": f"{start_m // 60:02d}:{start_m % 60:02d}",
                        "end_time": f"{end_m // 60:02d}:{end_m % 60:02d}",
                        "ai_reason": "Điểm tham quan phù hợp khung giờ và ngân sách.",
                    }
                ],
            }
        )
    return _gemini_json_response({"status": "draft", "failure": None, "plan": {"days": days_payload}})


def test_t01_t02_t05_t07_t08_t18_t19_t20_full_journey_serialized_gemini_regenerate_and_assistant(
    client, db_session, monkeypatch
):
    """T01, T02, T05, T07, T08, T18, T19, T20 end-to-end on real Dalat catalog + real planning_service."""
    _seed_real_dalat_catalog_and_clusters(db_session)
    _, owner_h = _create_user(db_session, "t01_owner@example.com", "Chủ T01")
    _, member_h = _create_user(db_session, "t01_member@example.com", "Thành Viên T01")

    captured: list[dict] = []
    _mock_providers(
        monkeypatch,
        gemini_handler=lambda req: _window_plan_from_request(req, captured),
    )

    # T01 + T02 + T05 + T18: 4 guests, TP.HCM -> Đà Lạt overnight bus, 6M budget, RANGE transport (2.32M-2.80M) + stay (600k-1.30M)
    gen_res = client.post(
        "/api/v1/trips/generate",
        json={
            "title": "Đà Lạt 3N2Đ BE06.2",
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-12",
            "budget": 6_000_000,
            "num_people": 4,
            "travel_style": ["Chill", "Thiên nhiên"],
            "preferences": ["Cà phê", "Ẩm thực"],
            "notes": "Đi tối thứ 4, về chiều thứ 6",
            "logistics_preferences": {
                "preferred_transport_mode": "BUS",
                "preferred_accommodation_type": "HOMESTAY",
            },
        },
        headers=owner_h,
    )
    assert gen_res.status_code == 201, gen_res.text
    created = gen_res.json()
    tid = created["trip_id"]

    # T01 & T05: Day 1 transport-only with stops=[], Day 2 & Day 3 sightseeing inside windows
    assert created["transport_only_days"] == [1]
    assert created["days"][0]["day_type"] == "TRANSPORT_ONLY"
    assert created["days"][0]["items"] == []
    assert len(created["days"][1]["items"]) >= 1
    assert len(created["days"][2]["items"]) >= 1

    # T02 & T18: Inspect the ACTUAL serialized HTTP request sent to mock Gemini!
    assert len(captured) == 1
    sent = captured[0]
    assert sent["total_budget_vnd"] == 6_000_000.0
    ab = sent["activity_budget_vnd"]
    assert ab["logistics_cost_status"] == "RANGE"
    assert ab["transport_min_vnd"] == 2_320_000.0
    assert ab["transport_max_vnd"] == 2_800_000.0
    assert ab["accommodation_min_vnd"] == 600_000.0
    assert ab["accommodation_max_vnd"] == 1_300_000.0
    assert ab["remaining_min_vnd"] == 1_900_000.0
    assert ab["remaining_max_vnd"] == 3_080_000.0
    assert sent["remaining_budget_for_activities_vnd"] == 3_080_000.0
    assert "logistics_summary" in sent
    assert len(sent["logistics_summary"]["transportation"]) == 2
    assert len(sent["logistics_summary"]["accommodations"]) == 1
    assert sent["logistics_summary"]["transportation"][0]["meeting_at"] is not None
    assert sent["logistics_summary"]["accommodations"][0]["checkin_at"] is not None
    assert sent["transport_only_days"] == [1]

    # T20 (after generate): Assistant BE06.1 accurately answers budget & transport questions!
    chat_budget = client.post(
        f"/api/v1/trips/{tid}/assistant/chat",
        json={"message": "Ngân sách chuyến đi là bao nhiêu?"},
        headers=owner_h,
    )
    assert chat_budget.status_code == 200, chat_budget.text
    assert "6.000.000" in chat_budget.json()["answer"]

    # T08 + T19 setup: Invite member, confirm outbound transport booking, add custom checklist & expense/settlement
    inv = client.post(f"/api/v1/trips/{tid}/invite", json={}, headers=owner_h).json()["invite_code"]
    assert client.post(f"/api/v1/trips/join/{inv}", json={}, headers=member_h).status_code == 200

    out_id = created["logistics"]["transportation"][0]["transport_id"]
    p_conf = client.patch(
        f"/api/v1/trips/{tid}/bookings/{out_id}",
        json={"booking_status": "CONFIRMED", "expected_revision": created["revision"]},
        headers=owner_h,
    )
    assert p_conf.status_code == 200
    cl_patch = client.patch(
        f"/api/v1/trips/{tid}/checklist",
        json={
            "expected_revision": p_conf.json()["revision"],
            "checklist": [
                *p_conf.json()["checklist"],
                {"checklist_id": "chk_be062_keep", "label": "Mang pin dự phòng", "category": "Tự thêm", "checked": True, "is_custom": True},
            ],
        },
        headers=owner_h,
    )
    assert cl_patch.status_code == 200
    assert client.post(
        f"/api/v1/trips/{tid}/expenses",
        json={"title": "Cọc vé chiều đi", "amount": 1_200_000, "category": "transport", "split_type": "EQUAL"},
        headers=owner_h,
    ).status_code == 201
    ledger_before = client.get(f"/api/v1/trips/{tid}/expenses", headers=owner_h).json()

    # T07 + T08 + T19: Increase group from 4 -> 6 and regenerate!
    regen = client.post(
        f"/api/v1/trips/{tid}/generate",
        json={"party_size": 6, "notes": "Tăng lên 6 người", "expected_revision": cl_patch.json()["revision"]},
        headers=owner_h,
    )
    assert regen.status_code == 200, regen.text
    d6 = regen.json()
    assert d6["num_people"] == 6
    # Confirmed outbound stays at 4 passengers (T08); unbooked return & stay recalculated for 6 (T07)!
    t_out = next(l for l in d6["logistics"]["transportation"] if l["direction"] == "OUTBOUND")
    t_ret = next(l for l in d6["logistics"]["transportation"] if l["direction"] == "RETURN")
    assert t_out["booking_status"] == "CONFIRMED"
    assert t_out["passenger_count"] == 4
    assert t_ret["passenger_count"] == 6
    assert d6["logistics"]["accommodations"][0]["guest_count"] == 6
    assert d6["logistics"]["accommodations"][0]["room_count"] == 3
    # T19: Custom checklist & expenses preserved!
    assert any(c["checklist_id"] == "chk_be062_keep" and c["checked"] is True for c in d6["checklist"])
    ledger_after = client.get(f"/api/v1/trips/{tid}/expenses", headers=owner_h).json()
    assert ledger_after["ledger_version"] == ledger_before["ledger_version"]
    assert ledger_after["total_expenses"] == 1_200_000.0

    # T20 (after regenerate): Assistant BE06.1 reflects updated 6-guest coverage & itinerary!
    chat_regen = client.post(
        f"/api/v1/trips/{tid}/assistant/chat",
        json={"message": "Tiền xe chiều về mỗi người bao nhiêu?"},
        headers=owner_h,
    )
    assert chat_regen.status_code == 200, chat_regen.text
    assert "290.000" in chat_regen.json()["answer"]


def test_t03_t04_t06_budget_exceeded_unknown_stay_and_all_transport_only(client, db_session, monkeypatch):
    """T03: logistics exceeds budget; T04: unknown stay price; T06: all-transport-only trip."""
    monkeypatch.setattr(planning_service.settings, "PLANNING_FALLBACK_ENABLED", False)
    places = _seed_real_dalat_catalog_and_clusters(db_session)
    free_ids = _pick_free_24h_sightseeing(db_session, places, 2)
    paid_place = next(
        p for p in places.values()
        if p.verification_status == "verified"
        and p.ticket_price is not None
        and p.ticket_price >= 100_000
        and (p.opening_schedule or {}).get("status") == "open_24h"
    )
    _, owner_h = _create_user(db_session, "t03_owner@example.com", "Chủ T03")

    # T03-a: Logistics exceeds 2.5M budget, Gemini tries to schedule PAID stop -> 502 & ZERO trips saved!
    _mock_providers(
        monkeypatch,
        gemini_handler=lambda _: _gemini_json_response(
            {
                "status": "draft",
                "failure": None,
                "plan": {
                    "days": [
                        {"day_number": 1, "stops": []},
                        {"day_number": 2, "stops": [{"place_id": paid_place.id, "start_time": "09:00", "end_time": "10:00", "ai_reason": "Vé đắt."}]},
                        {"day_number": 3, "stops": [{"place_id": free_ids[0], "start_time": "09:00", "end_time": "10:00", "ai_reason": "Miễn phí."}]},
                    ]
                },
            }
        ),
    )
    t03_paid = client.post(
        "/api/v1/trips/generate",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-12",
            "budget": 2_500_000,
            "num_people": 4,
            "logistics_preferences": {"preferred_transport_mode": "BUS", "preferred_accommodation_type": "HOMESTAY"},
        },
        headers=owner_h,
    )
    assert t03_paid.status_code == 502, t03_paid.text
    assert db_session.query(Trip).count() == 0

    # T03-b: Logistics exceeds 2.5M budget, Gemini schedules FREE stops -> DRAFT saved with deficit warnings, apply blocked (409)
    captured_t03: list[dict] = []

    def free_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        captured_t03.append(json.loads(body["contents"][0]["parts"][0]["text"]))
        return _gemini_json_response(
            {
                "status": "draft",
                "failure": None,
                "plan": {
                    "days": [
                        {"day_number": 1, "stops": []},
                        {"day_number": 2, "stops": [{"place_id": free_ids[0], "start_time": "09:00", "end_time": "10:00", "ai_reason": "Điểm miễn phí."}]},
                        {"day_number": 3, "stops": [{"place_id": free_ids[1], "start_time": "09:00", "end_time": "10:00", "ai_reason": "Điểm miễn phí."}]},
                    ]
                },
            }
        )

    _mock_providers(monkeypatch, gemini_handler=free_handler)
    t03_free = client.post(
        "/api/v1/trips/generate",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-12",
            "budget": 2_500_000,
            "num_people": 4,
            "logistics_preferences": {"preferred_transport_mode": "BUS", "preferred_accommodation_type": "HOMESTAY"},
        },
        headers=owner_h,
    )
    assert t03_free.status_code == 201, t03_free.text
    assert captured_t03[0]["activity_budget_vnd"]["logistics_exceeds_budget"] is True
    assert captured_t03[0]["activity_budget_vnd"]["remaining_max_vnd"] == 0.0
    assert t03_free.json()["budget_summary"]["within_budget_certain"] is False
    # Applying an over-budget trip must still be blocked (409)
    apply_over = client.post(f"/api/v1/trips/{t03_free.json()['trip_id']}/apply", json={}, headers=owner_h)
    assert apply_over.status_code == 409

    # T04: Unknown/INSUFFICIENT_DATA accommodation price -> Gemini gets has_unknown_logistics_costs=True, remaining_min_vnd=None
    captured_t04: list[dict] = []
    _mock_providers(monkeypatch, gemini_handler=lambda req: _window_plan_from_request(req, captured_t04))
    t04 = client.post(
        "/api/v1/trips/generate",
        json={
            "destination": "Đà Lạt",
            "start_date": "2027-03-15",
            "end_date": "2027-03-16",
            "budget": 5_000_000,
            "num_people": 6,
            "accommodations": [
                {
                    "accommodation_id": "acc_unk",
                    "name": "Homestay Chưa Rõ Số Phòng",
                    "checkin_at": "2027-03-15T14:00:00+07:00",
                    "checkout_at": "2027-03-16T12:00:00+07:00",
                    "guest_count": 6,
                    "price_per_room_per_night": 500_000,
                    "booking_status": "NOT_BOOKED",
                }
            ],
        },
        headers=owner_h,
    )
    assert t04.status_code == 201, t04.text
    ab_t04 = captured_t04[0]["activity_budget_vnd"]
    assert ab_t04["logistics_cost_status"] == "INSUFFICIENT_DATA"
    assert ab_t04["has_unknown_logistics_costs"] is True
    assert ab_t04["remaining_min_vnd"] is None
    assert ab_t04["within_budget_certain"] is None
    assert t04.json()["budget_summary"]["within_budget_certain"] is None

    # T06: Entire trip transport-only -> never calls Gemini, succeeds with stops=[]
    _, owner_t06_h = _create_user(db_session, "t06_owner@example.com", "Chủ T06")
    _mock_providers(monkeypatch, gemini_handler=lambda _: (_ for _ in ()).throw(AssertionError("Should not call Gemini")))
    t06 = client.post(
        "/api/v1/trips/generate",
        json={
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-20",
            "end_date": "2027-03-20",
            "budget": 2_000_000,
            "num_people": 2,
            "transport_only_days": [1],
            "transportation": [
                {
                    "transport_id": "only_bus_out",
                    "direction": "OUTBOUND",
                    "transport_mode": "BUS",
                    "departure_at": "2027-03-20T06:00:00+07:00",
                    "arrival_at": "2027-03-20T12:30:00+07:00",
                    "passenger_count": 2,
                    "price_per_person": 300_000,
                    "booking_status": "CONFIRMED",
                },
                {
                    "transport_id": "only_bus_ret",
                    "direction": "RETURN",
                    "transport_mode": "BUS",
                    "departure_at": "2027-03-20T14:00:00+07:00",
                    "arrival_at": "2027-03-20T21:00:00+07:00",
                    "passenger_count": 2,
                    "price_per_person": 300_000,
                    "booking_status": "CONFIRMED",
                },
            ],
        },
        headers=owner_t06_h,
    )
    assert t06.status_code == 201, t06.text
    assert t06.json()["transport_only_days"] == [1]
    assert t06.json()["days"][0]["items"] == []


def test_t09_t10_t14_t15_reject_closed_insufficient_travel_fake_id_timeout_and_malformed_json(
    client, db_session, monkeypatch
):
    """T09 (closed weekday), T10 (insufficient verified travel time), T14 (fake place_id), T15 (timeout & malformed JSON)."""
    monkeypatch.setattr(planning_service.settings, "PLANNING_FALLBACK_ENABLED", False)
    places = _seed_real_dalat_catalog_and_clusters(db_session)
    free_ids = _pick_free_24h_sightseeing(db_session, places, 2)
    _, owner_h = _create_user(db_session, "t09_owner@example.com", "Chủ T09")

    # 2027-03-09 is Tuesday (dalat_ffb6d08e1b = Anna's Coffee House is CLOSED on Tuesday!)
    tuesday = "2027-03-09"
    assert date.fromisoformat(tuesday).weekday() == 1

    # T09: Gemini schedules Tuesday-closed place on Tuesday -> rejected 502, ZERO trips saved!
    _mock_providers(
        monkeypatch,
        gemini_handler=lambda _: _gemini_json_response(
            {
                "status": "draft",
                "failure": None,
                "plan": {
                    "days": [
                        {
                            "day_number": 1,
                            "stops": [
                                {"place_id": "dalat_ffb6d08e1b", "start_time": "09:00", "end_time": "10:30", "ai_reason": "Cà phê."}
                            ],
                        }
                    ]
                },
            }
        ),
    )
    res_t09 = client.post(
        "/api/v1/trips/generate",
        json={"destination": "Đà Lạt", "start_date": tuesday, "end_date": tuesday, "budget": 2_000_000, "num_people": 2},
        headers=owner_h,
    )
    assert res_t09.status_code == 502, res_t09.text
    assert db_session.query(Trip).count() == 0

    # T10: Two shortlisted stops separated by 10 mins when verified route takes 60 mins -> rejected 422, ZERO trips saved!
    def t10_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        up = json.loads(body["contents"][0]["parts"][0]["text"])
        gps_places = [
            p for p in up["places"]
            if p.get("latitude") is not None and p.get("longitude") is not None
            and (p.get("open_time") is None or (p["open_time"] <= "09:00" and (p.get("close_time") or "23:59") >= "11:10"))
        ]
        assert len(gps_places) >= 2
        return _gemini_json_response(
            {
                "status": "draft",
                "failure": None,
                "plan": {
                    "days": [
                        {
                            "day_number": 1,
                            "stops": [
                                {"place_id": gps_places[0]["id"], "start_time": "09:00", "end_time": "10:00", "ai_reason": "Điểm 1."},
                                {"place_id": gps_places[1]["id"], "start_time": "10:10", "end_time": "11:10", "ai_reason": "Điểm 2."},
                            ],
                        }
                    ]
                },
            }
        )

    _mock_providers(
        monkeypatch,
        route_duration_mins=60,
        route_verified=True,
        gemini_handler=t10_handler,
    )
    res_t10 = client.post(
        "/api/v1/trips/generate",
        json={"destination": "Đà Lạt", "start_date": "2027-03-10", "end_date": "2027-03-10", "budget": 2_000_000, "num_people": 2},
        headers=owner_h,
    )
    assert res_t10.status_code == 422, res_t10.text
    assert "di chuyển" in res_t10.text
    assert db_session.query(Trip).count() == 0

    _, owner_t14_h = _create_user(db_session, "t14_owner@example.com", "Chủ T14")
    # T14: Gemini returns non-existent place_id -> 502, ZERO trips saved!
    _mock_providers(
        monkeypatch,
        gemini_handler=lambda _: _gemini_json_response(
            {
                "status": "draft",
                "failure": None,
                "plan": {
                    "days": [
                        {"day_number": 1, "stops": [{"place_id": "fake_hallucinated_999", "start_time": "09:00", "end_time": "10:00", "ai_reason": "Ảo."}]}
                    ]
                },
            }
        ),
    )
    res_t14 = client.post(
        "/api/v1/trips/generate",
        json={"destination": "Đà Lạt", "start_date": "2027-03-10", "end_date": "2027-03-10", "budget": 2_000_000, "num_people": 2},
        headers=owner_t14_h,
    )
    assert res_t14.status_code == 502, res_t14.text
    assert db_session.query(Trip).count() == 0

    # T15-a: Gemini malformed JSON -> 502, 1 attempt, ZERO trips saved!
    calls: list[int] = []

    def broken_json(req):
        calls.append(1)
        return _gemini_json_response("{not valid json")

    _mock_providers(monkeypatch, gemini_handler=broken_json)
    res_t15_json = client.post(
        "/api/v1/trips/generate",
        json={"destination": "Đà Lạt", "start_date": "2027-03-10", "end_date": "2027-03-10", "budget": 2_000_000, "num_people": 2},
        headers=owner_t14_h,
    )
    assert res_t15_json.status_code == 502
    assert len(calls) == 1
    assert db_session.query(Trip).count() == 0

    # T15-b: Gemini timeout -> bounded retry (2 calls max), 503, ZERO trips saved!
    timeout_calls: list[int] = []

    async def fast_sleep(_):
        return None

    monkeypatch.setattr(planning_service.asyncio, "sleep", fast_sleep)

    def timeout_handler(req):
        timeout_calls.append(1)
        raise httpx.ReadTimeout("mock timeout", request=req)

    _mock_providers(monkeypatch, gemini_handler=timeout_handler)
    res_t15_to = client.post(
        "/api/v1/trips/generate",
        json={"destination": "Đà Lạt", "start_date": "2027-03-10", "end_date": "2027-03-10", "budget": 2_000_000, "num_people": 2},
        headers=owner_t14_h,
    )
    assert res_t15_to.status_code == 503
    assert len(timeout_calls) == 2
    assert db_session.query(Trip).count() == 0


def test_t17_non_dalat_destination_hoian_no_hardcoding(client, db_session, monkeypatch):
    """T17: Completely non-Dalat route (Hà Nội -> Hội An) verifies zero Dalat hardcoding across planning, feasibility & assistant."""
    db_session.add_all(
        [
            Place(
                id="hoian_bridge",
                name="Chùa Cầu Hội An",
                city="Hội An",
                category="Văn hóa",
                latitude=15.8771,
                longitude=108.3261,
                open_time="07:00",
                close_time="21:00",
                avg_duration_mins=60,
                ticket_price=0.0,
                is_indoor=False,
                rating_score=4.8,
                verification_status="verified",
            ),
            Place(
                id="hoian_museum",
                name="Bảo tàng Lịch sử Hội An",
                city="Hội An",
                category="Văn hóa",
                latitude=15.8780,
                longitude=108.3280,
                open_time="08:00",
                close_time="17:00",
                avg_duration_mins=60,
                ticket_price=80_000.0,
                is_indoor=True,
                rating_score=4.6,
                verification_status="verified",
            ),
            Place(
                id="hoian_hotel",
                name="Khách sạn Phố Cổ Hội An",
                city="Hội An",
                category="hotel",
                latitude=15.8775,
                longitude=108.3270,
                open_time="00:00",
                close_time="23:59",
                ticket_price=None,
                is_indoor=True,
                rating_score=4.7,
                verification_status="verified",
            ),
        ]
    )
    db_session.commit()
    _, owner_h = _create_user(db_session, "t17_owner@example.com", "Chủ Hội An")

    captured: list[dict] = []
    _mock_providers(monkeypatch, gemini_handler=lambda req: _window_plan_from_request(req, captured))

    res = client.post(
        "/api/v1/trips/generate",
        json={
            "title": "Hội An 2N1Đ",
            "origin_city": "Hà Nội",
            "destination": "Hội An",
            "start_date": "2027-05-01",
            "end_date": "2027-05-02",
            "budget": 8_000_000,
            "num_people": 2,
            "transportation": [
                {
                    "transport_id": "hn_ha_out",
                    "direction": "OUTBOUND",
                    "transport_mode": "FLIGHT",
                    "provider_name": "Hãng Bay Mẫu",
                    "departure_location": "Sân bay Nội Bài",
                    "arrival_location": "Sân bay Đà Nẵng",
                    "departure_at": "2027-05-01T06:00:00+07:00",
                    "arrival_at": "2027-05-01T07:30:00+07:00",
                    "passenger_count": 2,
                    "price_per_person": 1_200_000,
                    "booking_status": "CONFIRMED",
                },
                {
                    "transport_id": "hn_ha_ret",
                    "direction": "RETURN",
                    "transport_mode": "FLIGHT",
                    "provider_name": "Hãng Bay Mẫu",
                    "departure_location": "Sân bay Đà Nẵng",
                    "arrival_location": "Sân bay Nội Bài",
                    "departure_at": "2027-05-02T19:00:00+07:00",
                    "arrival_at": "2027-05-02T20:30:00+07:00",
                    "passenger_count": 2,
                    "price_per_person": 1_200_000,
                    "booking_status": "CONFIRMED",
                },
            ],
            "accommodations": [
                {
                    "accommodation_id": "ha_stay",
                    "place_id": "hoian_hotel",
                    "name": "Khách sạn Phố Cổ Hội An",
                    "checkin_at": "2027-05-01T14:00:00+07:00",
                    "checkout_at": "2027-05-02T12:00:00+07:00",
                    "room_count": 1,
                    "guest_count": 2,
                    "price_per_room_per_night": 900_000,
                    "booking_status": "CONFIRMED",
                }
            ],
        },
        headers=owner_h,
    )
    assert res.status_code == 201, res.text
    data = res.json()
    assert data["destination"] == "Hội An"
    assert data["origin_city"] == "Hà Nội"
    # Remaining budget sent to Gemini: 8M - (2.4M + 2.4M + 0.9M) = 2.3M exact
    ab = captured[0]["activity_budget_vnd"]
    assert ab["logistics_cost_status"] == "EXACT"
    assert ab["logistics_min_vnd"] == 5_700_000.0
    assert ab["remaining_min_vnd"] == 2_300_000.0
    assert ab["remaining_max_vnd"] == 2_300_000.0
    # Assistant answers cleanly for Hội An without Dalat hardcoding
    chat = client.post(
        f"/api/v1/trips/{data['trip_id']}/assistant/chat",
        json={"message": "Mình đi bằng phương tiện gì và ở đâu?"},
        headers=owner_h,
    )
    assert chat.status_code == 200
    assert "Hãng Bay Mẫu" in chat.json()["answer"] or "máy bay" in chat.json()["answer"].lower()
