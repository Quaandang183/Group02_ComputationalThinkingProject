"""BE04.5-06 — Assistant Context Privacy & Allowlist Regression Tests."""
from __future__ import annotations

import json
import logging

from app.database.models import Notification, Trip
from app.modules.planning.assistant_context import build_authorized_trip_snapshot

MARKER_NOTES = "PRIVATE_NOTES_BE045"
MARKER_BOOKING = "PRIVATE_BOOKING_CODE_BE045"
MARKER_PAYMENT = "PRIVATE_PAYMENT_BE045"


def _register(client, email: str, full_name: str, password: str = "TripWise@2026") -> tuple[str, dict[str, str]]:
    res = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": full_name},
    )
    assert res.status_code == 201, res.text
    body = res.json()
    return body["user"]["user_id"], {"Authorization": f"Bearer {body['access_token']}"}


def test_be045_assistant_context_strips_private_notes_booking_codes_and_payment_markers(client, db_session, caplog):
    owner_id, h_owner = _register(client, "priv_owner@example.com", "Minh Anh")
    outsider_id, h_outsider = _register(client, "priv_outsider@example.com", "Người Ngoài")

    trip_res = client.post(
        "/api/v1/trips",
        json={
            "destination": "Đà Lạt",
            "start_date": "2026-12-20",
            "end_date": "2026-12-22",
            "budget": 6000000,
            "num_people": 2,
            "notes": f"Ghi chú chuyến đi {MARKER_NOTES}",
            "fixed_events": [
                {
                    "event_id": "fe_meet_1",
                    "event_type": "MEETING",
                    "title": "Họp mặt nhóm tại bến xe",
                    "start_at": "2026-12-20T07:00:00+07:00",
                    "end_at": "2026-12-20T08:00:00+07:00",
                    "location_name": "Bến xe Miền Đông",
                    "notes": f"Ghi chú nội bộ: {MARKER_NOTES} | Mã vé: {MARKER_BOOKING} | Thẻ: {MARKER_PAYMENT}",
                }
            ],
            "transportation": [
                {
                    "transport_id": "tr_bus_1",
                    "direction": "OUTBOUND",
                    "transport_mode": "BUS",
                    "provider_name": "Phương Trang",
                    "departure_location": "TP.HCM",
                    "arrival_location": "Đà Lạt",
                    "departure_at": "2026-12-20T08:30:00+07:00",
                    "arrival_at": "2026-12-20T14:30:00+07:00",
                    "booking_status": "CONFIRMED",
                    "notes": f"{MARKER_BOOKING} {MARKER_PAYMENT} CCCD 079099123456",
                }
            ],
            "accommodations": [
                {
                    "accommodation_id": "acc_1",
                    "accommodation_type": "HOTEL",
                    "name": "Khách sạn Đồi Thông",
                    "address": "12 Trần Hưng Đạo, Đà Lạt",
                    "checkin_at": "2026-12-20T15:00:00+07:00",
                    "checkout_at": "2026-12-22T12:00:00+07:00",
                    "booking_status": "CONFIRMED",
                    "notes": f"{MARKER_BOOKING} {MARKER_PAYMENT}",
                }
            ],
        },
        headers=h_owner,
    )
    assert trip_res.status_code == 201, trip_res.text
    trip_id = trip_res.json()["trip_id"]

    # Inject nested sensitive metadata directly into stored JSON/notification to test defense-in-depth sanitizer
    trip = db_session.get(Trip, trip_id)
    meta = dict(trip.budget_breakdown or {})
    meta["_logistics"]["transportation"][0]["booking_code"] = MARKER_BOOKING
    meta["_logistics"]["transportation"][0]["payment_details"] = {"card": MARKER_PAYMENT}
    meta["_logistics"]["accommodations"][0]["confirmation_code"] = MARKER_BOOKING
    trip.budget_breakdown = meta
    trip.checklist_items = [
        {
            "checklist_id": "chk_custom_priv",
            "label": "Mang áo ấm",
            "category": "Tự thêm",
            "checked": False,
            "source": "USER",
            "created_by": owner_id,
            "private_note": MARKER_NOTES,
        }
    ]
    db_session.add(
        Notification(
            trip_id=trip_id,
            user_id=owner_id,
            type="WEATHER",
            title="Cảnh báo mưa",
            message="Chiều có mưa nhẹ.",
            action_payload={
                "trip_id": trip_id,
                "resolved": False,
                "booking_code": MARKER_BOOKING,
                "payment_info": MARKER_PAYMENT,
                "notes": MARKER_NOTES,
            },
        )
    )
    db_session.commit()

    # 1. Outsider CANNOT load snapshot or call assistant API
    assert build_authorized_trip_snapshot(db_session, trip_id=trip_id, user_id=outsider_id) is None
    r_out = client.post(
        f"/api/v1/trips/{trip_id}/assistant/chat",
        json={"message": "Lịch trình hôm nay thế nào?"},
        headers=h_outsider,
    )
    assert r_out.status_code == 404

    # 2. Serialized snapshot MUST NOT contain ANY private marker
    snapshot = build_authorized_trip_snapshot(db_session, trip_id=trip_id, user_id=owner_id)
    assert snapshot is not None
    serialized = json.dumps(snapshot, ensure_ascii=False)
    for marker in (MARKER_NOTES, MARKER_BOOKING, MARKER_PAYMENT, "079099123456", "priv_owner@example.com"):
        assert marker not in serialized, f"Sensitive marker leaked into assistant snapshot: {marker}"

    # 3. Verify safe schedule, booking, checklist, and budget info IS preserved
    day1 = next(d for d in snapshot["days"] if d["day_number"] == 1)
    assert len(day1["fixed_events"]) >= 1
    meet_ev = next(ev for ev in day1["fixed_events"] if ev["event_id"] == "fe_meet_1")
    assert meet_ev["title"] == "Họp mặt nhóm tại bến xe"
    assert meet_ev["location_name"] == "Bến xe Miền Đông"
    assert "notes" not in meet_ev
    assert snapshot["checklist"][0]["label"] == "Mang áo ấm"
    assert len(snapshot["bookings"]) == 2
    assert snapshot["budget_summary"]["total_budget"] == 6000000.0

    # 4. Original user notes in DB and GET /trips/{trip_id} MUST remain untouched
    trip_detail = client.get(f"/api/v1/trips/{trip_id}", headers=h_owner).json()
    stored_meet = next(ev for ev in trip_detail["fixed_events"] if ev["event_id"] == "fe_meet_1")
    assert MARKER_NOTES in stored_meet["notes"]

    # 5. Assistant HTTP responses & logs MUST NOT leak markers
    with caplog.at_level(logging.DEBUG):
        for q_text in ("Đặt vé xe chưa?", "Đặt phòng chưa?", "Checklist còn thiếu gì?", "Hôm nay đi đâu?"):
            resp = client.post(
                f"/api/v1/trips/{trip_id}/assistant/chat",
                json={"message": q_text},
                headers=h_owner,
            )
            assert resp.status_code == 200, resp.text
            for marker in (MARKER_NOTES, MARKER_BOOKING, MARKER_PAYMENT):
                assert marker not in resp.text

    for marker in (MARKER_NOTES, MARKER_BOOKING, MARKER_PAYMENT):
        assert marker not in caplog.text
