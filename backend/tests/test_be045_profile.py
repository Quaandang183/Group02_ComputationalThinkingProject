"""BE04.5-02 (Update Profile) & BE04.5-03 (Safe Delete Account) Regression Tests."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.database.models import (
    Expense,
    Notification,
    Place,
    Trip,
    TripMember,
    TripSettlement,
    User,
    UserFavorite,
    UserProfile,
)


def _register(client, email: str, full_name: str = "Nguyen Van A", password: str = "TripWise@2026") -> tuple[str, str, dict[str, str]]:
    res = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": full_name},
    )
    assert res.status_code == 201, res.text
    body = res.json()
    tok = body["access_token"]
    return body["user"]["user_id"], tok, {"Authorization": f"Bearer {tok}"}


# ==============================================================================
# BE045-02: UPDATE USER PROFILE (PUT /api/v1/auth/me)
# ==============================================================================

def test_be045_profile_partial_update_preserve_preferences_and_persist_after_relogin(client, db_session):
    uid, _, headers = _register(client, "prof_a@example.com", "Nguyen Van A", "Secret@2026")

    # Initial update with bio, default FE avatar, and preferences
    r1 = client.put(
        "/api/v1/auth/me",
        json={
            "full_name": "Nguyễn Văn An",
            "email": "prof_a@example.com",  # unchanged email allowed without current_password
            "bio": "Thích du lịch khám phá Đà Lạt",
            "avatar_url": "../../images/avatars/avatar.png",
            "preferences": {
                "travel_styles": ["Chill", "Khám phá"],
                "language": "vi-VN",
                "currency": "VND",
            },
        },
        headers=headers,
    )
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["user_id"] == uid
    assert b1["full_name"] == "Nguyễn Văn An"
    assert b1["bio"] == "Thích du lịch khám phá Đà Lạt"
    assert b1["avatar_url"] == "../../images/avatars/avatar.png"
    assert b1["preferences"]["travel_styles"] == ["Chill", "Khám phá"]
    assert b1["preferences"]["language"] == "vi-VN"
    assert b1["preferences"]["currency"] == "VND"
    assert "hashed_password" not in b1 and "password" not in b1

    # Partial update: only currency & full_name -> preserves bio, avatar_url, travel_styles, language
    r2 = client.put(
        "/api/v1/auth/me",
        json={
            "full_name": "Nguyễn Văn An Pro",
            "preferences": {"currency": "USD"},
        },
        headers=headers,
    )
    assert r2.status_code == 200, r2.text
    b2 = r2.json()
    assert b2["full_name"] == "Nguyễn Văn An Pro"
    assert b2["bio"] == "Thích du lịch khám phá Đà Lạt"
    assert b2["avatar_url"] == "../../images/avatars/avatar.png"
    assert b2["preferences"]["travel_styles"] == ["Chill", "Khám phá"]
    assert b2["preferences"]["language"] == "vi-VN"
    assert b2["preferences"]["currency"] == "USD"

    # Re-login and GET /api/v1/auth/me -> data persists completely
    login_res = client.post("/api/v1/auth/login", json={"email": "prof_a@example.com", "password": "Secret@2026"})
    assert login_res.status_code == 200
    h2 = {"Authorization": f"Bearer {login_res.json()['access_token']}"}
    me_res = client.get("/api/v1/auth/me", headers=h2)
    assert me_res.status_code == 200
    me_body = me_res.json()
    assert me_body["full_name"] == "Nguyễn Văn An Pro"
    assert me_body["bio"] == "Thích du lịch khám phá Đà Lạt"
    assert me_body["preferences"]["travel_styles"] == ["Chill", "Khám phá"]
    assert me_body["preferences"]["currency"] == "USD"


def test_be045_profile_creates_missing_user_profile_and_does_not_convert_trip_budget(client, db_session):
    uid, _, headers = _register(client, "prof_noprof@example.com", "No Profile User")
    # Simulate legacy user missing UserProfile row
    db_session.query(UserProfile).filter(UserProfile.user_id == uid).delete()
    db_session.commit()

    trip_res = client.post(
        "/api/v1/trips",
        json={"destination": "Đà Lạt", "start_date": "2026-12-20", "end_date": "2026-12-21", "budget": 4000000},
        headers=headers,
    )
    assert trip_res.status_code == 201
    trip_id = trip_res.json()["trip_id"]

    r = client.put(
        "/api/v1/auth/me",
        json={"bio": "Created lazily", "preferences": {"currency": "USD", "language": "en-US"}},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["bio"] == "Created lazily"

    # Trip budget stays 4,000,000 VND untouched
    trip_after = client.get(f"/api/v1/trips/{trip_id}", headers=headers).json()
    assert trip_after["budget_summary"]["total_budget"] == 4000000.0


def test_be045_profile_email_conflict_reauth_validation_and_mass_assignment(client, db_session):
    uid_a, _, h_a = _register(client, "email_a@example.com", "User A", "PassA@2026")
    _register(client, "email_b@example.com", "User B", "PassB@2026")

    # 1. Unauthenticated -> 401
    assert client.put("/api/v1/auth/me", json={"full_name": "Anon"}).status_code == 401

    # 2. Email conflict -> 409 AND rollback full_name change too!
    r_dup = client.put(
        "/api/v1/auth/me",
        json={"full_name": "Should Rollback", "email": "EMAIL_B@example.com", "current_password": "PassA@2026"},
        headers=h_a,
    )
    assert r_dup.status_code == 409
    assert r_dup.json()["error"]["code"] == "EMAIL_ALREADY_EXISTS"
    db_session.expire_all()
    user_a = db_session.get(User, uid_a)
    assert user_a.full_name == "User A"
    assert user_a.email == "email_a@example.com"

    # 3. Changing email without current_password -> 403 REAUTH_REQUIRED
    r_no_pw = client.put(
        "/api/v1/auth/me",
        json={"email": "new_a@example.com"},
        headers=h_a,
    )
    assert r_no_pw.status_code == 403
    assert r_no_pw.json()["error"]["code"] == "REAUTH_REQUIRED"

    # 4. Changing email with wrong password -> 403
    r_bad_pw = client.put(
        "/api/v1/auth/me",
        json={"email": "new_a@example.com", "current_password": "WrongPassword!"},
        headers=h_a,
    )
    assert r_bad_pw.status_code == 403

    # 5. Changing email with valid current_password -> 200
    r_ok_email = client.put(
        "/api/v1/auth/me",
        json={"email": "NEW_A@example.com", "current_password": "PassA@2026"},
        headers=h_a,
    )
    assert r_ok_email.status_code == 200
    assert r_ok_email.json()["email"] == "new_a@example.com"

    # 6. Invalid email -> 422
    assert client.put("/api/v1/auth/me", json={"email": "not-an-email"}, headers=h_a).status_code == 422

    # 7. Dangerous / invalid avatar URLs -> 422
    for bad_avatar in (
        "javascript:alert(1)",
        "JAVASCRIPT:void(0)",
        "data:image/svg+xml,<svg/>",
        "../../../etc/passwd",
        "file:///etc/passwd",
        "https://evil.com/<script>",
    ):
        r_av = client.put("/api/v1/auth/me", json={"avatar_url": bad_avatar}, headers=h_a)
        assert r_av.status_code == 422, f"Expected 422 for {bad_avatar}, got {r_av.status_code}"

    # 8. Mass assignment prevention -> 422
    for forbidden in (
        {"user_id": "other-user"},
        {"id": "other-user"},
        {"role": "ADMIN"},
        {"hashed_password": "hacked"},
        {"password": "NewPassword123!"},
        {"created_at": "2020-01-01T00:00:00Z"},
    ):
        r_ma = client.put("/api/v1/auth/me", json=forbidden, headers=h_a)
        assert r_ma.status_code == 422, f"Mass assignment not blocked for {forbidden}"


# ==============================================================================
# BE045-03: DELETE ACCOUNT SAFETY (DELETE /api/v1/auth/me)
# ==============================================================================

def test_be045_delete_account_password_checks_and_success_invalidates_token(client, db_session):
    uid, _, headers = _register(client, "del_clean@example.com", "Clean User", "DeleteMe@2026")

    # Add personal data (favorite & notification) that SHOULD be cleaned up safely
    db_session.add(Place(id="pl_fav_1", name="Hồ Xuân Hương", city="Đà Lạt", verification_status="verified"))
    db_session.flush()
    db_session.add(UserFavorite(user_id=uid, place_id="pl_fav_1"))
    db_session.add(Notification(user_id=uid, trip_id=None, type="SYSTEM", title="Hi", message="Personal notice"))
    db_session.commit()

    # Missing auth -> 401
    assert client.request("DELETE", "/api/v1/auth/me", json={"password": "DeleteMe@2026"}).status_code == 401

    # Missing password -> 422
    r_missing = client.request("DELETE", "/api/v1/auth/me", json={"reason": "user_requested"}, headers=headers)
    assert r_missing.status_code == 422
    assert r_missing.json()["error"]["code"] == "PASSWORD_REQUIRED"

    # Wrong password -> 403
    r_wrong = client.request(
        "DELETE",
        "/api/v1/auth/me",
        json={"reason": "user_requested", "password": "WrongPassword!"},
        headers=headers,
    )
    assert r_wrong.status_code == 403
    assert r_wrong.json()["error"]["code"] == "INVALID_PASSWORD"

    # Correct password -> 200 {"deleted": true}
    r_ok = client.request(
        "DELETE",
        "/api/v1/auth/me",
        json={"reason": "user_requested", "password": "DeleteMe@2026"},
        headers=headers,
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json() == {"deleted": True}

    # Verify DB rows cleaned up and Place preserved
    db_session.expire_all()
    assert db_session.get(User, uid) is None
    assert db_session.query(UserProfile).filter(UserProfile.user_id == uid).count() == 0
    assert db_session.query(UserFavorite).filter(UserFavorite.user_id == uid).count() == 0
    assert db_session.query(Notification).filter(Notification.user_id == uid).count() == 0
    assert db_session.get(Place, "pl_fav_1") is not None

    # Old token MUST return 401 and MUST NOT auto-recreate user
    r_after = client.get("/api/v1/auth/me", headers=headers)
    assert r_after.status_code == 401
    assert db_session.get(User, uid) is None


def test_be045_delete_account_oauth_user_cannot_bypass_reauth(client, db_session):
    uid, _, headers = _register(client, "oauth_user@example.com", "OAuth User", "TempPass@2026")
    user = db_session.get(User, uid)
    user.hashed_password = "oauth:google:no-local-password"
    db_session.commit()

    r = client.request(
        "DELETE",
        "/api/v1/auth/me",
        json={"reason": "user_requested", "password": ""},
        headers=headers,
    )
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "OAUTH_REAUTH_UNSUPPORTED"
    assert db_session.get(User, uid) is not None


def test_be045_delete_account_blocked_by_trips_membership_expenses_settlements(client, db_session):
    owner_id, _, h_owner = _register(client, "blk_owner@example.com", "Trip Owner", "Owner@2026")
    mem_id, _, h_mem = _register(client, "blk_member@example.com", "Trip Member", "Member@2026")

    trip_res = client.post(
        "/api/v1/trips",
        json={"destination": "Đà Lạt", "start_date": "2026-12-20", "end_date": "2026-12-21", "budget": 5000000},
        headers=h_owner,
    )
    assert trip_res.status_code == 201
    trip_id = trip_res.json()["trip_id"]
    inv = client.post(f"/api/v1/trips/{trip_id}/invite", json={}, headers=h_owner).json()["invite_code"]
    assert client.post(f"/api/v1/trips/join/{inv}", json={}, headers=h_mem).status_code == 200

    # 1. Owner with owned trip -> 409, trip NOT cascaded!
    r_owner = client.request("DELETE", "/api/v1/auth/me", json={"password": "Owner@2026"}, headers=h_owner)
    assert r_owner.status_code == 409
    assert r_owner.json()["error"]["code"] == "ACCOUNT_HAS_ACTIVE_DATA"
    assert db_session.get(Trip, trip_id) is not None

    # 2. Member in group trip -> 409
    r_mem = client.request("DELETE", "/api/v1/auth/me", json={"password": "Member@2026"}, headers=h_mem)
    assert r_mem.status_code == 409
    assert db_session.query(TripMember).filter(TripMember.trip_id == trip_id, TripMember.user_id == mem_id).count() == 1

    # 3. Expense & Settlement also block deletion even if membership were removed
    exp_res = client.post(
        f"/api/v1/trips/{trip_id}/expenses",
        json={"title": "Bữa tối", "amount": 400000, "split_type": "EQUAL", "participant_ids": [owner_id, mem_id]},
        headers=h_owner,
    )
    assert exp_res.status_code == 201
    stl_id = exp_res.json()["transfers"][0]["settlement_id"]
    assert client.patch(
        f"/api/v1/trips/{trip_id}/settlements/{stl_id}",
        json={"is_settled": True, "amount": 200000, "from_user_id": mem_id, "to_user_id": owner_id},
        headers=h_owner,
    ).status_code == 200

    # Remove TripMember row only -> expenses/splits/settlements MUST still block deletion!
    db_session.query(TripMember).filter(TripMember.trip_id == trip_id, TripMember.user_id == mem_id).delete()
    db_session.commit()

    r_mem2 = client.request("DELETE", "/api/v1/auth/me", json={"password": "Member@2026"}, headers=h_mem)
    assert r_mem2.status_code == 409
    assert r_mem2.json()["error"]["code"] == "ACCOUNT_HAS_ACTIVE_DATA"
    assert db_session.query(Expense).filter(Expense.trip_id == trip_id).count() == 1
    assert db_session.query(TripSettlement).filter(TripSettlement.trip_id == trip_id).count() == 1


def test_be045_delete_account_rollback_on_db_error(client, db_session, monkeypatch):
    uid, _, headers = _register(client, "del_err@example.com", "Error User", "Rollback@2026")

    def fail_commit(self):
        raise OperationalError("COMMIT", {}, Exception("simulated commit failure"))

    monkeypatch.setattr(Session, "commit", fail_commit)
    r = client.request("DELETE", "/api/v1/auth/me", json={"password": "Rollback@2026"}, headers=headers)
    assert r.status_code == 500

    monkeypatch.undo()
    db_session.expire_all()
    assert db_session.get(User, uid) is not None
    assert db_session.query(UserProfile).filter(UserProfile.user_id == uid).count() == 1
