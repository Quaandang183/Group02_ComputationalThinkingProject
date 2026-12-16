"""Routing regression tests using mocked HTTP responses (no API keys or network)."""
import asyncio
import json

import httpx
import pytest
from fastapi import HTTPException

from app.modules.tool_usage import maps_service as maps

ORIGIN = (11.9404, 108.4583)
DESTINATION = (11.9560, 108.4380)
NORMAL = {
    "lengthInMeters": 4928,
    "travelTimeInSeconds": 728,
    "trafficDelayInSeconds": 0,
    "noTrafficTravelTimeInSeconds": 728,
    "historicTrafficTravelTimeInSeconds": 728,
    "liveTrafficIncidentsTravelTimeInSeconds": 728,
}


@pytest.fixture(autouse=True)
def offline_keys(monkeypatch):
    monkeypatch.setattr(maps.settings, "GOOGLE_MAPS_API_KEY", "")
    monkeypatch.setattr(maps.settings, "TOMTOM_API_KEY", "")


@pytest.fixture
def mock_http(monkeypatch):
    original = httpx.AsyncClient
    calls = []

    def install(handler):
        def handle(request):
            calls.append(request)
            return handler(request)

        def client(*args, **kwargs):
            return original(*args, transport=httpx.MockTransport(handle), **kwargs)

        monkeypatch.setattr(maps.httpx, "AsyncClient", client)
        return calls

    return install


def route(mode="driving"):
    return asyncio.run(maps.get_route(ORIGIN, DESTINATION, mode))


def tomtom_response(summary):
    return httpx.Response(200, json={"routes": [{"summary": summary}]})


def test_tomtom_dalat_example(monkeypatch, mock_http):
    monkeypatch.setattr(maps.settings, "TOMTOM_API_KEY", "fake-tomtom")
    calls = mock_http(lambda req: tomtom_response(NORMAL))
    assert route() == {
        "distance_km": 4.93, "duration_mins": 13,
        "source": "tomtom_routes", "verified": True,
        "traffic_status": "NORMAL", "traffic_delay_mins": 0,
    }
    assert len(calls) == 1
    assert calls[0].url.host == "api.tomtom.com"
    assert calls[0].url.params["traffic"] == "true"
    assert calls[0].url.params["computeTravelTimeFor"] == "all"


@pytest.mark.parametrize("delay,baseline,status", [
    (600, 1200, "HEAVY"), (599, 1200, "NORMAL"),
    (600, 3000, "NORMAL"), (0, 728, "NORMAL"),
])
def test_traffic_threshold(monkeypatch, mock_http, delay, baseline, status):
    monkeypatch.setattr(maps.settings, "TOMTOM_API_KEY", "fake-tomtom")
    summary = NORMAL | {"travelTimeInSeconds": baseline + delay,
                        "trafficDelayInSeconds": delay,
                        "noTrafficTravelTimeInSeconds": baseline,
                        "liveTrafficIncidentsTravelTimeInSeconds": baseline + delay}
    mock_http(lambda req: tomtom_response(summary))
    assert route()["traffic_status"] == status


@pytest.mark.parametrize("missing", ["trafficDelayInSeconds", "noTrafficTravelTimeInSeconds",
                                      "liveTrafficIncidentsTravelTimeInSeconds"])
def test_missing_traffic_is_unknown(monkeypatch, mock_http, missing):
    monkeypatch.setattr(maps.settings, "TOMTOM_API_KEY", "fake-tomtom")
    summary = {k: v for k, v in NORMAL.items() if k != missing}
    mock_http(lambda req: tomtom_response(summary))
    result = route()
    assert result["verified"] is True
    assert result["traffic_status"] == "UNKNOWN"


@pytest.mark.parametrize("mode,provider_mode", [("walking", "pedestrian"), ("cycling", "bicycle")])
def test_non_driving(monkeypatch, mock_http, mode, provider_mode):
    monkeypatch.setattr(maps.settings, "TOMTOM_API_KEY", "fake-tomtom")
    calls = mock_http(lambda req: tomtom_response(NORMAL))
    result = route(mode)
    assert calls[0].url.params["travelMode"] == provider_mode
    assert calls[0].url.params["traffic"] == "false"
    assert result["traffic_status"] == "UNKNOWN"
    assert result["traffic_delay_mins"] is None


def test_google_priority(monkeypatch, mock_http):
    monkeypatch.setattr(maps.settings, "GOOGLE_MAPS_API_KEY", "fake-google")
    monkeypatch.setattr(maps.settings, "TOMTOM_API_KEY", "fake-tomtom")
    calls = mock_http(lambda req: httpx.Response(200, json={"routes": [{
        "distanceMeters": 4000, "duration": "1800s", "staticDuration": "1200s"}]}))
    assert route()["source"] == "google_routes"
    assert len(calls) == 1
    assert calls[0].url.host == "routes.googleapis.com"
    assert json.loads(calls[0].content)["routingPreference"] == "TRAFFIC_AWARE"


@pytest.mark.parametrize("status_code", [401, 403, 429, 502])
def test_google_failure_switches_to_tomtom(monkeypatch, mock_http, status_code):
    monkeypatch.setattr(maps.settings, "GOOGLE_MAPS_API_KEY", "fake-google")
    monkeypatch.setattr(maps.settings, "TOMTOM_API_KEY", "fake-tomtom")
    calls = mock_http(lambda req: httpx.Response(status_code) if req.url.host == "routes.googleapis.com"
                      else tomtom_response(NORMAL))
    assert route()["source"] == "tomtom_routes"
    assert len(calls) == 2


def test_no_keys_uses_haversine(mock_http):
    calls = mock_http(lambda req: pytest.fail("Unexpected network call"))
    assert route()["source"] == "haversine_estimate"
    assert not calls


def test_network_timeout_falls_back_without_secret(monkeypatch, mock_http, caplog):
    monkeypatch.setattr(maps.settings, "TOMTOM_API_KEY", "fake-secret-key")
    def timeout(req):
        raise httpx.ReadTimeout(str(req.url), request=req)
    mock_http(timeout)
    result = route()
    assert result["verified"] is False
    assert result["traffic_status"] == "UNKNOWN"
    assert result["traffic_delay_mins"] is None
    assert "fake-secret-key" not in caplog.text


@pytest.mark.parametrize("payload", [{}, {"routes": [{"summary": {}}]},
                                     {"routes": [{"summary": NORMAL | {"lengthInMeters": -1}}]}])
def test_bad_provider_response(monkeypatch, mock_http, payload):
    monkeypatch.setattr(maps.settings, "TOMTOM_API_KEY", "fake-tomtom")
    mock_http(lambda req: httpx.Response(200, json=payload))
    assert route()["source"] == "haversine_estimate"


def test_no_route_is_not_invented(monkeypatch, mock_http):
    monkeypatch.setattr(maps.settings, "TOMTOM_API_KEY", "fake-tomtom")
    mock_http(lambda req: httpx.Response(200, json={"routes": []}))
    with pytest.raises(HTTPException) as err:
        route()
    assert err.value.status_code == 422


def test_geofence_and_compatibility():
    assert maps.calculate_haversine_meters(*ORIGIN, *ORIGIN) == 0.0
    assert maps.check_geofence(*ORIGIN, *ORIGIN)
    assert not maps.check_geofence(*ORIGIN, *DESTINATION)
    result = asyncio.run(maps.get_route_info(ORIGIN, DESTINATION))
    assert result["travel_time_mins"] == result["duration_mins"]


def test_invalid_coordinates():
    with pytest.raises(ValueError):
        asyncio.run(maps.get_route((91, 108), DESTINATION))
