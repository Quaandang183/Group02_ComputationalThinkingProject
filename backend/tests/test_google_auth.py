"""R1.2 / BUG-08 offline regression tests for single documented Supabase PKCE Google Sign-In."""
from __future__ import annotations

import httpx
from fastapi.testclient import TestClient

from app.core.config import settings
from app.database.models import User

VALID_VERIFIER = "a" * 64


class _FakeResponse:
    def __init__(self, status_code: int, payload=None, raw_bytes: bytes | None = None):
        self.status_code = status_code
        self._payload = payload
        if raw_bytes is not None:
            self.content = raw_bytes
        else:
            self.content = b"{}" if payload is not None else b""

    def json(self):
        if self._payload is None and self.content == b"not-json":
            raise ValueError("Invalid JSON")
        return self._payload


class _FakeHttpxClient:
    def __init__(self, handler):
        self._handler = handler

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def post(self, url, **kwargs):
        return self._handler("POST", url, kwargs)

    def get(self, url, **kwargs):
        return self._handler("GET", url, kwargs)


def _enable_supabase_pkce(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_OAUTH_ENABLED", True)
    monkeypatch.setattr(settings, "SUPABASE_URL", "https://demo-project.supabase.co")
    monkeypatch.setattr(settings, "SUPABASE_ANON_KEY", "test-public-anon-key-not-exposed")


def _verified_supabase_google_user(
    *,
    sub: str = "google-sub-12345",
    email: str = "guser@example.com",
    full_name: str = "Google Traveler",
    email_confirmed_at: str | None = "2026-12-20T00:00:00Z",
    ident_email_verified: bool = True,
    user_meta_email_verified: bool = False,
):
    return {
        "id": "supa-internal-uid-999",
        "email": email,
        "email_confirmed_at": email_confirmed_at,
        "app_metadata": {"provider": "google", "providers": ["google"]},
        "user_metadata": {
            "full_name": full_name,
            "email_verified": user_meta_email_verified,
        },
        "identities": [
            {
                "id": sub,
                "provider": "google",
                "identity_data": {
                    "sub": sub,
                    "email": email,
                    "email_verified": ident_email_verified,
                    "full_name": full_name,
                },
            }
        ],
    }


def test_google_config_endpoint_exposes_only_public_fields_and_requires_enabled_flag(client: TestClient, monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_OAUTH_ENABLED", False)
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "some-client-id.apps.googleusercontent.com")
    monkeypatch.setattr(settings, "SUPABASE_URL", "https://demo-project.supabase.co")
    monkeypatch.setattr(settings, "SUPABASE_ANON_KEY", "do-not-leak-this-key")

    for path in ("/api/auth/google/config", "/api/v1/auth/google/config"):
        resp = client.get(path)
        assert resp.status_code == 200
        body = resp.json()
        assert body["enabled"] is False
        assert body["provider"] == "disabled"
        assert body["authorize_url"] is None
        assert body["apple_enabled"] is False
        assert body["requires_setup"] is True
        serialized = str(body)
        assert "do-not-leak-this-key" not in serialized
        assert "service_role" not in serialized.lower()


def test_google_signin_disabled_rejects_both_legacy_and_v1_before_http_or_db(
    client: TestClient, db_session, monkeypatch
):
    monkeypatch.setattr(settings, "GOOGLE_OAUTH_ENABLED", False)
    monkeypatch.setattr(settings, "SUPABASE_URL", "https://demo-project.supabase.co")
    monkeypatch.setattr(settings, "SUPABASE_ANON_KEY", "anon-key")

    http_called = {"count": 0}

    def fail_if_called(*args, **kwargs):
        http_called["count"] += 1
        raise AssertionError("External HTTP must NOT be called when GOOGLE_OAUTH_ENABLED is False")

    monkeypatch.setattr(httpx, "Client", fail_if_called)

    users_before = db_session.query(User).count()
    for path in ("/api/auth/google", "/api/v1/auth/google"):
        resp = client.post(path, json={"code": "pkce-code-1234", "code_verifier": VALID_VERIFIER})
        assert resp.status_code == 503, resp.text
        assert resp.json()["detail"]["code"] == "GOOGLE_OAUTH_DISABLED"

    assert http_called["count"] == 0
    assert db_session.query(User).count() == users_before


def test_google_rejects_removed_tokeninfo_and_raw_access_token_payloads(client: TestClient, monkeypatch):
    _enable_supabase_pkce(monkeypatch)
    r_id = client.post("/api/v1/auth/google", json={"id_token": "x" * 32, "nonce": "nonce-123456"})
    assert r_id.status_code == 422
    r_tok = client.post("/api/v1/auth/google", json={"supabase_access_token": "y" * 32})
    assert r_tok.status_code == 422
    r_short_verifier = client.post("/api/v1/auth/google", json={"code": "abcd1234", "code_verifier": "too-short"})
    assert r_short_verifier.status_code == 422


def test_google_pkce_new_user_and_returning_user_and_blocks_password_login(
    client: TestClient, db_session, monkeypatch
):
    _enable_supabase_pkce(monkeypatch)

    def handler(method, url, kwargs):
        if method == "POST" and url.endswith("/auth/v1/token?grant_type=pkce"):
            assert kwargs["json"] == {"auth_code": "supa-pkce-code-001", "code_verifier": VALID_VERIFIER}
            return _FakeResponse(200, {"access_token": "supa-access-token-001"})
        if method == "GET" and url.endswith("/auth/v1/user"):
            assert kwargs["headers"]["Authorization"] == "Bearer supa-access-token-001"
            return _FakeResponse(200, _verified_supabase_google_user(sub="google-sub-001", email="new.pkce@example.com"))
        raise AssertionError(f"Unexpected request: {method} {url}")

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: _FakeHttpxClient(handler))

    # First sign-in creates user + profile
    resp = client.post("/api/v1/auth/google", json={"code": "supa-pkce-code-001", "code_verifier": VALID_VERIFIER})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["access_token"]
    assert data["user"]["email"] == "new.pkce@example.com"

    created = db_session.query(User).filter(User.email == "new.pkce@example.com").one()
    assert created.hashed_password == "!oauth:google:google-sub-001"

    # Returning sign-in reuses exact same user account
    resp2 = client.post("/api/auth/google", json={"code": "supa-pkce-code-001", "code_verifier": VALID_VERIFIER})
    assert resp2.status_code == 200, resp2.text
    assert resp2.json()["user"]["id"] == created.id
    assert db_session.query(User).filter(User.email == "new.pkce@example.com").count() == 1

    # OAuth-only account cannot log in with password
    pw_resp = client.post(
        "/api/v1/auth/login",
        json={"email": "new.pkce@example.com", "password": "!oauth:google:google-sub-001"},
    )
    assert pw_resp.status_code == 401


