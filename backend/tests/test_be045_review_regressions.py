"""BE04.5-R — Independent Review Regression Tests (R01 - R06).

Covers all findings from independent BE04.5 review:
  - R01: Stale settlement_id reuse after delete + recreate expense (SQLite ID reuse)
  - R02: Sensitive input leak in HTTP 422 RequestValidationError responses
  - R03: Free-text PII/secret redaction in Assistant Context without corrupting business info
  - R04: Mandatory strict boolean `checked` field on PATCH /checklist
  - R05: Re-authentication before email uniqueness check on PUT /auth/me (anti-enumeration)
  - R06: Locked delete_me transaction safety, IntegrityError handling & /api/auth/me parity
"""
from __future__ import annotations

import json
import logging
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.api import auth_routes
from app.database.models import Notification, Trip, TripSettlement, User, UserProfile
from app.modules.planning.assistant_context import build_authorized_trip_snapshot


def _register(client, email: str, full_name: str, password: str = "TripWise@2026") -> tuple[str, dict[str, str]]:
    res = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": full_name},
    )
    assert res.status_code == 201, res.text
    body = res.json()
    return body["user"]["user_id"], {"Authorization": f"Bearer {body['access_token']}"}


def _make_pair_trip(client, prefix: str = "r01"):
    u_a, h_a = _register(client, f"{prefix}_a@example.com", "User A")
    u_b, h_b = _register(client, f"{prefix}_b@example.com", "User B")
    tid = client.post(
        "/api/v1/trips",
        json={
            "destination": "Đà Lạt",
            "start_date": "2026-12-20",
            "end_date": "2026-12-22",
            "budget": 5000000,
            "num_people": 2,
        },
        headers=h_a,
    ).json()["trip_id"]
    inv = client.post(f"/api/v1/trips/{tid}/invite", json={}, headers=h_a).json()["invite_code"]
    assert client.post(f"/api/v1/trips/join/{inv}", json={}, headers=h_b).status_code == 200
    return tid, u_a, h_a, u_b, h_b


# ==============================================================================
# R01: STALE SETTLEMENT ID REUSE + RETRY & ROLLBACK CHECKS
# ==============================================================================

