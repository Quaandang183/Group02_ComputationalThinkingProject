"""Deterministic regression tests for BUG-02 (change password), BUG-03 (forgot/OTP/reset password),
session invalidation (`token_version`), Google-only accounts, concurrency, and secret-free responses.

Strictly offline: uses isolated in-memory SQLite and monkeypatched email delivery (zero real SMTP).
"""
from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import main as app_main
from app.api import auth_routes
from app.core.config import settings
from app.core.security import create_access_token, get_password_hash
from app.database.connection import Base, get_db
from app.database.models import PasswordResetChallenge, User
from app.utils.email_service import EmailDeliveryError


@pytest.fixture()
def isolated_env(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app_main.app.dependency_overrides[get_db] = override_get_db
    auth_routes._RESET_IP_BUCKETS.clear()

    # Configure fake SMTP settings in-memory (NEVER connects to real SMTP)
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.test.local")
    monkeypatch.setattr(settings, "SMTP_PORT", 587)
    monkeypatch.setattr(settings, "SMTP_USERNAME", "mailer@test.local")
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "fake-test-smtp-pass")
    monkeypatch.setattr(settings, "SMTP_FROM_EMAIL", "noreply@test.local")
    monkeypatch.setattr(settings, "SMTP_USE_TLS", True)
    monkeypatch.setattr(settings, "PASSWORD_RESET_OTP_TTL_SECONDS", 300)
    monkeypatch.setattr(settings, "PASSWORD_RESET_RESEND_COOLDOWN_SECONDS", 60)
    monkeypatch.setattr(settings, "PASSWORD_RESET_MAX_ATTEMPTS", 5)
    monkeypatch.setattr(settings, "PASSWORD_RESET_TOKEN_TTL_SECONDS", 600)

    sent_emails: list[dict] = []

    def fake_send_otp(to_email: str, otp: str, expires_minutes: int = 5) -> None:
        sent_emails.append({"to": to_email, "otp": otp, "expires_minutes": expires_minutes})

    monkeypatch.setattr(auth_routes, "send_password_reset_otp_email", fake_send_otp)

    try:
        with TestClient(app_main.app) as client:
            yield client, TestingSession, sent_emails
    finally:
        app_main.app.dependency_overrides.pop(get_db, None)
        auth_routes._RESET_IP_BUCKETS.clear()
        engine.dispose()


def _register_and_login(client: TestClient, email: str = "user@example.com", password: str = "Password123!"):
    reg = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": "TripWise Tester"},
    )
    assert reg.status_code == 201, reg.text
    token = reg.json()["access_token"]
    user_id = reg.json()["user"]["id"]
    return token, user_id


def _create_google_only_user(SessionLocal, email: str = "googleonly@example.com", sub: str = "google-sub-123"):
    with SessionLocal() as db:
        u = User(
            email=email,
            hashed_password=f"!oauth:google:{sub}",
            full_name="Google Only User",
        )
        db.add(u)
        db.commit()
        db.refresh(u)
        return u.id, create_access_token({"sub": u.id, "tv": 0})


def test_register_login_and_legacy_token_compat(isolated_env):
    client, _, _ = isolated_env
    tok, uid = _register_and_login(client, "alice@example.com", "OldPass123!")

    # Login works and returns valid token
    r_login = client.post("/api/v1/auth/login", json={"email": "alice@example.com", "password": "OldPass123!"})
    assert r_login.status_code == 200
    assert r_login.json()["user"]["email"] == "alice@example.com"

    # Existing JWT without `tv` claim remains valid while token_version == 0
    legacy_token = create_access_token({"sub": uid})
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {legacy_token}"}).status_code == 200
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok}"}).status_code == 200


def test_change_password_success_revokes_old_sessions(isolated_env):
    client, _, _ = isolated_env
    old_tok_1, _ = _register_and_login(client, "bob@example.com", "OldPass123!")
    old_tok_2 = client.post(
        "/api/v1/auth/login",
        json={"email": "bob@example.com", "password": "OldPass123!"},
    ).json()["access_token"]

    res = client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {old_tok_1}"},
        json={
            "current_password": "OldPass123!",
            "new_password": "NewPass456!",
            "confirm_password": "NewPass456!",
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["updated"] is True
    assert "access_token" in body
    assert "OldPass123!" not in res.text
    assert "NewPass456!" not in res.text

    # All old tokens are immediately revoked
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {old_tok_1}"}).status_code == 401
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {old_tok_2}"}).status_code == 401

    # Fresh token returned by change-password stays valid
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"}).status_code == 200

    # Old password rejected, new password accepted
    assert client.post("/api/v1/auth/login", json={"email": "bob@example.com", "password": "OldPass123!"}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"email": "bob@example.com", "password": "NewPass456!"}).status_code == 200


