"""Exercise Gemini's REST contract and local validation without network access."""

import asyncio
import copy
import json
import os

import httpx
import pytest
from fastapi import HTTPException

from app.modules.planning import planning_service as service


def _stop(pid, start="09:15", end="10:00"):
    return {"place_id": pid, "start_time": start, "end_time": end, "ai_reason": "Phù hợp khung giờ."}


def _draft(*days):
    return {"status": "draft", "failure": None, "plan": {"days": [
        {"day_number": n, "stops": list(stops)} for n, stops in enumerate(days, 1)
    ]}}


def _gemini(payload):
    return httpx.Response(200, json={"candidates": [{
        "finishReason": "STOP",
        "content": {"parts": [{"thought": True, "text": "ignored"},
                              {"text": payload if isinstance(payload, str) else json.dumps(payload)}]},
    }]})


def _mock(monkeypatch, handler):
    monkeypatch.setattr(service.settings, "GEMINI_API_KEY", "mock-test-key")
    client = httpx.AsyncClient
    monkeypatch.setattr(service.httpx, "AsyncClient", lambda **kwargs: client(
        transport=httpx.MockTransport(handler), **kwargs,
    ))


def _trip():
    places = [{"id": f"p{n}", "name": f"Điểm {n}", "open_time": "07:00", "close_time": "21:00",
               "category": "culture", "verification_status": "verified", "ticket_price": 0}
              for n in range(18)]
    return {"places": places, "activity_windows": [
        {"day_number": 1, "start_time": "13:00", "end_time": "20:00"},
        {"day_number": 2, "start_time": "07:00", "end_time": "21:00"},
        {"day_number": 3, "start_time": "07:00", "end_time": "10:00"},
    ]}


def test_gemini_contract_shortlist_and_three_day_trip(monkeypatch):
    context = _trip()
    context["places"] += [
        {"id": "closed", "open_time": "06:00", "close_time": "06:30"},
        {"id": "unverified", "verification_status": "unverified"},
        {"id": "bus", "category": "bus"},
    ]
    original = copy.deepcopy(context)

    expected_model = getattr(service.settings, "GEMINI_MODEL", "") or service.GEMINI_MODEL

    def handle(request):
        assert request.url.path == f"/v1beta/models/{expected_model}:generateContent"
        body = json.loads(request.content)
        config = body["generationConfig"]
        assert config["responseMimeType"] == "application/json"
        assert config["responseJsonSchema"]["properties"]["status"]["enum"] == ["draft", "no_plan"]
        data = json.loads(body["contents"][0]["parts"][0]["text"])
        ids = {p["id"] for p in data["places"]}
        assert len(ids) < len(context["places"]) and not ids.intersection({"p4", "closed", "unverified", "bus"})
        assert data["activity_windows"] == context["activity_windows"]
        return _gemini(_draft([_stop("p17", "13:30", "14:15")], [_stop("p0")], [_stop("p1")]))

    _mock(monkeypatch, handle)
    result = asyncio.run(service.generate_plan(
        context, allowed_place_ids={p["id"] for p in context["places"]},
        required_place_ids={"p17"}, excluded_place_ids={"p4"}, expected_days=3,
    ))
    assert result.plan.days[0].stops[0].place_id == "p17"
    assert context == original


@pytest.mark.parametrize("payload", [
    "{broken",
    _draft([_stop("outside")], [_stop("p1")], [_stop("p2")]),
    _draft([_stop("p0", "13:00", "14:00")], [_stop("p0")], [_stop("p2")]),
    _draft([_stop("p0")], [_stop("p1")], [_stop("p2")]),
    _draft([_stop("p0", "13:00", "14:00"), _stop("p1", "13:30", "14:30")], [_stop("p2")], [_stop("p3")]),
], ids=["invalid-json", "unknown-id", "duplicate", "out-of-window", "overlap"])
def test_rejects_invalid_model_answers_without_retry(monkeypatch, payload):
    attempts = []

    def handle(request):
        attempts.append(request)
        return _gemini(payload)

    _mock(monkeypatch, handle)
    context = _trip()
    with pytest.raises(HTTPException) as err:
        asyncio.run(service.generate_plan(context, allowed_place_ids={"p0", "p1", "p2", "p3"}, expected_days=3))
    assert err.value.status_code == 502 and len(attempts) == 1