def test_r01_delete_and_recreate_identical_expense_invalidates_old_settlement_id(client, db_session):
    """R01: Deleting an expense and recreating an identical one (even if SQLite reuses expense.id)
    MUST produce a new settlement_id and ledger_version, rejecting the old settlement_id with 409."""
    tid, u_a, h_a, u_b, h_b = _make_pair_trip(client, "r01_reuse")

    # 1. Create E1: A pays 1,000,000 split A/B
    e1 = client.post(
        f"/api/v1/trips/{tid}/expenses",
        json={"title": "Homestay", "amount": 1000000, "split_type": "EQUAL", "participant_ids": [u_a, u_b]},
        headers=h_a,
    ).json()
    eid1 = e1["expense"]["expense_id"]
    stl1 = e1["transfers"][0]["settlement_id"]
    lv1 = e1["ledger_version"]

    # Stability check: repeated GET while ledger unchanged returns exact same settlement_id & ledger_version
    g1 = client.get(f"/api/v1/trips/{tid}/expenses", headers=h_a).json()
    g2 = client.get(f"/api/v1/trips/{tid}/expenses", headers=h_b).json()
    assert g1["transfers"][0]["settlement_id"] == stl1 == g2["transfers"][0]["settlement_id"]
    assert g1["ledger_version"] == lv1 == g2["ledger_version"]

    # 2. Delete E1 and create identical E2 (SQLite reuses expense.id == 1)
    assert client.delete(f"/api/v1/trips/{tid}/expenses/{eid1}", headers=h_a).status_code == 200
    e2 = client.post(
        f"/api/v1/trips/{tid}/expenses",
        json={"title": "Homestay", "amount": 1000000, "split_type": "EQUAL", "participant_ids": [u_a, u_b]},
        headers=h_a,
    ).json()
    eid2 = e2["expense"]["expense_id"]
    stl2 = e2["transfers"][0]["settlement_id"]
    lv2 = e2["ledger_version"]

    assert eid2 == eid1  # Confirms SQLite reused the integer PK!
    assert stl2 != stl1, "Stale settlement_id was reused after delete + recreate!"
    assert lv2 != lv1, "ledger_version did not change after delete + recreate!"

    # 3. Old settlement_id rejected with 409 STALE_SETTLEMENT (both without & with expected_ledger_version)
    r_stale_no_lv = client.patch(
        f"/api/v1/trips/{tid}/settlements/{stl1}",
        json={"is_settled": True, "amount": 500000, "from_user_id": u_b, "to_user_id": u_a},
        headers=h_a,
    )
    assert r_stale_no_lv.status_code == 409
    assert r_stale_no_lv.json()["error"]["code"] == "STALE_SETTLEMENT"

    r_stale_with_lv = client.patch(
        f"/api/v1/trips/{tid}/settlements/{stl1}",
        json={
            "is_settled": True,
            "amount": 500000,
            "from_user_id": u_b,
            "to_user_id": u_a,
            "expected_ledger_version": lv1,
        },
        headers=h_a,
    )
    assert r_stale_with_lv.status_code == 409
    assert r_stale_with_lv.json()["error"]["code"] == "STALE_SETTLEMENT"

    # Also test valid stl2 with stale expected_ledger_version=lv1 -> 409 STALE_SETTLEMENT
    r_stale_lv_only = client.patch(
        f"/api/v1/trips/{tid}/settlements/{stl2}",
        json={"is_settled": True, "amount": 500000, "expected_ledger_version": lv1},
        headers=h_a,
    )
    assert r_stale_lv_only.status_code == 409
    assert r_stale_lv_only.json()["error"]["code"] == "STALE_SETTLEMENT"

    # 4. Confirming current stl2 succeeds, total_expenses unchanged, sum(balances)==0
    r_ok = client.patch(
        f"/api/v1/trips/{tid}/settlements/{stl2}",
        json={"is_settled": True, "amount": 500000, "expected_ledger_version": lv2},
        headers=h_a,
    )
    assert r_ok.status_code == 200, r_ok.text
    body = r_ok.json()
    assert body["already_settled"] is False
    assert body["total_expenses"] == 1000000.0
    assert sum((Decimal(str(b["net_amount"])) for b in body["balances"]), Decimal(0)) == Decimal(0)
    assert all(b["net_amount"] == 0.0 for b in body["balances"])

    # 5. Retry checks: right creditor + right amount -> 200 idempotent; wrong amount -> 422; wrong user -> 403
    r_retry_ok = client.patch(
        f"/api/v1/trips/{tid}/settlements/{stl2}",
        json={"is_settled": True, "amount": 500000, "expected_ledger_version": lv2},
        headers=h_a,
    )
    assert r_retry_ok.status_code == 200 and r_retry_ok.json()["already_settled"] is True

    r_retry_wrong_amt = client.patch(
        f"/api/v1/trips/{tid}/settlements/{stl2}",
        json={"is_settled": True, "amount": 499000},
        headers=h_a,
    )
    assert r_retry_wrong_amt.status_code == 422

    r_retry_wrong_user = client.patch(
        f"/api/v1/trips/{tid}/settlements/{stl2}",
        json={"is_settled": True, "amount": 500000},
        headers=h_b,
    )
    assert r_retry_wrong_user.status_code == 403
    assert db_session.query(TripSettlement).filter(TripSettlement.trip_id == tid).count() == 1


def test_r01_settlement_rollback_on_database_commit_failure(client, db_session, monkeypatch):
    tid, u_a, h_a, u_b, _ = _make_pair_trip(client, "r01_rb")
    e1 = client.post(
        f"/api/v1/trips/{tid}/expenses",
        json={"title": "Dinner", "amount": 400000, "split_type": "EQUAL", "participant_ids": [u_a, u_b]},
        headers=h_a,
    ).json()
    stl_id = e1["transfers"][0]["settlement_id"]

    def fail_commit(self):
        raise OperationalError("COMMIT", {}, Exception("simulated settlement commit failure"))

    monkeypatch.setattr(Session, "commit", fail_commit)
    r = client.patch(
        f"/api/v1/trips/{tid}/settlements/{stl_id}",
        json={"is_settled": True, "amount": 200000},
        headers=h_a,
    )
    assert r.status_code == 500
    monkeypatch.undo()
    db_session.expire_all()
    assert db_session.query(TripSettlement).filter(TripSettlement.trip_id == tid).count() == 0


