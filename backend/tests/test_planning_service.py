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


@pytest.mark.parametrize("raw_response, expected_reason", [
    (httpx.Response(200, json=["not-an-object"]), "GEMINI_NON_OBJECT_PAYLOAD"),
    (httpx.Response(200, json={"candidates": []}), "GEMINI_NO_CANDIDATES"),
    (httpx.Response(200, json={"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": "{}"}]}}]}), "GEMINI_UNFINISHED_DRAFT"),
    (httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {}}]}), "GEMINI_MISSING_CONTENT_PARTS"),
    (httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"thought": True, "text": "only thought"}]}}]}), "GEMINI_EMPTY_TEXT"),
    (_gemini("{broken-json"), "INVALID_JSON_SYNTAX"),
    (_gemini({"status": "draft", "plan": None, "failure": None}), "SCHEMA_VALIDATION_FAILED"),
    (_gemini(_draft([_stop("p0", "13:00", "14:00")], [_stop("p1")])), "WRONG_DAY_COUNT"),
    (_gemini(_draft([_stop("SECRET_UNTRUSTED_ID_XYZ", "13:00", "14:00")], [_stop("p1")], [_stop("p2")])), "DISALLOWED_OR_EXCLUDED_PLACE"),
    (_gemini(_draft([_stop("p0", "13:00", "14:00"), _stop("p0", "15:00", "16:00")], [_stop("p1")], [_stop("p2")])), "DUPLICATE_PLACE_SAME_DAY"),
    (_gemini(_draft([_stop("p0", "13:00", "14:00")], [_stop("p0")], [_stop("p2")])), "DUPLICATE_PLACE_ACROSS_DAYS"),
    (_gemini(_draft([_stop("p0", "08:00", "09:00")], [_stop("p1")], [_stop("p2")])), "OUTSIDE_ACTIVITY_WINDOW"),
], ids=[
    "non-object", "no-candidates", "unfinished", "missing-parts", "empty-text",
    "invalid-json", "schema-failed", "wrong-day-count", "disallowed-place",
    "dup-same-day", "dup-across-days", "outside-window",
])
def test_validation_502_emits_sanitized_reason_codes_without_leaking_secrets(
    monkeypatch, caplog, raw_response, expected_reason,
):
    import logging

    secret_key = "SUPER_SECRET_GEMINI_API_KEY_DO_NOT_LOG"
    monkeypatch.setattr(service.settings, "GEMINI_API_KEY", secret_key)
    client = httpx.AsyncClient
    monkeypatch.setattr(service.httpx, "AsyncClient", lambda **kwargs: client(
        transport=httpx.MockTransport(lambda _: raw_response), **kwargs,
    ))
    context = _trip()
    context["user_notes"] = "PRIVATE_USER_NOTE_SHOULD_NOT_LEAK"

    with caplog.at_level(logging.WARNING, logger=service.__name__):
        with pytest.raises(HTTPException) as err:
            asyncio.run(service.generate_plan(context, allowed_place_ids={"p0", "p1", "p2", "p3"}, expected_days=3))

    assert err.value.status_code == 502
    assert err.value.__cause__ is None
    assert isinstance(err.value.detail, dict)
    assert err.value.detail["code"] == "GEMINI_PLAN_VALIDATION_FAILED"
    assert err.value.detail["reason_code"] == expected_reason
    assert err.value.detail["message"] == "Gemini trả về lịch trình không hợp lệ."
    assert f"reason_code={expected_reason}" in caplog.text
    combined_text = caplog.text + json.dumps(err.value.detail, ensure_ascii=False)
    for forbidden in (secret_key, "SECRET_UNTRUSTED_ID_XYZ", "PRIVATE_USER_NOTE_SHOULD_NOT_LEAK"):
        assert forbidden not in combined_text