def test_google_pkce_existing_password_account_and_different_sub_blocked_409(
    client: TestClient, monkeypatch
):
    reg = client.post(
        "/api/v1/auth/register",
        json={"email": "local.owner@example.com", "password": "Password123!", "full_name": "Local Owner"},
    )
    assert reg.status_code == 201

    _enable_supabase_pkce(monkeypatch)

    def handler_local(method, url, kwargs):
        if method == "POST":
            return _FakeResponse(200, {"access_token": "tok-local"})
        return _FakeResponse(200, _verified_supabase_google_user(sub="google-sub-hijack", email="local.owner@example.com"))

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: _FakeHttpxClient(handler_local))
    resp = client.post("/api/v1/auth/google", json={"code": "code-local", "code_verifier": VALID_VERIFIER})
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "ACCOUNT_LINKING_REQUIRED"

    # Create a Google account with sub-A, then attempt login with same email but sub-B
    def handler_sub_a(method, url, kwargs):
        if method == "POST":
            return _FakeResponse(200, {"access_token": "tok-a"})
        return _FakeResponse(200, _verified_supabase_google_user(sub="google-sub-A", email="subtest@example.com"))

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: _FakeHttpxClient(handler_sub_a))
    assert client.post("/api/v1/auth/google", json={"code": "code-a", "code_verifier": VALID_VERIFIER}).status_code == 200

    def handler_sub_b(method, url, kwargs):
        if method == "POST":
            return _FakeResponse(200, {"access_token": "tok-b"})
        return _FakeResponse(200, _verified_supabase_google_user(sub="google-sub-B", email="subtest@example.com"))

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: _FakeHttpxClient(handler_sub_b))
    resp_b = client.post("/api/v1/auth/google", json={"code": "code-b", "code_verifier": VALID_VERIFIER})
    assert resp_b.status_code == 409
    assert resp_b.json()["detail"]["code"] == "ACCOUNT_LINKING_REQUIRED"


def test_google_pkce_ignores_user_metadata_email_verified_spoof(client: TestClient, monkeypatch):
    """user_metadata is user-editable in Supabase and MUST NEVER be trusted as email verification evidence."""
    _enable_supabase_pkce(monkeypatch)

    def handler(method, url, kwargs):
        if method == "POST":
            return _FakeResponse(200, {"access_token": "tok-spoof"})
        return _FakeResponse(
            200,
            _verified_supabase_google_user(
                sub="google-sub-spoof",
                email="spoof@example.com",
                email_confirmed_at=None,
                ident_email_verified=True,
                user_meta_email_verified=True,
            ),
        )

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: _FakeHttpxClient(handler))
    resp = client.post("/api/v1/auth/google", json={"code": "code-spoof", "code_verifier": VALID_VERIFIER})
    assert resp.status_code == 401
    assert resp.json()["detail"]["code"] == "UNVERIFIED_GOOGLE_EMAIL"