# ==============================================================================
# R02: SENSITIVE VALIDATION ERROR RESPONSE SANITIZATION
# ==============================================================================

def test_r02_validation_422_never_leaks_sensitive_inputs_across_auth_and_nested_endpoints(client, caplog):
    _, headers = _register(client, "r02_user@example.com", "R02 User", "ValidPass@2026")
    tid = client.post(
        "/api/v1/trips",
        json={"destination": "Đà Lạt", "start_date": "2026-12-20", "end_date": "2026-12-21", "budget": 3000000},
        headers=headers,
    ).json()["trip_id"]

    pw_marker = "SECRET_PW_MARKER_R02_" + "Z" * 130
    nested_marker = "SECRET_NESTED_MARKER_R02_" + "Q" * 100

    with caplog.at_level(logging.DEBUG):
        responses = [
            client.post("/api/v1/auth/login", json={"email": "r02_user@example.com", "password": pw_marker}),
            client.post("/api/v1/auth/register", json={"email": "new_r02@example.com", "password": pw_marker}),
            client.put("/api/v1/auth/me", json={"current_password": pw_marker, "email": "changed_r02@example.com"}, headers=headers),
            client.request("DELETE", "/api/v1/auth/me", json={"password": pw_marker}, headers=headers),
            client.put("/api/v1/auth/me", json={"preferences": {"travel_styles": [nested_marker]}}, headers=headers),
            client.patch(
                f"/api/v1/trips/{tid}/checklist",
                json={"checklist": [{"checklist_id": "chk_custom_1", "label": "Item", "checked": nested_marker}]},
                headers=headers,
            ),
        ]

    for resp in responses:
        assert resp.status_code == 422, resp.text
        body = resp.json()
        assert body["error"]["code"] == "VALIDATION_ERROR"
        assert isinstance(body["detail"], list) and len(body["detail"]) >= 1
        assert isinstance(body["error"]["details"], list) and len(body["error"]["details"]) >= 1
        # Allowlist check: no 'input' or 'ctx' keys leaked in detail entries
        for entry in body["detail"]:
            assert set(entry.keys()) == {"loc", "msg", "type"}
        for marker in (pw_marker, nested_marker):
            assert marker not in resp.text
            assert marker not in json.dumps(body, ensure_ascii=False)
            assert marker not in json.dumps(body["error"]["details"], ensure_ascii=False)

    for marker in (pw_marker, nested_marker):
        assert marker not in caplog.text


# ==============================================================================
# R03: ASSISTANT FREE-TEXT PRIVACY REDACTION
# ==============================================================================