def test_validation_502_reason_codes_for_missing_required_opening_hours_and_budget(monkeypatch, caplog):
    import logging

    base_places = [
        {"id": "p_open", "name": "Dinh III", "open_time": "07:00", "close_time": "17:30",
         "category": "Văn hóa", "verification_status": "verified", "ticket_price": 40000},
        {"id": "p_pricey", "name": "Show VIP", "open_time": "07:00", "close_time": "22:00",
         "category": "Văn hóa", "verification_status": "verified", "ticket_price": 500000},
    ]
    windows = [{"day_number": 1, "start_time": "07:00", "end_time": "22:00"}]

    # 1. MISSING_REQUIRED_PLACE
    current_payload = {"resp": _gemini(_draft([_stop("p_open", "09:00", "10:00")]))}
    _mock(monkeypatch, lambda _: current_payload["resp"])
    with caplog.at_level(logging.WARNING, logger=service.__name__):
        with pytest.raises(HTTPException) as err_req:
            asyncio.run(service.generate_plan(
                {"places": base_places, "activity_windows": windows},
                allowed_place_ids={"p_open", "p_pricey"}, required_place_ids={"p_pricey"}, expected_days=1,
            ))
    assert err_req.value.status_code == 502
    assert err_req.value.detail["reason_code"] == "MISSING_REQUIRED_PLACE"

    # 2. OUTSIDE_OPENING_HOURS
    current_payload["resp"] = _gemini(_draft([_stop("p_open", "16:30", "18:00")]))
    with caplog.at_level(logging.WARNING, logger=service.__name__):
        with pytest.raises(HTTPException) as err_hours:
            asyncio.run(service.generate_plan(
                {"places": base_places, "activity_windows": windows},
                allowed_place_ids={"p_open", "p_pricey"}, expected_days=1,
            ))
    assert err_hours.value.status_code == 502
    assert err_hours.value.detail["reason_code"] == "OUTSIDE_OPENING_HOURS"

    # 3. EXCEEDS_ACTIVITY_BUDGET
    current_payload["resp"] = _gemini(_draft([_stop("p_pricey", "09:00", "10:00")]))
    with caplog.at_level(logging.WARNING, logger=service.__name__):
        with pytest.raises(HTTPException) as err_budget:
            asyncio.run(service.generate_plan(
                {"places": base_places, "activity_windows": windows, "total_budget_vnd": 100000, "party_size": 1},
                allowed_place_ids={"p_open", "p_pricey"}, expected_days=1,
            ))
    assert err_budget.value.status_code == 502
    assert err_budget.value.detail["reason_code"] == "EXCEEDS_ACTIVITY_BUDGET"


def test_slash_delimited_lodging_deprioritized_and_repeatable_across_days_only(monkeypatch):
    from app.modules.recommendation.reranker import can_repeat_across_days, shortlist_plan_places

    # Slash-delimited and compound catalog stays must be recognized without false positives.
    for cat in (
        "Lưu trú / Khách sạn",
        "Stay / 5-Star Eco Lake Resort",
        "Stay / Boutique Glass Homestay",
        "Stay / Vintage French Villa",
        "Stay / Eco Mountain Resort & Bungalow",
        "Stay / Lakeside Valley Cabin",
        "Homestay",
        "hotel",
    ):
        assert can_repeat_across_days({"category": cat}) is True, cat

    for non_lodging in (
        {"category": "villages"},
        {"category": "Văn hóa / Di tích"},
        {"category": "Ẩm thực / Nhà hàng"},
        {"category": "Cafe / Check-in"},
        {"category": "Cafe / Hotel-themed Cafe"},
        {"category": "Museum / Historic Villa"},
        {"category": "Restaurant near resort"},
        {"category": "Camping"},
        {"category": "culture", "repeatable_across_days": True},
    ):
        assert can_repeat_across_days(non_lodging) is False, non_lodging

    # Under hotel-anchored coordinates, non-required lodging stays deprioritized behind sightseeing.
    places = [
        {"id": "plc_hotel", "name": "Khách sạn Trung tâm", "category": "Lưu trú / Khách sạn",
         "latitude": 11.9410, "longitude": 108.4368, "open_time": "00:00", "close_time": "23:59",
         "ticket_price": 650000, "rating_score": 4.5, "verification_status": "verified"},
        {"id": "plc_sight", "name": "Hồ Xuân Hương", "category": "Thiên nhiên",
         "latitude": 11.9404, "longitude": 108.4428, "open_time": "05:00", "close_time": "22:00",
         "ticket_price": 0, "rating_score": 4.8, "verification_status": "verified"},
        {"id": "plc_cafe", "name": "Túi Mơ To", "category": "Cà phê",
         "latitude": 11.9478, "longitude": 108.4712, "open_time": "07:45", "close_time": "21:30",
         "ticket_price": 65000, "rating_score": 4.8, "verification_status": "verified"},
    ]
    windows_raw = [
        {"day_number": 2, "start_time": "06:30", "end_time": "14:00"},
        {"day_number": 2, "start_time": "14:45", "end_time": "24:00"},
        {"day_number": 3, "start_time": "00:00", "end_time": "11:15"},
    ]
    shortlist = shortlist_plan_places(
        {"places": places, "location_anchor": {"latitude": 11.9410, "longitude": 108.4368}},
        {"plc_hotel", "plc_sight", "plc_cafe"},
        set(),
        3,
        {2: [(390, 840), (885, 1440)], 3: [(0, 675)]},
    )
    assert shortlist[0]["id"] != "plc_hotel"
    hotel_entry = next(p for p in shortlist if p["id"] == "plc_hotel")
    assert hotel_entry.get("repeatable_across_days") is True

    # Cross-day repeat of slash-delimited lodging succeeds; same-day duplicate still fails with 502!
    ctx = {
        "places": places,
        "location_anchor": {"latitude": 11.9410, "longitude": 108.4368},
        "transport_only_days": [1],
        "activity_windows": windows_raw,
        "logistics_summary": {"accommodations": [{"place_id": "plc_hotel", "booking_status": "PENDING"}]},
    }
    cross_day_draft = {
        "status": "draft",
        "failure": None,
        "plan": {
            "days": [
                {"day_number": 1, "stops": []},
                {"day_number": 2, "stops": [_stop("plc_sight", "08:30", "10:00"), _stop("plc_hotel", "15:15", "16:15")]},
                {"day_number": 3, "stops": [_stop("plc_hotel", "08:00", "09:00"), _stop("plc_cafe", "09:30", "10:30")]},
            ]
        },
    }
    current_draft = {"payload": cross_day_draft}
    _mock(monkeypatch, lambda _: _gemini(current_draft["payload"]))
    ok = asyncio.run(service.generate_plan(ctx, allowed_place_ids={"plc_hotel", "plc_sight", "plc_cafe"}, expected_days=3))
    assert len(ok.plan.days) == 3

    same_day_dup_draft = {
        "status": "draft",
        "failure": None,
        "plan": {
            "days": [
                {"day_number": 1, "stops": []},
                {"day_number": 2, "stops": [_stop("plc_hotel", "08:30", "09:30"), _stop("plc_hotel", "15:15", "16:15")]},
                {"day_number": 3, "stops": [_stop("plc_cafe", "09:30", "10:30")]},
            ]
        },
    }
    current_draft["payload"] = same_day_dup_draft
    with pytest.raises(HTTPException) as err_same_day:
        asyncio.run(service.generate_plan(ctx, allowed_place_ids={"plc_hotel", "plc_sight", "plc_cafe"}, expected_days=3))
    assert err_same_day.value.status_code == 502
    assert err_same_day.value.detail["reason_code"] == "DUPLICATE_PLACE_SAME_DAY"


