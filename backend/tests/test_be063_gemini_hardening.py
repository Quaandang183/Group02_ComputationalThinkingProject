"""BE06.3 Phase B regression tests: Gemini timeouts, retries, model resolution, isolation & secret redaction."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import io
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.core.config import (
    DEFAULT_GEMINI_MODEL,
    REDACTED_VALUE,
    SecretRedactingFilter,
    Settings,
    install_secret_log_filters,
    redact_secrets,
    settings,
)
from app.modules.planning import planning_service as service
from app.modules.tool_usage import places_service


def _stop(pid: str, start: str = "10:00", end: str = "11:00") -> dict:
    return {
        "place_id": pid,
        "start_time": start,
        "end_time": end,
        "ai_reason": "Phù hợp khung giờ và ngân sách.",
    }


def _draft(*days: list[dict]) -> dict:
    return {
        "status": "draft",
        "failure": None,
        "plan": {
            "days": [
                {"day_number": idx, "stops": list(stops)}
                for idx, stops in enumerate(days, 1)
            ]
        },
    }


def _gemini_ok(payload: dict | str, *, finish_reason: str = "STOP") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "finishReason": finish_reason,
                    "content": {
                        "parts": [
                            {"thought": True, "text": "internal reasoning"},
                            {
                                "text": payload
                                if isinstance(payload, str)
                                else json.dumps(payload)
                            },
                        ]
                    },
                }
            ]
        },
    )


def _smoke_context() -> dict:
    return {
        "places": [
            {
                "id": "demo-museum",
                "name": "Demo Museum",
                "category": "museum",
                "verification_status": "verified",
                "open_time": "09:00",
                "close_time": "17:00",
                "ticket_price": 0,
                "avg_duration_mins": 60,
            },
            {
                "id": "paid-cafe",
                "name": "Paid Cafe",
                "category": "cafe",
                "verification_status": "verified",
                "open_time": "08:00",
                "close_time": "20:00",
                "ticket_price": 150000,
                "avg_duration_mins": 60,
            },
        ],
        "activity_windows": [
            {"day_number": 1, "start_time": "10:00", "end_time": "12:00"}
        ],
    }


_ORIG_ASYNC_CLIENT = httpx.AsyncClient


def _mock_gemini(monkeypatch, handler, *, api_key: str = "AIzaSyFakeTestKeyForUnitTests123456"):
    monkeypatch.setattr(service.settings, "GEMINI_API_KEY", api_key)
    captured_timeouts: list[object] = []

    def factory(**kwargs):
        captured_timeouts.append(kwargs.get("timeout"))
        return _ORIG_ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(service.httpx, "AsyncClient", factory)
    return captured_timeouts


# 1-3. Offline isolation & live-test opt-in ------------------------------------
def test_be063_default_offline_isolation_clears_all_external_keys():
    assert settings.GEMINI_API_KEY == ""
    assert settings.GOOGLE_MAPS_API_KEY == ""
    assert settings.TOMTOM_API_KEY == ""
    assert settings.OPENWEATHER_API_KEY == ""
    assert os.environ.get("DATABASE_URL") == "sqlite:///:memory:"


def test_be063_unrelated_test_stays_offline_even_when_live_env_enabled(monkeypatch):
    """Even if TRIPWISE_GEMINI_LIVE=1 is set in env, non-live tests stay offline."""
    backend_dir = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["TRIPWISE_GEMINI_LIVE"] = "1"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/test_be063_gemini_hardening.py::test_be063_default_offline_isolation_clears_all_external_keys",
        ],
        cwd=str(backend_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_be063_live_test_is_skipped_by_default():
    backend_dir = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env.pop("TRIPWISE_GEMINI_LIVE", None)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/test_planning_service.py::test_live_gemini_structured_output",
        ],
        cwd=str(backend_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0
    assert "1 skipped" in proc.stdout


# 4. Missing API key sanitized error -------------------------------------------
@pytest.mark.parametrize("blank_key", ["", "   "])
def test_be063_missing_api_key_returns_sanitized_503(monkeypatch, blank_key):
    monkeypatch.setattr(service.settings, "GEMINI_API_KEY", blank_key)
    with pytest.raises(HTTPException) as err:
        asyncio.run(
            service.generate_plan(
                _smoke_context(),
                allowed_place_ids={"demo-museum"},
                required_place_ids={"demo-museum"},
                expected_days=1,
            )
        )
    assert err.value.status_code == 503
    assert err.value.detail == "GEMINI_API_KEY is not configured"
    assert err.value.__cause__ is None


# 5-6. Model configuration, env override & fallback consistency ----------------
def test_be063_model_env_override_and_fallback_consistency(monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "  gemini-3.5-flash  ")
    cfg = Settings(_env_file=None)
    assert cfg.GEMINI_MODEL == "gemini-3.5-flash"

    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    default_cfg = Settings(_env_file=None)
    assert default_cfg.GEMINI_MODEL == DEFAULT_GEMINI_MODEL

    class BlankModelStub:
        GEMINI_API_KEY = "mock-key"
        GEMINI_MODEL = "   "

    monkeypatch.setattr(service, "settings", BlankModelStub())
    assert service._resolve_gemini_model() == service.GEMINI_MODEL

    seen_paths: list[str] = []
    seen_thinking: list[bool] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        body = json.loads(request.content)
        seen_thinking.append("thinkingConfig" in body["generationConfig"])
        return _gemini_ok(_draft([_stop("demo-museum")]))

    _mock_gemini(monkeypatch, handle)
    monkeypatch.setattr(service, "settings", BlankModelStub())
    result = asyncio.run(
        service.generate_plan(
            _smoke_context(),
            allowed_place_ids={"demo-museum"},
            required_place_ids={"demo-museum"},
            expected_days=1,
        )
    )
    assert result.plan is not None
    assert seen_paths == [f"/v1beta/models/{service.GEMINI_MODEL}:generateContent"]
    assert seen_thinking == [service.GEMINI_MODEL.startswith("gemini-3")]


# 7-8. Explicit connect/read timeout separation & recovery ---------------------
def test_be063_timeout_config_separates_connect_and_read():
    timeout = service._build_attempt_timeout(service._ATTEMPT_SECONDS)
    assert isinstance(timeout, httpx.Timeout)
    assert timeout.connect == service._CONNECT_TIMEOUT_SECONDS
    assert timeout.read == service._READ_TIMEOUT_SECONDS
    assert timeout.write == service._WRITE_TIMEOUT_SECONDS
    assert timeout.pool == service._POOL_TIMEOUT_SECONDS
    assert timeout.connect < timeout.read
    assert service._GEMINI_BUDGET_SECONDS < 60.0

    # Remaining budget bounds every phase cleanly.
    tight = service._build_attempt_timeout(4.0)
    assert tight.connect == 4.0
    assert tight.read == 4.0
    assert tight.write == 4.0
    assert tight.pool == 4.0


@pytest.mark.parametrize(
    "exc_cls, expected_kind",
    [
        (httpx.ConnectTimeout, "connect_timeout"),
        (httpx.ReadTimeout, "read_timeout"),
        (httpx.WriteTimeout, "write_timeout"),
        (httpx.PoolTimeout, "pool_timeout"),
        (httpx.ConnectError, "connect_error"),
    ],
)
def test_be063_transport_timeouts_retry_once_and_log_sanitized(
    monkeypatch, caplog, exc_cls, expected_kind
):
    secret_key = "AIzaSySecretTransportLeakCheck987654321"
    attempts: list[httpx.Request] = []
    sleeps: list[float] = []

    async def fake_sleep(delay: float):
        sleeps.append(delay)

    def handle(request: httpx.Request) -> httpx.Response:
        attempts.append(request)
        raise exc_cls("simulated failure", request=request)

    monkeypatch.setattr(service.asyncio, "sleep", fake_sleep)
    timeouts = _mock_gemini(monkeypatch, handle, api_key=secret_key)

    with caplog.at_level(logging.WARNING, logger=service.__name__):
        with pytest.raises(HTTPException) as err:
            asyncio.run(
                service.generate_plan(
                    _smoke_context(),
                    allowed_place_ids={"demo-museum"},
                    required_place_ids={"demo-museum"},
                    expected_days=1,
                )
            )

    assert err.value.status_code == 503
    assert err.value.__cause__ is None
    assert len(attempts) == service._MAX_ATTEMPTS == 2
    assert sleeps == [0.5]
    assert isinstance(timeouts[0], httpx.Timeout)
    assert expected_kind in caplog.text
    assert secret_key not in caplog.text
    assert secret_key not in str(err.value.detail)


def test_be063_connect_timeout_recovers_on_second_attempt(monkeypatch):
    calls = 0

    async def fake_sleep(_delay: float):
        return None

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectTimeout("first attempt stalled", request=request)
        return _gemini_ok(_draft([_stop("demo-museum")]))

    monkeypatch.setattr(service.asyncio, "sleep", fake_sleep)
    _mock_gemini(monkeypatch, handle)
    result = asyncio.run(
        service.generate_plan(
            _smoke_context(),
            allowed_place_ids={"demo-museum"},
            required_place_ids={"demo-museum"},
            expected_days=1,
        )
    )
    assert calls == 2
    assert result.plan is not None
    assert result.plan.days[0].stops[0].place_id == "demo-museum"


# 9-12. Bounded retries, Retry-After, 429, 503 & permanent HTTP errors ---------
@pytest.mark.parametrize("status_code", [400, 401, 403, 404])
def test_be063_permanent_http_errors_do_not_retry(monkeypatch, caplog, status_code):
    secret_key = "AIzaSySecretPermanentHttpError123456789"
    attempts = 0

    def handle(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(status_code, json={"error": {"message": "bad request"}})

    _mock_gemini(monkeypatch, handle, api_key=secret_key)
    with caplog.at_level(logging.WARNING, logger=service.__name__):
        with pytest.raises(HTTPException) as err:
            asyncio.run(
                service.generate_plan(
                    _smoke_context(),
                    allowed_place_ids={"demo-museum"},
                    required_place_ids={"demo-museum"},
                    expected_days=1,
                )
            )
    assert err.value.status_code == 502
    assert err.value.__cause__ is None
    assert attempts == 1
    assert f"status={status_code}" in caplog.text
    assert secret_key not in caplog.text


def test_be063_retryable_503_recovers_on_retry(monkeypatch):
    attempts = 0
    sleeps: list[float] = []

    async def fake_sleep(delay: float):
        sleeps.append(delay)

    def handle(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(
                503,
                json={"error": {"code": 503, "status": "UNAVAILABLE", "message": "high demand"}},
            )
        return _gemini_ok(_draft([_stop("demo-museum")]))

    monkeypatch.setattr(service.asyncio, "sleep", fake_sleep)
    _mock_gemini(monkeypatch, handle)
    result = asyncio.run(
        service.generate_plan(
            _smoke_context(),
            allowed_place_ids={"demo-museum"},
            required_place_ids={"demo-museum"},
            expected_days=1,
        )
    )
    assert attempts == 2
    assert sleeps == [0.5]
    assert result.plan is not None
    assert result.plan.days[0].stops[0].place_id == "demo-museum"


def test_be063_retry_after_parsing_whitespace_and_http_date():
    assert service._retry_delay(httpx.Response(429, headers={"Retry-After": " 2 "})) == 2.0
    assert service._retry_delay(httpx.Response(429, headers={"Retry-After": "0"})) == 0.0
    assert service._retry_delay(httpx.Response(429, headers={"Retry-After": "99999999999"})) == float("inf")
    soon = datetime.now(timezone.utc) + timedelta(seconds=2)
    delay = service._retry_delay(httpx.Response(429, headers={"Retry-After": format_datetime(soon, usegmt=True)}))
    assert 0.0 <= delay <= 3.5
    assert service._retry_delay(httpx.Response(429, headers={"Retry-After": "invalid-date"})) == 0.5


def test_be063_skips_retry_when_remaining_budget_insufficient(monkeypatch):
    attempts = 0
    sleeps: list[float] = []
    # Budget is smaller than _MIN_RETRY_SECONDS so retry must not occur.
    monkeypatch.setattr(service, "_GEMINI_BUDGET_SECONDS", 5.0)
    monkeypatch.setattr(service, "_MIN_RETRY_SECONDS", 10.0)

    async def fake_sleep(delay: float):
        sleeps.append(delay)

    def handle(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(503)

    monkeypatch.setattr(service.asyncio, "sleep", fake_sleep)
    _mock_gemini(monkeypatch, handle)
    with pytest.raises(HTTPException) as err:
        asyncio.run(
            service.generate_plan(
                _smoke_context(),
                allowed_place_ids={"demo-museum"},
                required_place_ids={"demo-museum"},
                expected_days=1,
            )
        )
    assert err.value.status_code == 503
    assert attempts == 1
    assert sleeps == []


# 13-14. Invalid JSON & unusable Gemini structured outputs ---------------------
@pytest.mark.parametrize(
    "response_body",
    [
        {"candidates": []},
        {"candidates": [{"finishReason": "SAFETY", "content": {"parts": []}}]},
        {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": "{}"}]}}]},
        {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"thought": True, "text": "only thought"}]}}]},
        {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": ""}]}}]},
        {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "not-json"}]}}]},
    ],
    ids=["empty-candidates", "safety-finish", "max-tokens", "thought-only", "empty-text", "invalid-json"],
)
def test_be063_unusable_gemini_responses_rejected_without_retry(monkeypatch, response_body):
    attempts = 0

    def handle(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(200, json=response_body)

    _mock_gemini(monkeypatch, handle)
    with pytest.raises(HTTPException) as err:
        asyncio.run(
            service.generate_plan(
                _smoke_context(),
                allowed_place_ids={"demo-museum"},
                required_place_ids={"demo-museum"},
                expected_days=1,
            )
        )
    assert err.value.status_code == 502
    assert err.value.__cause__ is None
    assert attempts == 1


# 15. Sensitive credential redaction -------------------------------------------
def test_be063_settings_repr_str_and_validation_errors_redact_secrets():
    secrets_map = {
        "DATABASE_URL": "postgresql://postgres:SUPER_SECRET_DB_PASS_99@db.proj-xyz.supabase.co:5432/postgres",
        "SUPABASE_URL": "https://proj-xyz-secret.supabase.co",
        "SUPABASE_ANON_KEY": "eyJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoiYW5vbiJ9.signature_anon_12345",
        "SUPABASE_SERVICE_ROLE_KEY": "eyJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoic2VydmljZSJ9.signature_role_67890",
        "GEMINI_API_KEY": "AIzaSyFakeGeminiSecretKey1234567890abcd",
        "GOOGLE_MAPS_API_KEY": "AIzaSyFakeMapsSecretKey1234567890efgh",
        "TOMTOM_API_KEY": "tomtom-secret-key-xyz-999",
        "OPENWEATHER_API_KEY": "owm-secret-key-xyz-888",
        "JWT_SECRET_KEY": "super-secret-jwt-signing-key-value-999999",
    }
    cfg = Settings(_env_file=None, APP_ENV="development", **secrets_map)

    rendered = f"{repr(cfg)}\n{str(cfg)}"
    for secret_val in (
        "SUPER_SECRET_DB_PASS_99",
        "proj-xyz-secret",
        "signature_anon_12345",
        "signature_role_67890",
        "AIzaSyFakeGeminiSecretKey1234567890abcd",
        "AIzaSyFakeMapsSecretKey1234567890efgh",
        "tomtom-secret-key-xyz-999",
        "owm-secret-key-xyz-888",
        "super-secret-jwt-signing-key-value-999999",
    ):
        assert secret_val not in rendered
    assert REDACTED_VALUE in rendered
    # Existing string consumers continue receiving plain strings untouched.
    assert cfg.GEMINI_API_KEY == secrets_map["GEMINI_API_KEY"]
    assert cfg.JWT_SECRET_KEY == secrets_map["JWT_SECRET_KEY"]

    # Pydantic ValidationError must also hide raw secret input values.
    with pytest.raises(ValidationError) as val_err:
        Settings(
            _env_file=None,
            APP_ENV="production",
            DEBUG=False,
            DATABASE_URL=secrets_map["DATABASE_URL"],
            GEMINI_API_KEY=secrets_map["GEMINI_API_KEY"],
            JWT_SECRET_KEY="short_secret_jwt_leak_test",
            ALLOWED_ORIGINS="https://tripwise.app",
        )
    err_text = str(val_err.value)
    assert "short_secret_jwt_leak_test" not in err_text
    assert "SUPER_SECRET_DB_PASS_99" not in err_text
    assert secrets_map["GEMINI_API_KEY"] not in err_text


def test_be063_log_redaction_filter_masks_query_headers_and_tokens():
    """R01 + R02: Verify actual emitted logs from propagated child loggers & tracebacks."""
    install_secret_log_filters()
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(logging.Formatter("%(name)s %(levelname)s %(message)s"))

    root_logger = logging.getLogger()
    child_loggers = [
        logging.getLogger("httpcore.http11"),
        logging.getLogger("httpx._client"),
        logging.getLogger("app.modules.planning.planning_service"),
        logging.getLogger("app.modules.tool_usage.weather_service"),
    ]
    prev_root_level = root_logger.level
    prev_levels = {lg: lg.level for lg in child_loggers}
    root_logger.addHandler(handler)
    root_logger.setLevel(logging.DEBUG)
    for lg in child_loggers:
        lg.setLevel(logging.DEBUG)

    try:
        # 1. Bytes-style HTTP debug headers emitted from child logger httpcore.http11
        logging.getLogger("httpcore.http11").debug(
            "send_request_headers.started headers=%r",
            [
                (b"host", b"generativelanguage.googleapis.com"),
                (b"x-goog-api-key", b"SYNTH_BYTES_GEMINI_KEY_001"),
                (b"authorization", b"Bearer SYNTH_BYTES_BEARER_002"),
            ],
        )
        # 2. URL query params emitted from child logger httpx._client
        logging.getLogger("httpx._client").info(
            "HTTP Request: GET %s",
            "https://api.tomtom.com/routing?key=SYNTH_TOMTOM_003&mode=car",
        )
        # 3. Dict-style headers + mapping format args emitted from app child logger
        logging.getLogger("app.modules.planning.planning_service").warning(
            "Upstream headers=%(headers)r status=%(status)s",
            {
                "headers": {
                    "X-Goog-Api-Key": "SYNTH_DICT_KEY_004",
                    "Authorization": "Bearer SYNTH_DICT_BEARER_005",
                    "User-Agent": "TripWise-Test",
                },
                "status": 503,
            },
        )
        # 4. Formatted exception + traceback emitted via logger.exception()
        try:
            raise RuntimeError(
                "Connection failed for postgresql://postgres:SYNTH_DB_PASS_006@db.example.local:5432/app "
                "with x-goog-api-key: SYNTH_EXC_KEY_007"
            )
        except RuntimeError:
            logging.getLogger("app.modules.tool_usage.weather_service").exception(
                "Unhandled weather failure"
            )
    finally:
        root_logger.removeHandler(handler)
        root_logger.setLevel(prev_root_level)
        for lg, lvl in prev_levels.items():
            lg.setLevel(lvl)

    emitted = stream.getvalue()
    for secret in (
        "SYNTH_BYTES_GEMINI_KEY_001",
        "SYNTH_BYTES_BEARER_002",
        "SYNTH_TOMTOM_003",
        "SYNTH_DICT_KEY_004",
        "SYNTH_DICT_BEARER_005",
        "SYNTH_DB_PASS_006",
        "SYNTH_EXC_KEY_007",
    ):
        assert secret not in emitted, f"Secret leaked in emitted logs: {secret}"

    # Ordinary diagnostic metadata and traceback structure remain intact.
    assert REDACTED_VALUE in emitted
    assert "generativelanguage.googleapis.com" in emitted
    assert "mode=car" in emitted
    assert "TripWise-Test" in emitted
    assert "status=503" in emitted
    assert "Traceback (most recent call last):" in emitted
    assert "RuntimeError:" in emitted
    assert "Unhandled weather failure" in emitted


def test_be063_structured_secret_redaction_matrix_and_runtime_secrets(monkeypatch):
    """R02: Synthetic coverage for plain, dict, tuple, bytes, URL-encoded, JWT, Supabase, DB URI & runtime secrets."""
    samples = [
        ("plain-bearer", "Authorization: Bearer SYNTH_PLAIN_BEARER_101", "SYNTH_PLAIN_BEARER_101"),
        ("plain-basic", "Authorization: Basic SYNTH_PLAIN_BASIC_102", "SYNTH_PLAIN_BASIC_102"),
        ("plain-xgoog", "x-goog-api-key: SYNTH_PLAIN_XGOOG_103", "SYNTH_PLAIN_XGOOG_103"),
        ("dict-single", "{'x-goog-api-key': 'SYNTH_DICT_SINGLE_104', 'accept': 'application/json'}", "SYNTH_DICT_SINGLE_104"),
        ("dict-double", '{"Authorization": "Bearer SYNTH_DICT_DOUBLE_105", "x-req": "ok"}', "SYNTH_DICT_DOUBLE_105"),
        ("tuple-str", "[('x-goog-api-key', 'SYNTH_TUPLE_STR_106'), ('host', 'api.example.com')]", "SYNTH_TUPLE_STR_106"),
        ("tuple-bytes", "[(b'x-goog-api-key', b'SYNTH_TUPLE_BYTES_107'), (b'authorization', b'Bearer SYNTH_TUPLE_BYTES_108')]", "SYNTH_TUPLE_BYTES_107"),
        ("tuple-bytes-auth", "[(b'authorization', b'Bearer SYNTH_TUPLE_BYTES_108')]", "SYNTH_TUPLE_BYTES_108"),
        ("query-plain", "https://api.openweathermap.org/data/2.5/forecast?lat=11.9&appid=SYNTH_OWM_109&units=metric", "SYNTH_OWM_109"),
        ("query-encoded-val", "https://api.tomtom.com/routing?key=synth%20enc%2Fkey%3D110&traffic=true", "synth%20enc%2Fkey%3D110"),
        ("query-encoded-sep", "url=https://api.example.com%3Fappid%3DSYNTH_ENC_SEP_111%26lang%3Dvi", "SYNTH_ENC_SEP_111"),
        ("header-encoded", "hdr=authorization%3A%20Bearer%20SYNTH_ENC_AUTH_112&ok=1", "SYNTH_ENC_AUTH_112"),
        ("jwt", "token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyMSJ9.SYNTH_JWT_SIG_113 end", "SYNTH_JWT_SIG_113"),
        ("supabase-secret", "sb_secret_SYNTH_SUPABASE_SECRET_114", "SYNTH_SUPABASE_SECRET_114"),
        ("supabase-pub", "sb_publishable_SYNTH_SUPABASE_PUB_115", "SYNTH_SUPABASE_PUB_115"),
        ("supabase-pat", "sbp_SYNTH_SUPABASE_PAT_116", "SYNTH_SUPABASE_PAT_116"),
        ("supabase-env", "SUPABASE_SERVICE_ROLE_KEY=SYNTH_SUPA_ENV_117", "SYNTH_SUPA_ENV_117"),
        ("db-uri-encoded", "postgresql+psycopg2://postgres:p%40ss%3Asynth_118@db.example.local:5432/tripwise", "p%40ss%3Asynth_118"),
    ]
    for label, raw, secret in samples:
        redacted = redact_secrets(raw)
        assert secret not in redacted, f"Failed redacting {label}: {redacted}"
        assert REDACTED_VALUE in redacted, f"Missing redaction marker for {label}"

    # Verify ordinary diagnostics are preserved without corruption.
    ordinary = (
        "Gemini attempt 1/2 ended after 28.23s (model=gemini-3.5-flash, "
        "kind=read_timeout, exc=ReadTimeout) has_gemini_key=True "
        "GEMINI_API_KEY is not configured host=generativelanguage.googleapis.com"
    )
    assert redact_secrets(ordinary) == ordinary

    # Runtime secret values on settings (including URL-encoded variants and DB password) are scrubbed in emitted logs.
    synth_runtime_key = "synth/runtime+secret=value_119"
    synth_db_pass = "synth_db_pw_120"
    monkeypatch.setattr(settings, "TOMTOM_API_KEY", synth_runtime_key)
    monkeypatch.setattr(settings, "DATABASE_URL", f"postgresql://postgres:{synth_db_pass}@db.local:5432/app")

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setLevel(logging.INFO)
    root_logger = logging.getLogger()
    root_logger.addHandler(handler)
    try:
        logging.getLogger("app.custom.diagnostic").warning(
            "raw=%s encoded=%s db_pw=%s",
            synth_runtime_key,
            quote(synth_runtime_key, safe=""),
            synth_db_pass,
        )
    finally:
        root_logger.removeHandler(handler)

    emitted = stream.getvalue()
    assert synth_runtime_key not in emitted
    assert quote(synth_runtime_key, safe="") not in emitted
    assert synth_db_pass not in emitted
    assert emitted.count(REDACTED_VALUE) >= 3


def test_be063_validation_error_hides_input_in_str_and_structured_errors(monkeypatch):
    """R02: Verify hide_input_in_errors=True hides input in str(exc), and verify include_input=False for errors()/json()."""
    for env_key in (
        "DATABASE_URL",
        "SUPABASE_URL",
        "SUPABASE_ANON_KEY",
        "SUPABASE_SERVICE_ROLE_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_MAPS_API_KEY",
        "TOMTOM_API_KEY",
        "OPENWEATHER_API_KEY",
        "JWT_SECRET_KEY",
    ):
        monkeypatch.delenv(env_key, raising=False)

    synth_jwt = "short_synth_jwt_121"
    synth_db = "SYNTH_DB_122"
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            _env_file=None,
            APP_ENV="production",
            DEBUG=False,
            DATABASE_URL=f"postgresql://postgres:{synth_db}@db.example.local:5432/tripwise",
            SUPABASE_URL="https://synth-proj.example.local",
            SUPABASE_ANON_KEY="synth-anon-121",
            SUPABASE_SERVICE_ROLE_KEY="synth-service-121",
            GEMINI_API_KEY="AIzaSySynthValidationKey1234567890",
            JWT_SECRET_KEY=synth_jwt,
            ALLOWED_ORIGINS="https://tripwise.app",
        )
    err = exc_info.value
    # hide_input_in_errors=True strips raw input from formatted str(ValidationError).
    assert synth_jwt not in str(err)
    assert synth_db not in str(err)
    # Pydantic v2 limitation: default err.errors() still contains "input",
    # whereas explicit include_input=False omits it safely.
    assert any("input" in item for item in err.errors())
    safe_errors = err.errors(include_input=False)
    safe_json = err.json(include_input=False)
    assert all("input" not in item for item in safe_errors)
    assert synth_jwt not in safe_json
    assert synth_db not in safe_json


def test_be063_deterministic_retry_budget_clamps_attempt_two_and_stops_when_exhausted(monkeypatch):
    """R03: Deterministically verify Attempt 2 timeout clamping and remaining-budget guard without real sleeps."""
    fake_now = [0.0]
    recorded_post_timeouts: list[httpx.Timeout] = []

    class FakeLoop:
        def time(self) -> float:
            return fake_now[0]

    async def fake_sleep(delay: float):
        fake_now[0] += delay

    orig_client = httpx.AsyncClient

    class InspectingAsyncClient(orig_client):
        async def post(self, url, **kwargs):
            recorded_post_timeouts.append(kwargs["timeout"])
            if len(recorded_post_timeouts) == 1:
                fake_now[0] += 28.0
                raise httpx.ReadTimeout("simulated 28s read timeout")
            resp = _gemini_ok(_draft([_stop("demo-museum")]))
            resp._request = httpx.Request("POST", url)
            return resp

    monkeypatch.setattr(service.settings, "GEMINI_API_KEY", "AIzaSyFakeBudgetTestKey1234567890")
    monkeypatch.setattr(service.asyncio, "get_running_loop", lambda: FakeLoop())
    monkeypatch.setattr(service.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(service.httpx, "AsyncClient", InspectingAsyncClient)

    result = asyncio.run(
        service.generate_plan(
            _smoke_context(),
            allowed_place_ids={"demo-museum"},
            required_place_ids={"demo-museum"},
            expected_days=1,
        )
    )
    assert result.plan is not None
    assert len(recorded_post_timeouts) == 2
    assert recorded_post_timeouts[0].read == 28.0
    # After 28.0s + 0.5s sleep in 45.0s budget, Attempt 2 timeout is clamped to 16.5s.
    assert recorded_post_timeouts[1].read == pytest.approx(16.5, abs=0.01)
    assert recorded_post_timeouts[1].connect == 8.0

    # If Attempt 1 consumes 35.0s, 35.0 + 0.5 + 10.0 > 45.0 -> must NOT retry.
    fake_now[0] = 0.0
    recorded_post_timeouts.clear()

    class ExhaustedBudgetClient(orig_client):
        async def post(self, url, **kwargs):
            recorded_post_timeouts.append(kwargs["timeout"])
            fake_now[0] += 35.0
            raise httpx.ReadTimeout("simulated 35s read timeout")

    monkeypatch.setattr(service.httpx, "AsyncClient", ExhaustedBudgetClient)
    with pytest.raises(HTTPException) as err:
        asyncio.run(
            service.generate_plan(
                _smoke_context(),
                allowed_place_ids={"demo-museum"},
                required_place_ids={"demo-museum"},
                expected_days=1,
            )
        )
    assert err.value.status_code == 503
    assert len(recorded_post_timeouts) == 1


def test_be063_places_service_does_not_chain_raw_httpx_exception(monkeypatch):
    secret_key = "AIzaSyFakePlacesKey123456789012345"
    monkeypatch.setattr(places_service.settings, "GOOGLE_MAPS_API_KEY", secret_key)
    real_client = httpx.AsyncClient

    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    monkeypatch.setattr(
        places_service.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handle), **kwargs),
    )
    with pytest.raises(HTTPException) as err:
        asyncio.run(places_service.search_places("Hồ Xuân Hương"))
    assert err.value.status_code == 502
    assert err.value.__cause__ is None


# 16. BE06.2 business constraints & cancellation behavior ----------------------
def test_be063_budget_cap_and_cancellation_preserved(monkeypatch):
    orig_client = httpx.AsyncClient
    # Budget cap (BE06.2) still rejects stops exceeding remaining activity budget.
    ctx = _smoke_context()
    ctx["remaining_budget_for_activities_vnd"] = 50000.0
    _mock_gemini(monkeypatch, lambda _: _gemini_ok(_draft([_stop("paid-cafe")])))
    with pytest.raises(HTTPException) as err:
        asyncio.run(
            service.generate_plan(
                ctx,
                allowed_place_ids={"demo-museum", "paid-cafe"},
                expected_days=1,
            )
        )
    assert err.value.status_code == 502

    # asyncio.CancelledError propagates cleanly rather than being swallowed as 503.
    class SlowAsyncTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(5)
            return _gemini_ok(_draft([_stop("demo-museum")]))

    async def run_and_cancel():
        monkeypatch.setattr(service.settings, "GEMINI_API_KEY", "AIzaSyFakeCancelTestKey1234567890")
        monkeypatch.setattr(
            service.httpx,
            "AsyncClient",
            lambda **kwargs: orig_client(transport=SlowAsyncTransport(), **kwargs),
        )
        task = asyncio.create_task(
            service.generate_plan(
                _smoke_context(),
                allowed_place_ids={"demo-museum"},
                required_place_ids={"demo-museum"},
                expected_days=1,
            )
        )
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run_and_cancel())


# 17. B9 — Unified default Gemini model alignment & no-automatic-fallback ------
def test_be063_b9_default_model_alignment_isolated_from_local_env(monkeypatch):
    """B9.4: Verify unified default is gemini-3.5-flash-lite independent of local backend/.env."""
    for env_key in (
        "GEMINI_MODEL",
        "GEMINI_API_KEY",
        "DATABASE_URL",
        "SUPABASE_URL",
        "SUPABASE_ANON_KEY",
        "SUPABASE_SERVICE_ROLE_KEY",
        "JWT_SECRET_KEY",
    ):
        monkeypatch.delenv(env_key, raising=False)

    assert DEFAULT_GEMINI_MODEL == "gemini-3.5-flash-lite"
    assert service.GEMINI_MODEL == DEFAULT_GEMINI_MODEL == "gemini-3.5-flash-lite"

    cfg = Settings(_env_file=None)
    assert cfg.GEMINI_MODEL == "gemini-3.5-flash-lite"
    summary = cfg.masked_summary()
    assert summary["gemini_model"] == "gemini-3.5-flash-lite"

    # Explicit environment override and whitespace normalization remain functional.
    monkeypatch.setenv("GEMINI_MODEL", "  gemini-3.5-flash  ")
    override_cfg = Settings(_env_file=None)
    assert override_cfg.GEMINI_MODEL == "gemini-3.5-flash"

    # Blank / whitespace GEMINI_MODEL continues raising ValidationError.
    with pytest.raises(ValidationError, match="GEMINI_MODEL"):
        Settings(_env_file=None, GEMINI_MODEL="   ")

    # Safe configuration diagnostics report effective model without leaking synthetic secrets.
    diag_cfg = Settings(
        _env_file=None,
        GEMINI_MODEL="gemini-3.5-flash-lite",
        GEMINI_API_KEY="AIzaSySynthB9DiagSecret1234567890",
        JWT_SECRET_KEY="synth-b9-jwt-secret-key-must-not-leak",
    )
    diag_summary = diag_cfg.masked_summary()
    assert diag_summary["gemini_model"] == "gemini-3.5-flash-lite"
    assert diag_summary["has_gemini_key"] is True
    assert "AIzaSySynthB9DiagSecret1234567890" not in str(diag_summary)
    assert "synth-b9-jwt-secret-key-must-not-leak" not in str(diag_summary)


def test_be063_b9_default_model_request_uses_thinking_config_and_no_model_fallback_on_failure(monkeypatch):
    """B9.4: Default model sends Gemini 3 thinkingConfig; upstream failures never auto-switch models."""
    monkeypatch.setattr(service.settings, "GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
    seen_paths: list[str] = []
    seen_thinking: list[object] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        body = json.loads(request.content)
        seen_thinking.append(body["generationConfig"].get("thinkingConfig"))
        return _gemini_ok(_draft([_stop("demo-museum")]))

    _mock_gemini(monkeypatch, ok_handler)
    result = asyncio.run(
        service.generate_plan(
            _smoke_context(),
            allowed_place_ids={"demo-museum"},
            required_place_ids={"demo-museum"},
            expected_days=1,
        )
    )
    assert result.plan is not None
    assert seen_paths == ["/v1beta/models/gemini-3.5-flash-lite:generateContent"]
    assert seen_thinking == [{"thinkingLevel": "LOW"}]

    # On upstream 503 failure (both initial and retry), requests stay strictly on the configured model.
    retry_paths: list[str] = []

    async def fake_sleep(_delay: float):
        return None

    def failing_503_handler(request: httpx.Request) -> httpx.Response:
        retry_paths.append(request.url.path)
        return httpx.Response(503, json={"error": {"code": 503, "status": "UNAVAILABLE"}})

    monkeypatch.setattr(service.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(service.settings, "GEMINI_MODEL", "gemini-3.5-flash")
    _mock_gemini(monkeypatch, failing_503_handler)
    with pytest.raises(HTTPException) as err:
        asyncio.run(
            service.generate_plan(
                _smoke_context(),
                allowed_place_ids={"demo-museum"},
                required_place_ids={"demo-museum"},
                expected_days=1,
            )
        )
    assert err.value.status_code == 503
    assert retry_paths == [
        "/v1beta/models/gemini-3.5-flash:generateContent",
        "/v1beta/models/gemini-3.5-flash:generateContent",
    ]

    # On upstream 404 (e.g. retired model), fails fast with 502 and never switches to another model.
    not_found_paths: list[str] = []

    def failing_404_handler(request: httpx.Request) -> httpx.Response:
        not_found_paths.append(request.url.path)
        return httpx.Response(404, json={"error": {"code": 404, "status": "NOT_FOUND"}})

    monkeypatch.setattr(service.settings, "GEMINI_MODEL", "gemini-2.5-flash")
    _mock_gemini(monkeypatch, failing_404_handler)
    with pytest.raises(HTTPException) as err_404:
        asyncio.run(
            service.generate_plan(
                _smoke_context(),
                allowed_place_ids={"demo-museum"},
                required_place_ids={"demo-museum"},
                expected_days=1,
            )
        )
    assert err_404.value.status_code == 502
    assert not_found_paths == ["/v1beta/models/gemini-2.5-flash:generateContent"]
