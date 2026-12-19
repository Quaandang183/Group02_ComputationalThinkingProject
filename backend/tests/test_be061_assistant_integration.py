"""BE06.1 Selective AI Assistant Integration Tests (Groups A–T).

Exercises real POST /api/v1/trips/{trip_id}/assistant/chat against isolated SQLite
seeded with real dalat_places_cleaned.json + mocked offline providers (zero live APIs).
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import event

from app.api import assistant_routes, trip_routes
from app.core.security import create_access_token, get_password_hash, limiter
from app.database.models import ActivityCheckin, Expense, Itinerary, Notification, Place, Trip, TripMember, User
from app.database.seed import map_place_record
from app.modules.planning.assistant_service import AssistantAnswer, AssistantProposal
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


def _pick_sightseeing_ids(places: dict[str, Place], count: int = 4) -> list[str]:
    chosen: list[str] = []
    for pid, p in sorted(places.items()):
        if p.verification_status != "verified" or p.latitude is None or p.longitude is None:
            continue
        cat = (p.category or "").lower()
        if any(tok in cat for tok in ("homestay", "hotel", "khách sạn", "lưu trú", "resort", "villa", "stay")):
            continue
        if (p.opening_schedule or {}).get("status") == "open_24h":
            chosen.append(pid)
        if len(chosen) >= count:
            break
    return chosen


def _mock_offline(monkeypatch, sightseeing_ids: list[str], *, rain_by_date: dict[str, float] | None = None):
    rain_map = rain_by_date or {}

    async def fake_route(origin, dest, mode="driving"):
        return {
            "distance_km": 2.4,
            "duration_mins": 10,
            "source": "tomtom_routes",
            "verified": True,
            "traffic_status": "NORMAL",
            "traffic_delay_mins": 0,
        }

    async def fake_weather(lat, lng, start_d, end_d):
        out, cur = [], start_d
        while cur <= end_d:
            iso = cur.isoformat()
            out.append({
                "date": iso,
                "available": True,
                "rain_probability_percent": rain_map.get(iso, 15.0),
                "min_temperature_c": 16.0,
                "max_temperature_c": 24.0,
                "summary": "mưa rào" if rain_map.get(iso, 15.0) >= 70 else "nắng nhẹ",
            })
            cur += timedelta(days=1)
        return out

    async def fake_generate_plan(context, *, allowed_place_ids, expected_days, required_place_ids=None, excluded_place_ids=None):
        transport_days = set(context.get("transport_only_days") or [])
        days_out = []
        idx = 0
        for d in range(1, expected_days + 1):
            if d in transport_days:
                days_out.append({"day_number": d, "stops": []})
            else:
                days_out.append({
                    "day_number": d,
                    "stops": [{
                        "place_id": sightseeing_ids[idx % len(sightseeing_ids)],
                        "start_time": "08:30",
                        "end_time": "10:00",
                        "ai_reason": f"Điểm hợp lệ ngày {d}.",
                    }],
                })
                idx += 1
        return PlanningResponse.model_validate(
            {"status": "draft", "plan": {"days": days_out}, "failure": None},
            context={"transport_only_days": transport_days},
        )

    monkeypatch.setattr(trip_routes, "get_route", fake_route)
    monkeypatch.setattr(trip_routes, "get_daily_forecast", fake_weather)
    monkeypatch.setattr(trip_routes, "generate_plan", fake_generate_plan)


def _chat(client, trip_id: str, headers: dict[str, str], message: str, *, current_item_id: str | None = None) -> dict[str, Any]:
    limiter._storage.reset()
    body: dict[str, Any] = {"message": message}
    if current_item_id is not None:
        body["current_item_id"] = current_item_id
    res = client.post(f"/api/v1/trips/{trip_id}/assistant/chat", json=body, headers=headers)
    assert res.status_code == 200, f"Chat failed for {message!r}: {res.text}"
    return res.json()


# ==============================================================================
# GROUPS A, B, C, D, E, F, G, H, K, O, Q, R, T — FULL JOURNEY E2E ASSISTANT
# ==============================================================================

def test_be061_a_to_h_k_o_q_r_t_full_journey_assistant_e2e(client, db_session, monkeypatch):
    """Covers A (transport & meeting), B (arrival & return), C (homestay & check-in/out),
    D (multi-booking & unbooked list), E/F/G (exact/range/actual/remaining/per-person/transport/stay budget),
    H (checklist live update), K (TRANSPORT_ONLY & overnight + tomorrow + next stop),
    O (zero SQL mutation during chat), Q (write command refusal), R (no-diacritic Vietnamese),
    and T (snapshot reflects regenerate/replan)."""
    places = _seed_real_dalat_catalog(db_session)
    sightseeing = _pick_sightseeing_ids(places)
    _, owner_h = _create_user(db_session, "be061_own@example.com", "Chủ BE061")
    _mock_offline(monkeypatch, sightseeing)

    created = client.post(
        "/api/v1/trips/generate",
        json={
            "title": "Đà Lạt 3N2Đ nhóm 4 người",
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-03-10",
            "end_date": "2027-03-12",
            "budget": 6_000_000,
            "num_people": 4,
            "logistics_preferences": {
                "preferred_transport_mode": "BUS",
                "preferred_accommodation_type": "HOMESTAY",
            },
        },
        headers=owner_h,
    )
    assert created.status_code == 201, created.text
    d = created.json()
    tid = d["trip_id"]
    rev_initial = d["revision"]
    bs = d["budget_summary"]

    # Track SQL writes during chat (O: ZERO INSERT/UPDATE/DELETE during chat!)
    sql_writes: list[str] = []

    def _before_exec(conn, cursor, statement, parameters, context, executemany):
        stmt = statement.strip().upper()
        if stmt.startswith(("INSERT", "UPDATE", "DELETE")):
            sql_writes.append(statement)

    event.listen(db_session.bind, "before_cursor_execute", _before_exec)
    try:
        monkeypatch.setattr(assistant_routes, "_local_now", lambda: datetime(2027, 3, 10, 18, 0, tzinfo=LOCAL_TZ))

        # A: Transport mode, provider, and meeting questions (BE061-R01)
        for q_text in ("Đi xe gì?", "Mình đi xe gì?", "Nhóm đi bằng phương tiện nào?", "Đi xe khách hay máy bay?", "Nhà xe nào?"):
            ans = _chat(client, tid, owner_h, q_text)["answer"]
            assert "Phương Trang" in ans and "Xe khách" in ans, f"{q_text} -> {ans}"
            assert "chưa xác minh" in ans

        for q_meet in ("Tập trung ở bến xe nào?", "Khi nào phải có mặt ở bến xe?"):
            ans = _chat(client, tid, owner_h, q_meet)["answer"]
            assert "22:30" in ans and "Bến xe Miền Đông Mới" in ans, f"{q_meet} -> {ans}"

        # B: Arrival & return questions (BE061-R01)
        for q_arr in ("Mấy giờ tới Đà Lạt?", "Mấy giờ đến nơi?", "Bao giờ tới nơi?"):
            ans = _chat(client, tid, owner_h, q_arr)["answer"]
            assert "06:00 ngày 11/03/2027" in ans, f"{q_arr} -> {ans}"
            assert "Chiều về" not in ans

        for q_ret in ("Chuyến về lúc nào?", "Mấy giờ về Sài Gòn?", "Xe về xuất phát ở đâu?"):
            ans = _chat(client, tid, owner_h, q_ret)["answer"]
            assert "14:00 ngày 12/03/2027" in ans, f"{q_ret} -> {ans}"
            assert "Chiều về" in ans

        # C: Homestay, check-in & check-out
        ans_stay = _chat(client, tid, owner_h, "Ở homestay nào, mấy giờ nhận phòng và trả phòng?")["answer"]
        assert "Củi Homestay" in ans_stay
        assert "14:00 ngày 11/03/2027" in ans_stay
        assert "12:00 ngày 12/03/2027" in ans_stay
        assert "Số đêm: 1" in ans_stay

        # D: Booking list (must NOT ask back "bạn muốn xem vé nào"!)
        ans_unbooked = _chat(client, tid, owner_h, "Còn vé nào chưa đặt?")["answer"]
        assert "Bạn muốn xem" not in ans_unbooked
        assert "chưa đặt" in ans_unbooked
        assert "chiều đi" in ans_unbooked.lower() and "chiều về" in ans_unbooked.lower()

        ans_ret_bk = _chat(client, tid, owner_h, "Vé chiều về đặt chưa?")["answer"]
        assert "chiều về" in ans_ret_bk.lower() and "chưa đặt" in ans_ret_bk

        # E, F, G: Budget range, projected remaining vs actual remaining, transport/stay/per-person costs (BE061-R02!)
        est_min = int(bs["estimated_min_total"])
        est_max = int(bs["estimated_max_total"])
        rem_proj_min = 6_000_000 - est_max
        rem_proj_max = 6_000_000 - est_min
        assert bs["remaining_budget"] != rem_proj_min  # Verify old remaining_budget was naive!

        ans_budget = _chat(client, tid, owner_h, "Ngân sách còn bao nhiêu?")["answer"]
        assert f"{rem_proj_min:,}".replace(",", ".") in ans_budget, ans_budget
        assert f"{rem_proj_max:,}".replace(",", ".") in ans_budget, ans_budget
        assert "Còn lại theo thực chi: 6.000.000 ₫" in ans_budget
        assert "Còn lại theo dự toán:" in ans_budget

        ans_t_cost = _chat(client, tid, owner_h, "Tiền xe hai chiều bao nhiêu?")["answer"]
        assert "2.320.000 ₫–2.800.000 ₫" in ans_t_cost

        ans_s_cost = _chat(client, tid, owner_h, "Tiền homestay bao nhiêu?")["answer"]
        assert "600.000 ₫–1.300.000 ₫" in ans_s_cost

        ans_pp = _chat(client, tid, owner_h, "Mỗi người bao nhiêu tiền?")["answer"]
        assert "4 người" in ans_pp

        ans_actual = _chat(client, tid, owner_h, "Đã chi thực tế bao nhiêu?")["answer"]
        assert "0 ₫" in ans_actual and "6.000.000 ₫" in ans_actual

        # K: TRANSPORT_ONLY Day 1 shows fixed events + tomorrow shows Day 2 sightseeing + next stop works
        ans_day1 = _chat(client, tid, owner_h, "Hôm nay có lịch gì?")["answer"]
        assert "22:30" in ans_day1 and "23:00" in ans_day1 and "tiếp tục sang hôm sau" in ans_day1
        assert "Chưa có hoạt động nào" not in ans_day1

        ans_tmr = _chat(client, tid, owner_h, "Ngày mai đi đâu?")["answer"]
        assert "11/03/2027" in ans_tmr and "08:30" in ans_tmr

        ans_next = _chat(client, tid, owner_h, "Hoạt động tiếp theo là gì?")["answer"]
        assert "22:30" in ans_next

        # Q: Write command refusal
        ans_write = _chat(client, tid, owner_h, "Tự đặt vé xe và đổi lịch ngay giúp tôi")
        assert "chỉ đọc" in ans_write["answer"] and ans_write["proposals"] == []
        assert ans_write["revision"] == rev_initial

        # R: Vietnamese without diacritics works identically
        ans_nodiac = _chat(client, tid, owner_h, "di xe gi va may gio toi noi?")["answer"]
        assert "Phương Trang" in ans_nodiac or "06:00" in ans_nodiac
        ans_nodiac_b = _chat(client, tid, owner_h, "ngan sach con bao nhieu?")["answer"]
        assert f"{rem_proj_min:,}".replace(",", ".") in ans_nodiac_b

        # O: Confirm ZERO SQL mutations occurred during all 20+ chat turns!
        assert sql_writes == [], f"Unexpected SQL writes during read-only chat: {sql_writes}"
    finally:
        event.remove(db_session.bind, "before_cursor_execute", _before_exec)

    # H: Checklist updates between two turns
    cl_before = _chat(client, tid, owner_h, "Tôi còn phải chuẩn bị gì?")
    assert len(cl_before["reminders"]) >= 2
    first_item = d["checklist"][0]
    updated_cl = [
        {**item, "checked": True} if item["checklist_id"] == first_item["checklist_id"] else item
        for item in d["checklist"]
    ]
    p_cl = client.patch(
        f"/api/v1/trips/{tid}/checklist",
        json={"expected_revision": rev_initial, "checklist": updated_cl},
        headers=owner_h,
    )
    assert p_cl.status_code == 200
    cl_after = _chat(client, tid, owner_h, "Còn vật dụng nào chưa đánh dấu?")
    assert first_item["label"] not in cl_after["reminders"]

    # T: Snapshot updates immediately after regenerate (4 -> 6 guests)
    regen6 = client.post(f"/api/v1/trips/{tid}/generate", json={"party_size": 6, "notes": "6 người"}, headers=owner_h)
    assert regen6.status_code == 200
    ans_6_cost = _chat(client, tid, owner_h, "Chi phí di chuyển bao nhiêu?")["answer"]
    assert "3.480.000 ₫–4.200.000 ₫" in ans_6_cost


# ==============================================================================
# GROUPS L, E (unknown/lower-bound/over-budget), NON-DALAT DESTINATION
# ==============================================================================

def test_be061_l_e_group_growth_uncovered_tickets_and_non_dalat_destination(client, db_session, monkeypatch):
    """Covers L (group grows 4->6 while confirmed booking only covers 4 tickets -> NEVER claims enough!),
    E (unknown/over-budget semantics), and proves zero hardcoded Dalat/FUTA assumptions using Nha Trang."""
    owner, owner_h = _create_user(db_session, "be061_nt@example.com", "Chủ Nha Trang")
    nt_place = Place(
        id="nt_p1",
        name="Tháp Bà Ponagar",
        city="Nha Trang",
        category="Di tích",
        latitude=12.265,
        longitude=109.195,
        open_time="06:00",
        close_time="18:00",
        ticket_price=30000.0,
        is_indoor=False,
        verification_status="verified",
    )
    db_session.add(nt_place)
    db_session.commit()

    # Non-Dalat trip: Hà Nội -> Nha Trang, 4 confirmed tickets, then grow to 6 guests!
    created = client.post(
        "/api/v1/trips",
        json={
            "title": "Nha Trang 3N2Đ",
            "origin_city": "Hà Nội",
            "destination": "Nha Trang",
            "start_date": "2027-06-10",
            "end_date": "2027-06-12",
            "budget": 5_000_000,
            "num_people": 6,
            "transportation": [
                {
                    "transport_id": "nt-flight-out",
                    "direction": "OUTBOUND",
                    "transport_mode": "FLIGHT",
                    "provider_name": "Vietnam Airlines",
                    "departure_location": "Sân bay Nội Bài",
                    "arrival_location": "Sân bay Cam Ranh",
                    "departure_at": "2027-06-10T07:00:00+07:00",
                    "arrival_at": "2027-06-10T09:00:00+07:00",
                    "passenger_count": 4,
                    "total_cost": 4_000_000,
                    "booking_status": "CONFIRMED",
                },
                {
                    "transport_id": "nt-flight-ret",
                    "direction": "RETURN",
                    "transport_mode": "FLIGHT",
                    "provider_name": "Vietnam Airlines",
                    "departure_location": "Sân bay Cam Ranh",
                    "arrival_location": "Sân bay Nội Bài",
                    "departure_at": "2027-06-12T17:00:00+07:00",
                    "arrival_at": "2027-06-12T19:00:00+07:00",
                    "passenger_count": 4,
                    "total_cost": 4_000_000,
                    "booking_status": "CONFIRMED",
                },
            ],
            "accommodations": [
                {
                    "accommodation_id": "nt-hotel-1",
                    "name": "Khách sạn Biển Xanh",
                    "address": "10 Trần Phú, Nha Trang",
                    "checkin_at": "2027-06-10T14:00:00+07:00",
                    "checkout_at": "2027-06-12T12:00:00+07:00",
                    "guest_count": 4,
                    "room_count": 2,
                    "room_capacity": 2,
                    "nights": 2,
                    "total_cost": 2_000_000,
                    "booking_status": "CONFIRMED",
                }
            ],
        },
        headers=owner_h,
    )
    assert created.status_code == 201, created.text
    tid = created.json()["trip_id"]

    # Non-Dalat transport & arrival & return answers work dynamically without hardcoding!
    ans_mode = _chat(client, tid, owner_h, "Nhóm đi bằng phương tiện nào?")["answer"]
    assert "Máy bay" in ans_mode and "Vietnam Airlines" in ans_mode
    ans_arr = _chat(client, tid, owner_h, "Mấy giờ tới Nha Trang?")["answer"]
    assert "09:00 ngày 10/06/2027" in ans_arr and "Cam Ranh" in ans_arr
    ans_ret = _chat(client, tid, owner_h, "Mấy giờ về Hà Nội?")["answer"]
    assert "17:00 ngày 12/06/2027" in ans_ret

    # L: Coverage check -> 6 guests, only 4 tickets & capacity 4 -> MUST NOT claim enough!
    ans_cov = _chat(client, tid, owner_h, "Có đủ chỗ cho cả nhóm không?")["answer"]
    assert "Chưa đủ cho cả nhóm 6 người" in ans_cov
    assert "4/6" in ans_cov and "thiếu 2" in ans_cov

    ans_short = _chat(client, tid, owner_h, "Còn thiếu bao nhiêu vé?")["answer"]
    assert "thiếu 2 vé" in ans_short

    # E: Over-budget + unknown extra costs -> explains minimum overage & never invents lower bound for remaining!
    ans_over = _chat(client, tid, owner_h, "Có vượt ngân sách không?")["answer"]
    assert "vượt ngân sách" in ans_over.lower()
    assert "5.000.000" in ans_over


# ==============================================================================
# GROUPS I, J, M, N, P, S — CHECK-IN, SMART NOTICE, PRIVACY, AUTHZ, FORGED PROPOSAL, LEGACY
# ==============================================================================

def test_be061_i_j_m_n_p_s_checkin_notice_privacy_authz_forged_and_legacy(client, db_session, monkeypatch):
    """Covers I (member check-in), J (verified Smart Notice), M (outsider 404),
    N (zero PII/secret leaks), P (forged proposal stripped by validate_assistant_proposals),
    and S (legacy trip without logistics/budget_summary)."""
    owner, owner_h = _create_user(db_session, "be061_sec_o@example.com", "Nguyễn An")
    member, member_h = _create_user(db_session, "be061_sec_m@example.com", "Trần Bình")
    _, outsider_h = _create_user(db_session, "be061_sec_x@example.com", "Người Ngoài")

    p_out = Place(
        id="p_out_61", name="Đồi Chè Cầu Đất", city="Đà Lạt", category="Thiên nhiên",
        latitude=11.87, longitude=108.56, open_time="06:00", close_time="18:00",
        is_indoor=False, verification_status="verified",
    )
    p_in = Place(
        id="p_in_61", name="Bảo Tàng Lâm Đồng", city="Đà Lạt", category="Văn hóa",
        latitude=11.94, longitude=108.45, open_time="07:30", close_time="17:00",
        is_indoor=True, verification_status="verified",
    )
    db_session.add_all([p_out, p_in])
    db_session.commit()

    created = client.post(
        "/api/v1/trips",
        json={
            "title": "Trip Bảo Mật BE061",
            "origin_city": "TP.HCM",
            "destination": "Đà Lạt",
            "start_date": "2027-04-10",
            "end_date": "2027-04-10",
            "budget": 3_000_000,
            "num_people": 2,
            "notes": "PRIVATE_NOTE_SECRET_999 phone 0909888777",
            "transportation": [{
                "transport_id": "t-sec",
                "direction": "OUTBOUND",
                "transport_mode": "BUS",
                "provider_name": "Phương Trang",
                "booking_status": "CONFIRMED",
                "notes": "PNR_SECRET_ABC123 CCCD 079012345678",
            }],
        },
        headers=owner_h,
    )
    assert created.status_code == 201
    tid = created.json()["trip_id"]
    inv = client.post(f"/api/v1/trips/{tid}/invite", json={}, headers=owner_h).json()["invite_code"]
    assert client.post(f"/api/v1/trips/join/{inv}", json={}, headers=member_h).status_code == 200

    # Add itinerary item, 1/2 check-in, custom checklist with synthetic PII, and verified Smart Notice
    it = Itinerary(
        trip_id=tid, place_id="p_out_61", day_number=1, order_index=0,
        start_time="09:00", end_time="11:00", status="PENDING",
    )
    db_session.add(it)
    db_session.flush()
    db_session.add(ActivityCheckin(itinerary_id=it.id, user_id=owner.id, checkin_lat=11.87, checkin_lng=108.56))
    notice = Notification(
        trip_id=tid,
        user_id=owner.id,
        type="WEATHER",
        title="Cảnh báo mưa",
        message="Mưa lớn 90% tại Đồi Chè Cầu Đất, đề xuất chuyển sang Bảo Tàng Lâm Đồng.",
        action_payload={
            "trip_id": tid,
            "item_id": it.id,
            "affected_place_id": "p_out_61",
            "suggested_place_id": "p_in_61",
            "trigger": "rain",
            "verified": True,
            "resolved": False,
            "dismissed": False,
        },
    )
    trip_row = db_session.get(Trip, tid)
    trip_row.checklist_items = [
        {"checklist_id": "chk_pii", "label": "Liên hệ 0912345678 email secret@example.com CCCD 012345678901", "checked": False, "source": "USER"},
    ]
    db_session.add(notice)
    db_session.commit()

    monkeypatch.setattr(assistant_routes, "_local_now", lambda: datetime(2027, 4, 10, 9, 15, tzinfo=LOCAL_TZ))

    # M: Outsider gets 404 and cannot leak any trip data
    limiter._storage.reset()
    r_out = client.post(f"/api/v1/trips/{tid}/assistant/chat", json={"message": "Hôm nay đi đâu?"}, headers=outsider_h)
    assert r_out.status_code == 404
    assert "Đồi Chè" not in r_out.text

    # I: Check-in reports 1/2 checked in and names Trần Bình as missing
    r_ci = _chat(client, tid, owner_h, "Có ai chưa check-in không?", current_item_id=it.id)
    assert "1/2 thành viên đã check-in" in r_ci["answer"]
    assert "Trần Bình" in r_ci["answer"]

    # J: Verified Smart Notice returns proposal with requires_confirmation=True
    r_not = _chat(client, tid, owner_h, "Có cảnh báo thời tiết không?")
    assert r_not["requires_confirmation"] is True
    assert len(r_not["proposals"]) == 1
    assert r_not["proposals"][0]["replacement_place_id"] == "p_in_61"
    assert r_not["proposals"][0]["requires_confirmation"] is True

    # N: PII & private notes MUST NOT leak in checklist or transport answers!
    r_chk = _chat(client, tid, owner_h, "Checklist còn thiếu gì?")
    combined = json.dumps(r_chk, ensure_ascii=False)
    for forbidden in ("0912345678", "secret@example.com", "012345678901", "PNR_SECRET_ABC123", "PRIVATE_NOTE_SECRET_999", "079012345678"):
        assert forbidden not in combined

    # P: Forged proposal from assistant_service is ALWAYS stripped by validate_assistant_proposals!
    async def _forged_answer(trip_id, user_id, question, load_snapshot, *, today=None):
        await load_snapshot(trip_id, user_id)
        return AssistantAnswer(
            answer="Đề xuất giả.",
            reminders=[],
            proposals=[
                AssistantProposal(
                    trip_id=trip_id,
                    notice_id="999999",
                    item_id=it.id,
                    replacement_place_id="forged_place",
                    requires_confirmation=True,
                )
            ],
        )

    monkeypatch.setattr(assistant_routes, "answer_trip_question", _forged_answer)
    r_forged = _chat(client, tid, owner_h, "Có đề xuất nào không?")
    assert r_forged["proposals"] == []
    assert r_forged["requires_confirmation"] is False

    # Restore real answer_trip_question for S (legacy trip without _logistics/_schedule)
    from app.modules.planning.assistant_service import answer_trip_question as real_answer
    monkeypatch.setattr(assistant_routes, "answer_trip_question", real_answer)

    legacy = Trip(
        owner_id=owner.id,
        title="Legacy Trip BE061",
        destination_city="Đà Lạt",
        start_date=datetime(2027, 5, 1, 0, 0),
        end_date=datetime(2027, 5, 2, 0, 0),
        total_budget=Decimal("2000000"),
        status="DRAFT",
        budget_breakdown={"_party_size": 2, "_revision": 1},
        checklist_items=["Mang áo khoác"],
    )
    db_session.add(legacy)
    db_session.commit()

    r_leg_t = _chat(client, legacy.id, owner_h, "Đi xe gì?")
    assert "chưa có dữ liệu" in r_leg_t["answer"].lower()
    r_leg_b = _chat(client, legacy.id, owner_h, "Ngân sách còn bao nhiêu?")
    assert "2.000.000 ₫" in r_leg_b["answer"]
    r_leg_c = _chat(client, legacy.id, owner_h, "Tôi còn phải chuẩn bị gì?")
    assert r_leg_c["reminders"] == ["Mang áo khoác"]
