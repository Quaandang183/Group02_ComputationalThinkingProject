"""Isolated regression tests for OpenWeather service (no real API keys or network)."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone

import httpx
import pytest

from app.modules.planning.checklist_generator import DayForecast, generate_checklist
from app.modules.tool_usage import weather_service as weather

DALAT = (11.9404, 108.4583)


@pytest.fixture(autouse=True)
def offline_key(monkeypatch):
    monkeypatch.setattr(weather.settings, "OPENWEATHER_API_KEY", "")


@pytest.fixture
def mock_http(monkeypatch):
    original = httpx.AsyncClient
    calls: list[httpx.Request] = []

    def install(handler):
        def handle(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return handler(request)

        def client(*args, **kwargs):
            return original(*args, transport=httpx.MockTransport(handle), **kwargs)

        monkeypatch.setattr(weather.httpx, "AsyncClient", client)
        return calls

    return install


def _ts(year: int, month: int, day: int, hour: int, minute: int = 0) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=timezone.utc).timestamp())


def test_tc13_weather_success_groups_by_vietnam_local_date_and_pop_once(monkeypatch, mock_http):
    monkeypatch.setattr(weather.settings, "OPENWEATHER_API_KEY", "fake-owm-key")
    # 2026-12-24 18:00 UTC == 2026-12-25 01:00 +07:00 (must be grouped into 2026-12-25, NOT Dec 24!)
    # 2026-12-25 09:00 UTC == 2026-12-25 16:00 +07:00
    payload = {
        "list": [
            {
                "dt": _ts(2026, 12, 24, 18, 0),
                "main": {"temp": 14.2},
                "pop": 0.25,
                "weather": [{"description": "trời lạnh"}],
            },
            {
                "dt": _ts(2026, 12, 25, 9, 0),
                "main": {"temp": 23.6},
                "pop": 0.85,
                "weather": [{"description": "mưa rào"}],
            },
        ]
    }
    calls = mock_http(lambda req: httpx.Response(200, json=payload))

    res = asyncio.run(weather.get_daily_forecast(*DALAT, date(2026, 12, 24), date(2026, 12, 25)))
    assert len(calls) == 1
    assert len(res) == 2

    # Dec 24 has no local entries -> unavailable, NEVER borrows Dec 25's data.
    assert res[0]["date"] == "2026-12-24"
    assert res[0]["available"] is False
    assert res[0]["rain_probability_percent"] is None

    # Dec 25 has both entries; pop 0.85 -> 85.0 (converted once, never 8500).
    assert res[1]["date"] == "2026-12-25"
    assert res[1]["available"] is True
    assert res[1]["rain_probability_percent"] == 85.0
    assert res[1]["min_temperature_c"] == 14.2
    assert res[1]["max_temperature_c"] == 23.6
    assert "mưa rào" in res[1]["summary"]

    # Must remain compatible with DayForecast & checklist_generator (PR #34 lists exact missing dates).
    models = [DayForecast.model_validate({k: v for k, v in d.items() if k in DayForecast.model_fields}) for d in res]
    checklist = generate_checklist([date(2026, 12, 24), date(2026, 12, 25)], models, destination_city="Đà Lạt")
    assert "Áo mưa hoặc ô gấp" in checklist
    assert "Kiểm tra lại dự báo thời tiết: 24/12/2026" in checklist
    assert not any("25/12/2026" in item for item in checklist)


def test_missing_api_key_returns_unavailable_without_network(mock_http):
    calls = mock_http(lambda req: pytest.fail("Unexpected network call without OPENWEATHER_API_KEY"))
    res = asyncio.run(weather.get_daily_forecast(*DALAT, date(2026, 12, 25), date(2026, 12, 26)))
    assert not calls
    assert len(res) == 2
    for day in res:
        assert day["available"] is False
        assert day["rain_probability_percent"] is None
        assert "min_temperature_c" not in day


def test_tc14_weather_timeout_returns_unavailable_and_masks_key(monkeypatch, mock_http, caplog):
    secret = "super-secret-owm-key-999"
    monkeypatch.setattr(weather.settings, "OPENWEATHER_API_KEY", secret)

    def timeout(req: httpx.Request):
        raise httpx.ReadTimeout(f"timeout for {req.url}", request=req)

    mock_http(timeout)
    res = asyncio.run(weather.get_daily_forecast(*DALAT, date(2026, 12, 25), date(2026, 12, 25)))
    assert len(res) == 1
    assert res[0]["date"] == "2026-12-25"
    assert res[0]["available"] is False
    assert res[0]["rain_probability_percent"] is None
    assert secret not in caplog.text
    assert secret not in str(res)


@pytest.mark.parametrize("status_code", [401, 429, 500, 503])
def test_weather_http_errors_and_rate_limit(monkeypatch, mock_http, caplog, status_code):
    secret = "owm-secret-http-test"
    monkeypatch.setattr(weather.settings, "OPENWEATHER_API_KEY", secret)
    mock_http(lambda req: httpx.Response(status_code, json={"message": "error"}))

    res = asyncio.run(weather.get_daily_forecast(*DALAT, date(2026, 12, 25), date(2026, 12, 25)))
    assert res[0]["available"] is False
    assert res[0]["rain_probability_percent"] is None
    assert secret not in caplog.text


def test_weather_invalid_json_or_schema_returns_unavailable(monkeypatch, mock_http):
    monkeypatch.setattr(weather.settings, "OPENWEATHER_API_KEY", "fake-owm-key")
    mock_http(lambda req: httpx.Response(200, content=b"not-json"))
    res = asyncio.run(weather.get_daily_forecast(*DALAT, date(2026, 12, 25), date(2026, 12, 25)))
    assert res[0]["available"] is False
    assert res[0]["rain_probability_percent"] is None

    mock_http(lambda req: httpx.Response(200, json={"unexpected": True}))
    res2 = asyncio.run(weather.get_daily_forecast(*DALAT, date(2026, 12, 25), date(2026, 12, 25)))
    assert res2[0]["available"] is False
    assert res2[0]["rain_probability_percent"] is None


def test_tc15_day_out_of_forecast_range_never_borrows_other_day(monkeypatch, mock_http):
    monkeypatch.setattr(weather.settings, "OPENWEATHER_API_KEY", "fake-owm-key")
    payload = {
        "list": [
            {"dt": _ts(2026, 12, 20, 5, 0), "main": {"temp": 20.0}, "pop": 0.1, "weather": [{"description": "nắng nhẹ"}]},
        ]
    }
    mock_http(lambda req: httpx.Response(200, json=payload))

    res = asyncio.run(weather.get_daily_forecast(*DALAT, date(2026, 12, 20), date(2026, 12, 25)))
    assert len(res) == 6
    assert res[0]["available"] is True
    assert res[0]["rain_probability_percent"] == 10.0
    for out_of_range in res[1:]:
        assert out_of_range["available"] is False
        assert out_of_range["rain_probability_percent"] is None


def test_distinguish_zero_rain_vs_missing_pop_vs_missing_day(monkeypatch, mock_http):
    monkeypatch.setattr(weather.settings, "OPENWEATHER_API_KEY", "fake-owm-key")
    payload = {
        "list": [
            # Day 1: explicit pop == 0.0 -> rain_probability_percent == 0.0
            {"dt": _ts(2026, 12, 25, 4, 0), "main": {"temp": 22.0}, "pop": 0, "weather": [{"description": "trời quang"}]},
            # Day 2: pop omitted -> rain_probability_percent MUST be None (NOT 0!)
            {"dt": _ts(2026, 12, 26, 4, 0), "main": {"temp": 21.0}, "weather": [{"description": "có mây"}]},
            # Day 3: missing completely -> available False, rain_probability_percent None
        ]
    }
    mock_http(lambda req: httpx.Response(200, json=payload))

    res = asyncio.run(weather.get_daily_forecast(*DALAT, date(2026, 12, 25), date(2026, 12, 27)))
    assert res[0]["available"] is True
    assert res[0]["rain_probability_percent"] == 0.0

    assert res[1]["available"] is True
    assert res[1]["rain_probability_percent"] is None
    assert res[1]["min_temperature_c"] == 21.0

    assert res[2]["available"] is False
    assert res[2]["rain_probability_percent"] is None


def test_invalid_inputs_rejected():
    for bad_lat, bad_lng in [(91, 108), (11, 181), (float("nan"), 108), (11, float("inf")), (True, 108)]:
        with pytest.raises(ValueError):
            asyncio.run(weather.get_daily_forecast(bad_lat, bad_lng, date(2026, 12, 25), date(2026, 12, 25)))
    with pytest.raises(ValueError):
        asyncio.run(weather.get_daily_forecast(*DALAT, date(2026, 12, 26), date(2026, 12, 25)))
    with pytest.raises(ValueError):
        asyncio.run(weather.get_daily_forecast(*DALAT, date(2026, 12, 1), date(2026, 12, 20)))