def test_r03_assistant_context_redacts_free_text_pii_and_preserves_safe_business_data(client, db_session, caplog):
    u_a, h_a = _register(client, "r03_owner@example.com", "Lan Anh")
    tid = client.post(
        "/api/v1/trips",
        json={
            "destination": "Đà Lạt",
            "start_date": "2026-12-20",
            "end_date": "2026-12-22",
            "budget": 6000000,
            "num_people": 4,
            "fixed_events": [
                {
                    "event_id": "fe_r03",
                    "event_type": "MEETING",
                    "title": "Đón xe lúc 08:30 liên hệ 0912345678 hoặc booking code: PNR998877",
                    "start_at": "2026-12-20T08:30:00+07:00",
                    "end_at": "2026-12-20T09:30:00+07:00",
                    "location_name": "Bến xe cách trung tâm 5.2 km",
                    "notes": "PRIVATE_NOTES_R03",
                }
            ],
        },
        headers=h_a,
    ).json()["trip_id"]

    # Add checklist items containing CCCD, email, phone, and JWT token + safe items
    r_chk = client.patch(
        f"/api/v1/trips/{tid}/checklist",
        json={
            "checklist": [
                {
                    "checklist_id": "chk_custom_cccd",
                    "label": "Mang CCCD số 000000000000",
                    "category": "Tự thêm",
                    "checked": False,
                    "is_custom": True,
                },
                {
                    "checklist_id": "chk_custom_pii",
                    "label": "Gửi vé qua secret_r03@example.com và gọi +84 987 654 321 (token: eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyMSJ9.abc1234567890)",
                    "category": "Tự thêm",
                    "checked": False,
                    "is_custom": True,
                },
                {
                    "checklist_id": "chk_custom_safe",
                    "label": "Chuẩn bị 1.500.000 VND tiền mặt cho 4 người đi ngày 2026-12-20 lúc 08:30",
                    "category": "Tự thêm",
                    "checked": False,
                    "is_custom": True,
                },
            ]
        },
        headers=h_a,
    )
    assert r_chk.status_code == 200, r_chk.text

    db_session.add(
        Notification(
            trip_id=tid,
            user_id=u_a,
            type="WEATHER",
            title="Cảnh báo mưa",
            message="Ngày 2026-12-20 mưa lớn, liên hệ 0988777666 hoặc backup_r03@example.com.",
            action_payload={"trip_id": tid, "resolved": False},
        )
    )
    db_session.commit()

    # 1. Snapshot redacts ALL PII/secret markers while preserving exact safe example & business fields
    snap = build_authorized_trip_snapshot(db_session, trip_id=tid, user_id=u_a)
    assert snap is not None
    serialized = json.dumps(snap, ensure_ascii=False)

    for leaked in (
        "000000000000",
        "secret_r03@example.com",
        "backup_r03@example.com",
        "0912345678",
        "987 654 321",
        "0988777666",
        "PNR998877",
        "eyJhbGciOiJIUzI1NiJ9",
        "PRIVATE_NOTES_R03",
    ):
        assert leaked not in serialized, f"PII/secret leaked in assistant snapshot: {leaked}"

    cccd_row = next(c for c in snap["checklist"] if c["checklist_id"] == "chk_custom_cccd")
    assert cccd_row["label"] == "Mang CCCD số [REDACTED]"

    safe_row = next(c for c in snap["checklist"] if c["checklist_id"] == "chk_custom_safe")
    assert "1.500.000 VND" in safe_row["label"]
    assert "2026-12-20" in safe_row["label"]
    assert "08:30" in safe_row["label"]
    assert "4 người" in safe_row["label"]

    day1 = next(d for d in snap["days"] if d["day_number"] == 1)
    assert "08:30" in day1["fixed_events"][0]["title"]
    assert "5.2 km" in day1["fixed_events"][0]["location_name"]

    # 2. Assistant HTTP chat response and logs must NOT leak any PII markers
    with caplog.at_level(logging.DEBUG):
        chat_chk = client.post(
            f"/api/v1/trips/{tid}/assistant/chat",
            json={"message": "Checklist còn thiếu gì?"},
            headers=h_a,
        )
        chat_ntf = client.post(
            f"/api/v1/trips/{tid}/assistant/chat",
            json={"message": "Có cảnh báo thời tiết không?"},
            headers=h_a,
        )
    assert chat_chk.status_code == 200 and chat_ntf.status_code == 200
    assert "Mang CCCD số [REDACTED]" in chat_chk.json()["answer"]
    for text_blob in (chat_chk.text, chat_ntf.text, caplog.text):
        for leaked in ("000000000000", "secret_r03@example.com", "backup_r03@example.com", "0988777666", "eyJhbGciOiJIUzI1NiJ9"):
            assert leaked not in text_blob

    # 3. Original DB & normal Trip API keep original checklist text unmodified
    trip_detail = client.get(f"/api/v1/trips/{tid}", headers=h_a).json()
    orig_cccd = next(c for c in trip_detail["checklist"] if c["checklist_id"] == "chk_custom_cccd")
    assert orig_cccd["label"] == "Mang CCCD số 000000000000"


# ==============================================================================
# R04: CHECKLIST MISSING / NON-BOOLEAN CHECKED FIELD
# ==============================================================================