def test_change_password_validation_and_wrong_current(isolated_env):
    client, _, _ = isolated_env
    tok, _ = _register_and_login(client, "carol@example.com", "Secret123!")

    # Unauthorized without token
    r_unauth = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": "Secret123!", "new_password": "NewSecret456!"},
    )
    assert r_unauth.status_code == 401

    # Wrong current password returns 403 (so Frontend does NOT force logout on typo)
    r_wrong = client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {tok}"},
        json={"current_password": "WrongPassword!", "new_password": "NewSecret456!"},
    )
    assert r_wrong.status_code == 403
    assert r_wrong.json()["error"]["code"] == "INVALID_CURRENT_PASSWORD"
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok}"}).status_code == 200

    # Too short new password rejected
    r_short = client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {tok}"},
        json={"current_password": "Secret123!", "new_password": "short"},
    )
    assert r_short.status_code == 422

    # Same old and new password rejected
    r_same = client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {tok}"},
        json={"current_password": "Secret123!", "new_password": "Secret123!"},
    )
    assert r_same.status_code == 422
    assert r_same.json()["error"]["code"] == "NEW_PASSWORD_SAME"

    # Mismatched confirm_password rejected
    r_mismatch = client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {tok}"},
        json={"current_password": "Secret123!", "new_password": "NewSecret456!", "confirm_password": "Different456!"},
    )
    assert r_mismatch.status_code == 422
    assert r_mismatch.json()["error"]["code"] == "PASSWORD_CONFIRM_MISMATCH"


def test_change_password_google_only_account(isolated_env):
    client, SessionLocal, _ = isolated_env
    _, g_tok = _create_google_only_user(SessionLocal, "oauth@example.com")

    res = client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {g_tok}"},
        json={"current_password": "Anything123!", "new_password": "NewPass456!"},
    )
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "OAUTH_PASSWORD_UNSUPPORTED"


def test_forgot_password_anti_enumeration_and_no_otp_leak(isolated_env, caplog):
    client, SessionLocal, sent_emails = isolated_env
    _register_and_login(client, "known@example.com", "KnownPass123!")
    _create_google_only_user(SessionLocal, "oauth2@example.com")

    with caplog.at_level(logging.DEBUG):
        r_known = client.post("/api/v1/auth/forgot-password", json={"method": "email", "contact": "known@example.com"})
        r_unknown = client.post("/api/v1/auth/forgot-password", json={"method": "email", "contact": "nobody@example.com"})
        r_oauth = client.post("/api/v1/auth/forgot-password", json={"method": "email", "contact": "oauth2@example.com"})

    assert r_known.status_code == 200
    assert r_unknown.status_code == 200
    assert r_oauth.status_code == 200

    # Generic response matches across existing, unknown, and Google-only accounts
    for key in ("sent", "method", "expires_in", "resend_after", "message"):
        assert r_known.json()[key] == r_unknown.json()[key] == r_oauth.json()[key]
    assert "demo_otp" not in r_known.json()
    assert "otp" not in r_known.json()

    # Only eligible local-password account actually received an OTP email
    assert len(sent_emails) == 1
    assert sent_emails[0]["to"] == "known@example.com"
    otp = sent_emails[0]["otp"]
    assert len(otp) == 6 and otp.isdigit()
    assert otp not in r_known.text
    assert otp not in caplog.text

    # Plaintext OTP and email must NOT exist in DB rows
    with SessionLocal() as db:
        rows = db.query(PasswordResetChallenge).all()
        assert len(rows) == 3
        for row in rows:
            assert row.otp_hash != otp
            assert otp not in row.otp_hash
            assert "known@example.com" not in row.email_hash
            assert "nobody@example.com" not in row.email_hash


def test_forgot_password_phone_rejected_and_missing_smtp(isolated_env, monkeypatch):
    client, _, sent_emails = isolated_env

    # Phone method honestly rejected
    r_phone = client.post("/api/v1/auth/forgot-password", json={"method": "phone", "contact": "0912345678"})
    assert r_phone.status_code == 400
    assert r_phone.json()["error"]["code"] == "PHONE_RECOVERY_UNSUPPORTED"

    # Missing SMTP returns 503 honestly without faking success
    monkeypatch.setattr(settings, "SMTP_HOST", "")
    r_missing = client.post("/api/v1/auth/forgot-password", json={"method": "email", "contact": "any@example.com"})
    assert r_missing.status_code == 503
    assert r_missing.json()["error"]["code"] == "EMAIL_NOT_CONFIGURED"
    assert len(sent_emails) == 0