def test_google_pkce_rejects_non_google_identity_and_missing_provider_sub(client: TestClient, monkeypatch):
    _enable_supabase_pkce(monkeypatch)

    # Non-Google provider identity
    def handler_non_google(method, url, kwargs):
        if method == "POST":
            return _FakeResponse(200, {"access_token": "tok-gh"})
        return _FakeResponse(
            200,
            {
                "id": "supa-uid",
                "email": "gh@example.com",
                "email_confirmed_at": "2026-12-20T00:00:00Z",
                "app_metadata": {"provider": "google", "providers": ["google"]},
                "identities": [{"id": "gh-123", "provider": "github", "identity_data": {"email": "gh@example.com"}}],
            },
        )

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: _FakeHttpxClient(handler_non_google))
    r1 = client.post("/api/v1/auth/google", json={"code": "code-gh", "code_verifier": VALID_VERIFIER})
    assert r1.status_code == 401
    assert r1.json()["detail"]["code"] == "PROVIDER_MISMATCH"

    # Google identity missing stable provider subject (must NOT fall back to user.id)
    def handler_no_sub(method, url, kwargs):
        if method == "POST":
            return _FakeResponse(200, {"access_token": "tok-nosub"})
        return _FakeResponse(
            200,
            {
                "id": "supa-uid-fallback-forbidden",
                "email": "nosub@example.com",
                "email_confirmed_at": "2026-12-20T00:00:00Z",
                "identities": [{"provider": "google", "identity_data": {"email": "nosub@example.com"}}],
            },
        )

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: _FakeHttpxClient(handler_no_sub))
    r2 = client.post("/api/v1/auth/google", json={"code": "code-nosub", "code_verifier": VALID_VERIFIER})
    assert r2.status_code == 401
    assert r2.json()["detail"]["code"] == "INVALID_GOOGLE_IDENTITY"


def test_google_pkce_handles_replayed_code_and_malformed_provider_responses(client: TestClient, monkeypatch):
    _enable_supabase_pkce(monkeypatch)

    # Replayed/expired code -> Supabase returns 400 -> Backend returns 401 INVALID_OAUTH_CODE
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kwargs: _FakeHttpxClient(lambda m, u, kw: _FakeResponse(400, {"error": "invalid_grant"})),
    )
    r_replay = client.post("/api/v1/auth/google", json={"code": "replayed-code", "code_verifier": VALID_VERIFIER})
    assert r_replay.status_code == 401
    assert r_replay.json()["detail"]["code"] == "INVALID_OAUTH_CODE"

    # Malformed non-JSON token response -> 502 MALFORMED_PROVIDER_RESPONSE
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kwargs: _FakeHttpxClient(lambda m, u, kw: _FakeResponse(200, None, raw_bytes=b"not-json")),
    )
    r_bad_json = client.post("/api/v1/auth/google", json={"code": "code-badjson", "code_verifier": VALID_VERIFIER})
    assert r_bad_json.status_code == 502
    assert r_bad_json.json()["detail"]["code"] == "MALFORMED_PROVIDER_RESPONSE"

    # Malformed user payload (list instead of dict) -> 502 MALFORMED_PROVIDER_RESPONSE
    def handler_bad_user(method, url, kwargs):
        if method == "POST":
            return _FakeResponse(200, {"access_token": "tok-good"})
        return _FakeResponse(200, ["not", "a", "user", "dict"])

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: _FakeHttpxClient(handler_bad_user))
    r_bad_user = client.post("/api/v1/auth/google", json={"code": "code-baduser", "code_verifier": VALID_VERIFIER})
    assert r_bad_user.status_code == 502
    assert r_bad_user.json()["detail"]["code"] == "MALFORMED_PROVIDER_RESPONSE"


def test_email_password_login_regression_still_works(client: TestClient):
    reg = client.post(
        "/api/v1/auth/register",
        json={"email": "classic.user@example.com", "password": "Password123!", "full_name": "Classic User"},
    )
    assert reg.status_code == 201
    login = client.post(
        "/api/v1/auth/login",
        json={"email": "classic.user@example.com", "password": "Password123!"},
    )
    assert login.status_code == 200
    assert login.json()["access_token"]
    assert login.json()["user"]["email"] == "classic.user@example.com"