@pytest.mark.parametrize(
    "bad_item",
    [
        {"checklist_id": "chk_custom_r04", "label": "Áo khoác", "is_custom": True},  # missing checked
        {"checklist_id": "chk_custom_r04", "label": "Áo khoác", "checked": None, "is_custom": True},
        {"checklist_id": "chk_custom_r04", "label": "Áo khoác", "checked": "false", "is_custom": True},
        {"checklist_id": "chk_custom_r04", "label": "Áo khoác", "checked": 0, "is_custom": True},
    ],
)
def test_r04_checklist_requires_strict_boolean_checked_and_preserves_state_on_422(client, db_session, bad_item):
    _, h_a = _register(client, "r04_owner@example.com", "R04 Owner")
    tid = client.post(
        "/api/v1/trips",
        json={"destination": "Đà Lạt", "start_date": "2026-12-20", "end_date": "2026-12-21", "budget": 3000000},
        headers=h_a,
    ).json()["trip_id"]

    # Set initial checked=True
    r_init = client.patch(
        f"/api/v1/trips/{tid}/checklist",
        json={"checklist": [{"checklist_id": "chk_custom_r04", "label": "Áo khoác", "checked": True, "is_custom": True}]},
        headers=h_a,
    )
    assert r_init.status_code == 200
    rev_before = r_init.json()["revision"]

    # Invalid checked -> 422, DB checked stays True and revision unchanged!
    r_bad = client.patch(f"/api/v1/trips/{tid}/checklist", json={"checklist": [bad_item]}, headers=h_a)
    assert r_bad.status_code == 422

    detail = client.get(f"/api/v1/trips/{tid}", headers=h_a).json()
    assert detail["revision"] == rev_before
    assert detail["checklist"][0]["checked"] is True

    # Valid checked=False -> 200, then checked=True -> 200
    r_false = client.patch(
        f"/api/v1/trips/{tid}/checklist",
        json={"checklist": [{"checklist_id": "chk_custom_r04", "label": "Áo khoác", "checked": False, "is_custom": True}]},
        headers=h_a,
    )
    assert r_false.status_code == 200 and r_false.json()["checklist"][0]["checked"] is False

    r_true = client.patch(
        f"/api/v1/trips/{tid}/checklist",
        json={"checklist": [{"checklist_id": "chk_custom_r04", "label": "Áo khoác", "checked": True, "is_custom": True}]},
        headers=h_a,
    )
    assert r_true.status_code == 200 and r_true.json()["checklist"][0]["checked"] is True


# ==============================================================================
# R05: EMAIL CHANGE RE-AUTHENTICATION ORDER (ANTI-ENUMERATION)
# ==============================================================================

def test_r05_email_change_reauth_runs_before_uniqueness_check(client, db_session):
    uid_a, h_a = _register(client, "r05_a@example.com", "User A", "PassA@2026")
    _register(client, "r05_taken@example.com", "User B", "PassB@2026")

    # 1. Missing current_password: taken email vs unused email -> IDENTICAL 403 REAUTH_REQUIRED!
    r_miss_taken = client.put("/api/v1/auth/me", json={"email": "r05_taken@example.com"}, headers=h_a)
    r_miss_unused = client.put("/api/v1/auth/me", json={"email": "r05_unused@example.com"}, headers=h_a)
    assert r_miss_taken.status_code == 403
    assert r_miss_unused.status_code == 403
    assert r_miss_taken.json()["error"]["code"] == "REAUTH_REQUIRED"
    assert r_miss_unused.json()["error"]["code"] == "REAUTH_REQUIRED"

    # 2. Wrong current_password: taken email vs unused email -> IDENTICAL 403 INVALID_PASSWORD!
    r_bad_taken = client.put(
        "/api/v1/auth/me",
        json={"email": "r05_taken@example.com", "current_password": "WrongPassword!"},
        headers=h_a,
    )
    r_bad_unused = client.put(
        "/api/v1/auth/me",
        json={"email": "r05_unused@example.com", "current_password": "WrongPassword!"},
        headers=h_a,
    )
    assert r_bad_taken.status_code == 403
    assert r_bad_unused.status_code == 403
    assert r_bad_taken.json()["error"]["code"] == "INVALID_PASSWORD"
    assert r_bad_unused.json()["error"]["code"] == "INVALID_PASSWORD"

    # 3. Valid current_password + taken email -> 409 EMAIL_ALREADY_EXISTS and rolls back full_name!
    r_dup_auth = client.put(
        "/api/v1/auth/me",
        json={"full_name": "Rollback Name", "email": "r05_taken@example.com", "current_password": "PassA@2026"},
        headers=h_a,
    )
    assert r_dup_auth.status_code == 409
    assert r_dup_auth.json()["error"]["code"] == "EMAIL_ALREADY_EXISTS"
    db_session.expire_all()
    assert db_session.get(User, uid_a).full_name == "User A"

    # 4. Same unchanged email without current_password -> 200 OK
    r_same = client.put("/api/v1/auth/me", json={"email": "r05_a@example.com", "bio": "Updated bio"}, headers=h_a)
    assert r_same.status_code == 200 and r_same.json()["bio"] == "Updated bio"

    # 5. Valid current_password + unused email -> 200 OK
    r_ok = client.put(
        "/api/v1/auth/me",
        json={"email": "r05_new@example.com", "current_password": "PassA@2026"},
        headers=h_a,
    )
    assert r_ok.status_code == 200 and r_ok.json()["email"] == "r05_new@example.com"