def test_sanitized_metadata_masks_secret_field_names_and_unexpected_finish_reason(monkeypatch, caplog):
    import logging

    secret_field_top = "SECRET_TOP_FIELD_TOKEN_999"
    secret_field_nested = "SECRET_NESTED_FIELD_TOKEN_888"
    secret_finish = "SECRET_UNEXPECTED_FINISH_REASON_777"

    state = {"resp": None}
    _mock(monkeypatch, lambda _: state["resp"])
    context = _trip()

    # 1. Top-level extra_forbidden secret field name must be masked as <unknown_field>
    state["resp"] = _gemini({
        "status": "draft",
        "failure": None,
        "plan": {"days": [{"day_number": 1, "stops": [_stop("p0", "13:00", "14:00")]}]},
        secret_field_top: "value",
    })
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=service.__name__):
        with pytest.raises(HTTPException) as err_top:
            asyncio.run(service.generate_plan(context, allowed_place_ids={"p0", "p1", "p2"}, expected_days=3))
    assert err_top.value.status_code == 502
    assert err_top.value.detail["reason_code"] == "SCHEMA_VALIDATION_FAILED"
    assert "first_loc=<unknown_field>" in caplog.text
    assert secret_field_top not in caplog.text
    assert secret_field_top not in json.dumps(err_top.value.detail, ensure_ascii=False)

    # 2. Nested extra_forbidden secret field name inside stop must keep known path prefix and mask only unknown key
    bad_stop = {**_stop("p0", "13:00", "14:00"), secret_field_nested: "value"}
    state["resp"] = _gemini(_draft([bad_stop], [_stop("p1")], [_stop("p2")]))
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=service.__name__):
        with pytest.raises(HTTPException) as err_nested:
            asyncio.run(service.generate_plan(context, allowed_place_ids={"p0", "p1", "p2"}, expected_days=3))
    assert err_nested.value.status_code == 502
    assert err_nested.value.detail["reason_code"] == "SCHEMA_VALIDATION_FAILED"
    assert "first_loc=plan.days.0.stops.0.<unknown_field>" in caplog.text
    assert secret_field_nested not in caplog.text
    assert secret_field_nested not in json.dumps(err_nested.value.detail, ensure_ascii=False)

    # 3. Unexpected provider finishReason must be replaced with UNKNOWN_FINISH_REASON in both log lines and exception
    state["resp"] = httpx.Response(200, json={
        "candidates": [{"finishReason": secret_finish, "content": {"parts": [{"text": "{}"}]}}]
    })
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=service.__name__):
        with pytest.raises(HTTPException) as err_fin:
            asyncio.run(service.generate_plan(context, allowed_place_ids={"p0", "p1", "p2"}, expected_days=3))
    assert err_fin.value.status_code == 502
    assert err_fin.value.detail["reason_code"] == "GEMINI_UNFINISHED_DRAFT"
    assert "finish_reason=UNKNOWN_FINISH_REASON" in caplog.text
    assert secret_finish not in caplog.text
    assert secret_finish not in json.dumps(err_fin.value.detail, ensure_ascii=False)