def test_forgot_password_email_delivery_failure(isolated_env, monkeypatch):
    client, SessionLocal, _ = isolated_env
    _register_and_login(client, "smtpfail@example.com", "OldPass123!")

    def failing_sender(to_email: str, otp: str, expires_minutes: int = 5) -> None:
        raise EmailDeliveryError("boom")

    monkeypatch.setattr(auth_routes, "send_password_reset_otp_email", failing_sender)
    res = client.post("/api/v1/auth/forgot-password", json={"method": "email", "contact": "smtpfail@example.com"})
    assert res.status_code == 503
    assert res.json()["error"]["code"] == "EMAIL_DELIVERY_FAILED"
    with SessionLocal() as db:
        assert db.query(PasswordResetChallenge).count() == 0


def test_otp_full_flow_and_replay_revocation(isolated_env):
    client, SessionLocal, sent_emails = isolated_env
    old_tok, _ = _register_and_login(client, "resetme@example.com", "OldPass123!")

    r1 = client.post("/api/v1/auth/forgot-password", json={"method": "email", "contact": "resetme@example.com"})
    assert r1.status_code == 200
    otp = sent_emails[-1]["otp"]

    # Wrong OTP decrements remaining attempts
    r_bad = client.post("/api/v1/auth/verify-reset-otp", json={"contact": "resetme@example.com", "otp": "000000" if otp != "000000" else "111111"})
    assert r_bad.status_code == 422
    assert r_bad.json()["error"]["code"] == "INVALID_OTP"

    # Correct OTP issues single-use reset_token (stored hashed in DB)
    r_ok = client.post("/api/v1/auth/verify-reset-otp", json={"contact": "resetme@example.com", "otp": otp})
    assert r_ok.status_code == 200
    reset_token = r_ok.json()["reset_token"]
    assert reset_token

    with SessionLocal() as db:
        row = db.query(PasswordResetChallenge).filter(PasswordResetChallenge.user_id.is_not(None)).first()
        assert row.reset_token_hash is not None
        assert row.reset_token_hash != reset_token
        assert reset_token not in row.reset_token_hash

    # Re-verifying the same OTP is blocked
    r_reuse_otp = client.post("/api/v1/auth/verify-reset-otp", json={"contact": "resetme@example.com", "otp": otp})
    assert r_reuse_otp.status_code == 410

    # Reset password bound to wrong email fails
    r_wrong_acct = client.post(
        "/api/v1/auth/reset-password",
        json={"contact": "other@example.com", "reset_token": reset_token, "new_password": "NewPass456!"},
    )
    assert r_wrong_acct.status_code == 401

    # Valid reset succeeds
    r_reset = client.post(
        "/api/v1/auth/reset-password",
        json={
            "contact": "resetme@example.com",
            "reset_token": reset_token,
            "new_password": "NewPass456!",
            "confirm_password": "NewPass456!",
        },
    )
    assert r_reset.status_code == 200
    assert r_reset.json()["updated"] is True

    # Replay of consumed reset_token rejected
    r_replay = client.post(
        "/api/v1/auth/reset-password",
        json={"contact": "resetme@example.com", "reset_token": reset_token, "new_password": "AnotherPass789!"},
    )
    assert r_replay.status_code == 401

    # Old session revoked; old password fails; new password logs in
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {old_tok}"}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"email": "resetme@example.com", "password": "OldPass123!"}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"email": "resetme@example.com", "password": "NewPass456!"}).status_code == 200


