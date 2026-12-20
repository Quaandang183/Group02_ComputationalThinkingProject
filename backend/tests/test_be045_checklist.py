"""BE04.5-01 — Shared Checklist Management HTTP & Persistence Regression Tests."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.database.models import Trip, TripMember


def _register(client, email: str, full_name: str, password: str = "TripWise@2026") -> tuple[str, dict[str, str]]:
    res = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": full_name},
    )
    assert res.status_code == 201, res.text
    body = res.json()
    return body["user"]["user_id"], {"Authorization": f"Bearer {body['access_token']}"}


def _create_trip_with_member(client, db_session, *, with_logistics: bool = False):
    owner_id, h_owner = _register(client, "chk_owner@example.com", "Owner A")
    member_id, h_member = _register(client, "chk_member@example.com", "Member B")
    outsider_id, h_outsider = _register(client, "chk_outsider@example.com", "Outsider C")

    payload = {
        "destination": "Đà Lạt",
        "start_date": "2026-12-20",
        "end_date": "2026-12-22",
        "budget": 5000000,
        "num_people": 2,
    }
    if with_logistics:
        payload["transportation"] = [
            {
                "transport_id": "tr_out_1",
                "direction": "OUTBOUND",
                "transport_mode": "BUS",
                "provider_name": "Phương Trang",
                "departure_location": "TP.HCM",
                "arrival_location": "Đà Lạt",
                "departure_at": "2026-12-20T06:00:00+07:00",
                "arrival_at": "2026-12-20T12:00:00+07:00",
                "booking_status": "NOT_BOOKED",
            }
        ]
    created = client.post("/api/v1/trips", json=payload, headers=h_owner)
    assert created.status_code == 201, created.text
    trip_id = created.json()["trip_id"]

    inv = client.post(f"/api/v1/trips/{trip_id}/invite", json={}, headers=h_owner)
    assert inv.status_code == 200, inv.text
    code = inv.json()["invite_code"]
    joined = client.post(f"/api/v1/trips/join/{code}", json={}, headers=h_member)
    assert joined.status_code == 200, joined.text

    # Seed initial SYSTEM items if trip has none yet
    trip = db_session.get(Trip, trip_id)
    if not trip.checklist_items:
        trip.checklist_items = [
            {"checklist_id": "chk_1", "label": "Mang theo CCCD", "category": "Chuẩn bị", "checked": False, "source": "SYSTEM"},
            {"checklist_id": "chk_2", "label": "Mang áo khoác ấm", "category": "Chuẩn bị", "checked": False, "source": "SYSTEM"},
        ]
        db_session.commit()

    return trip_id, owner_id, h_owner, member_id, h_member, outsider_id, h_outsider


def test_be045_checklist_auth_owner_member_outsider_and_persistence(client, db_session):
    trip_id, _, h_owner, _, h_member, _, h_outsider = _create_trip_with_member(client, db_session)

    # Missing auth -> 401
    assert client.patch(f"/api/v1/trips/{trip_id}/checklist", json={"checklist": []}).status_code == 401

    # Outsider -> 404
    assert client.patch(f"/api/v1/trips/{trip_id}/checklist", json={"checklist": []}, headers=h_outsider).status_code == 404

    detail = client.get(f"/api/v1/trips/{trip_id}", headers=h_owner).json()
    rev1 = detail["revision"]
    items = detail["checklist"]
    assert len(items) == 2

    # Owner checks chk_1 and adds a custom item
    updated_payload = [
        {**items[0], "checked": True},
        items[1],
        {
            "checklist_id": "chk_custom_1001",
            "label": "Mang sạc dự phòng",
            "category": "Tự thêm",
            "checked": False,
            "is_custom": True,
        },
    ]
    r_owner = client.patch(
        f"/api/v1/trips/{trip_id}/checklist",
        json={"checklist": updated_payload, "expected_revision": rev1},
        headers=h_owner,
    )
    assert r_owner.status_code == 200, r_owner.text
    body = r_owner.json()
    assert body["trip_id"] == trip_id
    assert body["revision"] == rev1 + 1
    assert len(body["checklist"]) == 3
    assert body["checklist"][0]["checked"] is True
    assert body["checklist"][2]["source"] == "USER"
    assert body["checklist"][2]["is_custom"] is True

    # No-op update does NOT increment revision
    r_noop = client.patch(
        f"/api/v1/trips/{trip_id}/checklist",
        json={"checklist": body["checklist"], "expected_revision": body["revision"]},
        headers=h_owner,
    )
    assert r_noop.status_code == 200
    assert r_noop.json()["revision"] == body["revision"]

    # Stale expected_revision -> 409
    r_stale = client.patch(
        f"/api/v1/trips/{trip_id}/checklist",
        json={"checklist": body["checklist"], "expected_revision": rev1},
        headers=h_member,
    )
    assert r_stale.status_code == 409
    assert r_stale.json()["error"]["code"] == "CONCURRENT_MODIFICATION"

    # Member toggles custom item and removes it with matching revision
    next_list = [body["checklist"][0], {**body["checklist"][1], "checked": True}]
    r_mem = client.patch(
        f"/api/v1/trips/{trip_id}/checklist",
        json={"checklist": next_list, "expected_revision": body["revision"]},
        headers=h_member,
    )
    assert r_mem.status_code == 200, r_mem.text
    assert r_mem.json()["revision"] == body["revision"] + 1
    assert len(r_mem.json()["checklist"]) == 2
    assert all(i["checked"] is True for i in r_mem.json()["checklist"])

    # Verify DB persistence & Assistant Context reflects updated checklist
    db_session.expire_all()
    trip_db = db_session.get(Trip, trip_id)
    assert len(trip_db.checklist_items) == 2
    assert all(i["checked"] is True for i in trip_db.checklist_items)

    chat = client.post(
        f"/api/v1/trips/{trip_id}/assistant/chat",
        json={"message": "Checklist còn thiếu gì không?"},
        headers=h_member,
    )
    assert chat.status_code == 200, chat.text
    assert "không còn việc chưa xong" in chat.json()["answer"].lower()


def test_be045_checklist_validation_duplicate_spoofing_and_protected_logistics(client, db_session):
    trip_id, _, h_owner, _, h_member, _, _ = _create_trip_with_member(client, db_session, with_logistics=True)
    detail = client.get(f"/api/v1/trips/{trip_id}", headers=h_owner).json()
    logi_items = detail["checklist"]
    assert any(i["checklist_id"].startswith("logi_") for i in logi_items)
    logi_id = logi_items[0]["checklist_id"]

    # 1. Duplicate checklist_id -> 422
    r_dup = client.patch(
        f"/api/v1/trips/{trip_id}/checklist",
        json={"checklist": [logi_items[0], logi_items[0]]},
        headers=h_owner,
    )
    assert r_dup.status_code == 422

    # 2. Invalid payload: non-boolean checked / extra internal metadata -> 422
    r_bad_bool = client.patch(
        f"/api/v1/trips/{trip_id}/checklist",
        json={"checklist": [{**logi_items[0], "checked": "yes"}]},
        headers=h_owner,
    )
    assert r_bad_bool.status_code == 422

    r_extra = client.patch(
        f"/api/v1/trips/{trip_id}/checklist",
        json={"checklist": [{**logi_items[0], "booking_id": "tr_out_1"}]},
        headers=h_owner,
    )
    assert r_extra.status_code == 422

    # 3. Attempt to delete protected LOGISTICS item -> 422
    r_del_logi = client.patch(
        f"/api/v1/trips/{trip_id}/checklist",
        json={"checklist": []},
        headers=h_owner,
    )
    assert r_del_logi.status_code == 422
    assert r_del_logi.json()["error"]["code"] == "PROTECTED_CHECKLIST_ITEM"

    # 4. Attempt to spoof system/logistics ID or source on new item -> 422
    r_spoof_id = client.patch(
        f"/api/v1/trips/{trip_id}/checklist",
        json={"checklist": [*logi_items, {"checklist_id": "logi_fake_1", "label": "Fake", "checked": False}]},
        headers=h_owner,
    )
    assert r_spoof_id.status_code == 422
    assert r_spoof_id.json()["error"]["code"] == "FORBIDDEN_SYSTEM_CHECKLIST_ID"

    r_spoof_src = client.patch(
        f"/api/v1/trips/{trip_id}/checklist",
        json={"checklist": [*logi_items, {"checklist_id": "chk_custom_9", "label": "Fake", "checked": False, "source": "SYSTEM"}]},
        headers=h_owner,
    )
    assert r_spoof_src.status_code == 422
    assert r_spoof_src.json()["error"]["code"] == "FORBIDDEN_SOURCE_SPOOFING"

    # 5. Ticking a LOGISTICS booking checklist item MUST NOT auto-confirm booking_status!
    ticked = [{**i, "checked": True} for i in logi_items]
    r_tick = client.patch(f"/api/v1/trips/{trip_id}/checklist", json={"checklist": ticked}, headers=h_owner)
    assert r_tick.status_code == 200
    after_detail = client.get(f"/api/v1/trips/{trip_id}", headers=h_owner).json()
    assert after_detail["bookings"][0]["booking_status"] == "NOT_BOOKED"
    assert any(i["checklist_id"] == logi_id and i["checked"] is True for i in after_detail["checklist"])

    # 6. Custom item survives logistics update
    with_custom = [
        *after_detail["checklist"],
        {"checklist_id": "chk_custom_keep", "label": "Thuốc say xe", "category": "Tự thêm", "checked": True, "is_custom": True},
    ]
    assert client.patch(f"/api/v1/trips/{trip_id}/checklist", json={"checklist": with_custom}, headers=h_owner).status_code == 200

    # Update logistics booking status -> custom item must remain intact!
    r_book = client.patch(
        f"/api/v1/trips/{trip_id}/bookings/tr_out_1",
        json={"booking_status": "PENDING"},
        headers=h_owner,
    )
    assert r_book.status_code == 200, r_book.text
    assert any(i["checklist_id"] == "chk_custom_keep" and i["checked"] is True for i in r_book.json()["checklist"])

    # 7. Legacy client without expected_revision cannot silently delete another member's custom item
    stale_without_custom = [i for i in r_book.json()["checklist"] if i["checklist_id"] != "chk_custom_keep"]
    r_legacy_mem = client.patch(
        f"/api/v1/trips/{trip_id}/checklist",
        json={"checklist": stale_without_custom},
        headers=h_member,
    )
    assert r_legacy_mem.status_code == 200
    assert any(i["checklist_id"] == "chk_custom_keep" for i in r_legacy_mem.json()["checklist"])


def test_be045_checklist_legacy_string_list_and_completed_trip(client, db_session):
    trip_id, _, h_owner, _, _, _, _ = _create_trip_with_member(client, db_session)
    trip = db_session.get(Trip, trip_id)
    trip.checklist_items = ["Áo mưa", "Giày chống trượt"]
    db_session.commit()

    # Legacy list[str] normalized cleanly and can be ticked
    r1 = client.patch(
        f"/api/v1/trips/{trip_id}/checklist",
        json={
            "checklist": [
                {"checklist_id": "chk_1", "label": "Áo mưa", "category": "Chuẩn bị", "checked": True},
                {"checklist_id": "chk_2", "label": "Giày chống trượt", "category": "Chuẩn bị", "checked": False},
            ]
        },
        headers=h_owner,
    )
    assert r1.status_code == 200, r1.text
    assert r1.json()["checklist"][0]["checked"] is True

    # Completed trip cannot edit checklist -> 409
    trip = db_session.get(Trip, trip_id)
    trip.status = "COMPLETED"
    db_session.commit()
    r_done = client.patch(
        f"/api/v1/trips/{trip_id}/checklist",
        json={"checklist": r1.json()["checklist"]},
        headers=h_owner,
    )
    assert r_done.status_code == 409