# ==============================================================================
# R06: DELETE ACCOUNT LOCKING, CONCURRENCY, INTEGRITY ERROR & LEGACY /api/auth/me
# ==============================================================================

def test_r06_delete_account_locks_user_handles_concurrent_blocker_and_integrity_error(client, db_session, monkeypatch):
    uid1, h1 = _register(client, "r06_lock@example.com", "Lock User", "LockPass@2026")
    lock_calls: list[str] = []
    real_lock = auth_routes._lock_user_for_delete

    def tracked_lock_with_concurrent_trip(db: Session, user_id: str):
        lock_calls.append(user_id)
        # Simulate a concurrent transaction committing a new Trip owned by user_id right before lock acquisition
        db.add(
            Trip(
                id="concurrent-trip-r06",
                owner_id=user_id,
                title="Concurrent Trip",
                destination_city="Đà Lạt",
                total_budget=1000000,
                status="DRAFT",
                invite_code="CONCR06A",
            )
        )
        db.flush()
        return real_lock(db, user_id)

    monkeypatch.setattr(auth_routes, "_lock_user_for_delete", tracked_lock_with_concurrent_trip)
    r_conc = client.request("DELETE", "/api/v1/auth/me", json={"password": "LockPass@2026"}, headers=h1)
    assert r_conc.status_code == 409
    assert r_conc.json()["error"]["code"] == "ACCOUNT_HAS_ACTIVE_DATA"
    assert lock_calls == [uid1]
    monkeypatch.undo()

    # IntegrityError during delete commit -> rolls back and returns 409 without deleting user/profile
    uid2, h2 = _register(client, "r06_int@example.com", "Integrity User", "IntPass@2026")

    def fail_integrity(self):
        raise IntegrityError("DELETE", {}, Exception("FK restrict violation"))

    monkeypatch.setattr(Session, "commit", fail_integrity)
    r_int = client.request("DELETE", "/api/v1/auth/me", json={"password": "IntPass@2026"}, headers=h2)
    assert r_int.status_code == 409
    assert r_int.json()["error"]["code"] == "ACCOUNT_HAS_ACTIVE_DATA"
    monkeypatch.undo()
    db_session.expire_all()
    assert db_session.get(User, uid2) is not None
    assert db_session.query(UserProfile).filter(UserProfile.user_id == uid2).count() == 1

    # Verify legacy /api/auth/me DELETE endpoint parity and token invalidation
    uid3, h3 = _register(client, "r06_legacy@example.com", "Legacy Auth User", "LegPass@2026")
    r_leg = client.request("DELETE", "/api/auth/me", json={"password": "LegPass@2026"}, headers=h3)
    assert r_leg.status_code == 200 and r_leg.json() == {"deleted": True}
    assert client.get("/api/auth/me", headers=h3).status_code == 401
    assert client.get("/api/v1/auth/me", headers=h3).status_code == 401
    assert db_session.get(User, uid3) is None