def test_otp_cooldown_invalidation_expiry_and_max_attempts(isolated_env):
    client, SessionLocal, sent_emails = isolated_env
    _register_and_login(client, "limits@example.com", "OldPass123!")

    assert client.post("/api/v1/auth/forgot-password", json={"method": "email", "contact": "limits@example.com"}).status_code == 200
    first_otp = sent_emails[-1]["otp"]

    # Immediate resend hits 60s cooldown
    r_cd = client.post("/api/v1/auth/forgot-password", json={"method": "email", "contact": "limits@example.com"})
    assert r_cd.status_code == 429
    assert r_cd.json()["error"]["code"] == "OTP_RESEND_COOLDOWN"
    assert "Retry-After" in r_cd.headers

    # Age first challenge past cooldown -> resend succeeds & invalidates first OTP
    with SessionLocal() as db:
        row = db.query(PasswordResetChallenge).first()
        row.created_at = datetime.now(timezone.utc) - timedelta(seconds=65)
        db.commit()

    assert client.post("/api/v1/auth/forgot-password", json={"method": "email", "contact": "limits@example.com"}).status_code == 200
    second_otp = sent_emails[-1]["otp"]
    # Old OTP was invalidated and counts as attempt #1 against the new active challenge
    wrong_attempts_used = 0
    if first_otp != second_otp:
        r_old = client.post("/api/v1/auth/verify-reset-otp", json={"contact": "limits@example.com", "otp": first_otp})
        assert r_old.status_code == 422
        wrong_attempts_used += 1

    # Total 5 wrong attempts invalidate challenge
    wrong_otp = "000000" if second_otp != "000000" else "999999"
    remaining_before_lockout = 5 - wrong_attempts_used - 1
    for i in range(remaining_before_lockout):
        r = client.post("/api/v1/auth/verify-reset-otp", json={"contact": "limits@example.com", "otp": wrong_otp})
        assert r.status_code == 422, f"attempt {wrong_attempts_used + i + 1}: {r.text}"
    r_5 = client.post("/api/v1/auth/verify-reset-otp", json={"contact": "limits@example.com", "otp": wrong_otp})
    assert r_5.status_code == 429
    assert r_5.json()["error"]["code"] == "OTP_MAX_ATTEMPTS"

    # Even the real OTP fails after lockout
    assert client.post("/api/v1/auth/verify-reset-otp", json={"contact": "limits@example.com", "otp": second_otp}).status_code == 410

    # Expired OTP rejected with 410
    with SessionLocal() as db:
        db.query(PasswordResetChallenge).update({"created_at": datetime.now(timezone.utc) - timedelta(seconds=120)})
        db.commit()
    assert client.post("/api/v1/auth/forgot-password", json={"method": "email", "contact": "limits@example.com"}).status_code == 200
    third_otp = sent_emails[-1]["otp"]
    with SessionLocal() as db:
        latest = db.query(PasswordResetChallenge).order_by(PasswordResetChallenge.created_at.desc()).first()
        latest.expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
        db.commit()
    r_exp = client.post("/api/v1/auth/verify-reset-otp", json={"contact": "limits@example.com", "otp": third_otp})
    assert r_exp.status_code == 410


def test_reset_token_expiration_and_concurrent_consumption(isolated_env):
    client, SessionLocal, sent_emails = isolated_env
    _register_and_login(client, "race@example.com", "OldPass123!")

    # Case 1: Expired reset_token
    assert client.post("/api/v1/auth/forgot-password", json={"method": "email", "contact": "race@example.com"}).status_code == 200
    otp1 = sent_emails[-1]["otp"]
    tok1 = client.post("/api/v1/auth/verify-reset-otp", json={"contact": "race@example.com", "otp": otp1}).json()["reset_token"]
    with SessionLocal() as db:
        latest = db.query(PasswordResetChallenge).order_by(PasswordResetChallenge.created_at.desc()).first()
        latest.reset_token_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
        db.commit()
    assert client.post(
        "/api/v1/auth/reset-password",
        json={"contact": "race@example.com", "reset_token": tok1, "new_password": "NewPass456!"},
    ).status_code == 401

    # Case 2: Concurrent consumption — strictly one request succeeds
    with SessionLocal() as db:
        db.query(PasswordResetChallenge).update({"created_at": datetime.now(timezone.utc) - timedelta(seconds=120)})
        db.commit()
    assert client.post("/api/v1/auth/forgot-password", json={"method": "email", "contact": "race@example.com"}).status_code == 200
    otp2 = sent_emails[-1]["otp"]
    tok2 = client.post("/api/v1/auth/verify-reset-otp", json={"contact": "race@example.com", "otp": otp2}).json()["reset_token"]

    barrier = threading.Barrier(2)

    def worker(idx: int) -> int:
        barrier.wait()
        resp = client.post(
            "/api/v1/auth/reset-password",
            json={"contact": "race@example.com", "reset_token": tok2, "new_password": f"RacePass{idx}99!"},
        )
        return resp.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = sorted(list(pool.map(worker, [1, 2])))
    assert statuses == [200, 401], f"Expected exactly one winner and one replay rejection, got {statuses}"