def test_explicit_catalog_hub_can_repeat_across_days(monkeypatch):
    context = _trip()
    context["places"][0]["kind"] = "hub"
    payload = _draft([_stop("p0", "13:00", "14:00")], [_stop("p0")], [_stop("p1")])
    _mock(monkeypatch, lambda _: _gemini(payload))
    result = asyncio.run(service.generate_plan(context, allowed_place_ids={"p0", "p1"}, expected_days=3))
    assert len(result.plan.days) == 3


@pytest.mark.parametrize("mode, code, expected_calls", [
    ("timeout", 503, 2), ("rate-limit", 429, 2), ("retry-later", 429, 1),
])
def test_transient_errors_have_bounded_retries(monkeypatch, mode, code, expected_calls):
    attempts = []
    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)

    def handle(request):
        attempts.append(request)
        if mode == "timeout":
            raise httpx.ReadTimeout("mock timeout", request=request)
        return httpx.Response(429, headers={"Retry-After": "10" if mode == "retry-later" else "1"})

    monkeypatch.setattr(service.asyncio, "sleep", sleep)
    _mock(monkeypatch, handle)
    with pytest.raises(HTTPException) as err:
        asyncio.run(service.generate_plan(_trip(), allowed_place_ids={"p0"}, expected_days=3))
    assert err.value.status_code == code and len(attempts) == expected_calls
    assert len(sleeps) == expected_calls - 1


@pytest.mark.skipif(os.getenv("TRIPWISE_GEMINI_LIVE") != "1", reason="Requires an approved Gemini environment")
def test_live_gemini_structured_output():
    if not (service.settings.GEMINI_API_KEY or "").strip():
        pytest.fail("Gemini API key is not configured.", pytrace=False)
    result = asyncio.run(service.generate_plan({
        "places": [{"id": "demo-museum", "name": "Demo Museum", "category": "museum",
                    "verification_status": "verified", "open_time": "09:00",
                    "close_time": "17:00", "ticket_price": 0, "avg_duration_mins": 60}],
        "activity_windows": [{"day_number": 1, "start_time": "10:00", "end_time": "12:00"}],
    }, allowed_place_ids={"demo-museum"}, required_place_ids={"demo-museum"}, expected_days=1))
    assert result.plan and result.plan.days[0].stops[0].place_id == "demo-museum"


@pytest.mark.parametrize("invalid_windows", [
    [{"day_number": 2, "start_time": "10:00", "end_time": "12:00"}],
    [{"day_number": 1, "start_time": "10:00", "end_time": "12:00"},
     {"day_number": 1, "start_time": "11:00", "end_time": "13:00"}],
    [{"day_number": 4, "start_time": "10:00", "end_time": "12:00"}],
])
def test_invalid_activity_windows_do_not_call_gemini(monkeypatch, invalid_windows):
    context = _trip()
    context["activity_windows"] = invalid_windows
    _mock(monkeypatch, lambda _: pytest.fail("Invalid windows should not call Gemini"))
    with pytest.raises(HTTPException) as err:
        asyncio.run(service.generate_plan(context, allowed_place_ids={"p0"}, expected_days=3))
    assert err.value.status_code == 422


def test_model_configuration_and_legacy_caller(monkeypatch):
    class SettingsStub:
        GEMINI_API_KEY = "mock"
        GEMINI_MODEL = "configured-model"

    def handle(request):
        assert request.url.path.endswith("/configured-model:generateContent")
        return _gemini(_draft([_stop("p0")]))

    _mock(monkeypatch, handle)
    monkeypatch.setattr(service, "settings", SettingsStub())
    context = _trip()
    result = asyncio.run(service.generate_plan({"places": context["places"]},
                                               allowed_place_ids={"p0"}, expected_days=1))
    assert result.plan.days[0].stops[0].place_id == "p0"


def test_model_fallback_when_settings_model_empty(monkeypatch):
    class EmptyModelStub:
        GEMINI_API_KEY = "mock"
        GEMINI_MODEL = ""

    def handle_fallback(request):
        assert request.url.path == f"/v1beta/models/{service.GEMINI_MODEL}:generateContent"
        return _gemini(_draft([_stop("p0")]))

    _mock(monkeypatch, handle_fallback)
    monkeypatch.setattr(service, "settings", EmptyModelStub())
    context = _trip()
    fallback_result = asyncio.run(service.generate_plan({"places": context["places"]},
                                                        allowed_place_ids={"p0"}, expected_days=1))
    assert fallback_result.plan.days[0].stops[0].place_id == "p0"
