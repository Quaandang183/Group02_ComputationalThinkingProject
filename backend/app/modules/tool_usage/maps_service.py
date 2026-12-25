"""Google Routes and TomTom routing, distance estimation and GPS geofencing for TripWise."""
from __future__ import annotations

import logging
import math
import re
from typing import Any

import httpx
from fastapi import HTTPException
from app.core.config import settings
from app.core.http_tls import shared_ssl_context

logger = logging.getLogger(__name__)

ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
TRAVEL_MODES = {"driving": "DRIVE", "walking": "WALK", "cycling": "BICYCLE"}
TOMTOM_ROUTES_URL = "https://api.tomtom.com/routing/1/calculateRoute"
TOMTOM_TRAVEL_MODES = {"driving": "car", "walking": "pedestrian", "cycling": "bicycle"}
CHECKIN_RADIUS_METERS = 300.0
ROUTING_TIMEOUT_SECONDS = 15.0


def _validate_coordinates(point: tuple[float, float]) -> None:
    """Reject non-finite or out-of-range WGS84 coordinates."""
    if not isinstance(point, (tuple, list)) or len(point) != 2:
        raise ValueError("Tọa độ GPS không hợp lệ")
    lat, lng = point
    if any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) for x in point) or not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise ValueError("Tọa độ GPS không hợp lệ")


def haversine_km(origin: tuple[float, float], destination: tuple[float, float]) -> float:
    """Return great-circle distance, not a driving distance."""
    _validate_coordinates(origin)
    _validate_coordinates(destination)
    lat1, lon1 = map(math.radians, origin)
    lat2, lon2 = map(math.radians, destination)
    a = math.sin((lat2-lat1)/2)**2 + math.cos(lat1)*math.cos(lat2)*math.sin((lon2-lon1)/2)**2
    return 6371.0 * 2 * math.asin(math.sqrt(max(0.0, min(1.0, a))))


def calculate_haversine_meters(user_lat: float, user_lng: float, target_lat: float, target_lng: float) -> float:
    """Calculate the unrounded geofence distance in meters."""
    return 1000 * haversine_km((user_lat, user_lng), (target_lat, target_lng))


def check_geofence(user_lat: float, user_lng: float, target_lat: float, target_lng: float, radius_meters: float = CHECKIN_RADIUS_METERS) -> bool:
    """Accept the inclusive boundary; do not round before comparison."""
    if isinstance(radius_meters, bool) or not isinstance(radius_meters, (int, float)) or not math.isfinite(radius_meters) or radius_meters <= 0:
        raise ValueError("Bán kính kiểm tra phải là số dương hữu hạn")
    return calculate_haversine_meters(user_lat, user_lng, target_lat, target_lng) <= radius_meters


def estimate_route(origin: tuple[float, float], destination: tuple[float, float], mode: str = "driving") -> dict[str, Any]:
    """Explicitly unverified fallback when live routing is unavailable."""
    if mode not in TRAVEL_MODES:
        raise ValueError("Phương tiện di chuyển không được hỗ trợ")
    distance = haversine_km(origin, destination)
    speed = {"driving": 25, "walking": 4.5, "cycling": 12}[mode]
    return {"distance_km": round(distance, 2), "duration_mins": math.ceil(distance/speed*60),
            "source": "haversine_estimate", "verified": False, "traffic_status": "UNKNOWN", "traffic_delay_mins": None}


def _nonnegative_number(value: Any) -> float:
    """Accept only finite, nonnegative JSON numbers (not booleans)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Invalid routing metric")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError("Invalid routing metric")
    return number


def _optional_number(value: Any) -> float | None:
    try:
        return _nonnegative_number(value)
    except (ValueError, OverflowError):
        return None


def _seconds(value: str) -> float:
    """Parse Google's protobuf Duration, including fractional seconds."""
    if not isinstance(value, str) or not re.fullmatch(r"\d+(?:\.\d+)?s", value):
        raise ValueError("Invalid route duration")
    return _nonnegative_number(float(value[:-1]))


def _traffic_metrics(delay_seconds: float | None, baseline_seconds: float | None) -> tuple[str, int | None]:
    """Heavy traffic: at least ten minutes and 25% above free flow.

    UNKNOWN means insufficient metrics. NORMAL means the reported delay does
    not reach the heavy-traffic threshold, not proof of full live coverage.
    """
    if delay_seconds is None or baseline_seconds is None or baseline_seconds <= 0:
        return "UNKNOWN", None
    delay_mins = math.ceil(delay_seconds / 60)
    heavy = delay_seconds >= 600 and delay_seconds >= baseline_seconds * 0.25
    return ("HEAVY" if heavy else "NORMAL"), delay_mins


def _route_result(distance_meters: float, duration_seconds: float, source: str,
                  traffic_status: str = "UNKNOWN", traffic_delay_mins: int | None = None) -> dict[str, Any]:
    return {
        "distance_km": round(distance_meters / 1000, 2),
        "duration_mins": math.ceil(duration_seconds / 60),
        "source": source,
        "verified": True,
        "traffic_status": traffic_status,
        "traffic_delay_mins": traffic_delay_mins,
    }


class _NoRouteFound(Exception):
    """A provider explicitly returned an empty routes list."""


def _first_route(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("Invalid routes payload")
    routes = payload["routes"]
    if not isinstance(routes, list):
        raise ValueError("Invalid routes response")
    if not routes:
        raise _NoRouteFound()
    if not isinstance(routes[0], dict):
        raise ValueError("Invalid route response")
    return routes[0]


async def _get_google_route(origin: tuple[float, float], destination: tuple[float, float],
                            mode: str, key: str) -> dict[str, Any]:
    body = {
        "origin": {"location": {"latLng": {"latitude": origin[0], "longitude": origin[1]}}},
        "destination": {"location": {"latLng": {"latitude": destination[0], "longitude": destination[1]}}},
        "travelMode": TRAVEL_MODES[mode],
        "languageCode": "vi",
        "regionCode": "VN",
    }
    if mode == "driving":
        body["routingPreference"] = "TRAFFIC_AWARE"
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": key,
        "X-Goog-FieldMask": "routes.distanceMeters,routes.duration,routes.staticDuration",
    }
    async with httpx.AsyncClient(timeout=ROUTING_TIMEOUT_SECONDS, verify=shared_ssl_context()) as client:
        response = await client.post(ROUTES_URL, json=body, headers=headers)
        response.raise_for_status()
    route = _first_route(response.json())
    distance = _nonnegative_number(route["distanceMeters"])
    duration = _seconds(route["duration"])
    baseline = None
    if mode == "driving" and route.get("staticDuration") is not None:
        try:
            baseline = _seconds(route["staticDuration"])
        except ValueError:
            pass
    delay = max(0.0, duration - baseline) if baseline is not None else None
    status, delay_mins = _traffic_metrics(delay, baseline)
    return _route_result(distance, duration, "google_routes", status, delay_mins)


async def _get_tomtom_route(origin: tuple[float, float], destination: tuple[float, float],
                            mode: str, key: str) -> dict[str, Any]:
    locations = f"{origin[0]},{origin[1]}:{destination[0]},{destination[1]}"
    url = f"{TOMTOM_ROUTES_URL}/{locations}/json"
    params = {
        "key": key,
        "travelMode": TOMTOM_TRAVEL_MODES[mode],
        "routeType": "fastest",
        "routeRepresentation": "summaryOnly",
        "traffic": "true" if mode == "driving" else "false",
    }
    if mode == "driving":
        params["computeTravelTimeFor"] = "all"
    async with httpx.AsyncClient(timeout=ROUTING_TIMEOUT_SECONDS, verify=shared_ssl_context()) as client:
        response = await client.get(url, params=params)
        response.raise_for_status()
    summary = _first_route(response.json()).get("summary")
    if not isinstance(summary, dict):
        raise ValueError("Invalid route summary")
    distance = _nonnegative_number(summary["lengthInMeters"])
    duration = _nonnegative_number(summary["travelTimeInSeconds"])
    status, delay_mins = "UNKNOWN", None
    if mode == "driving":
        delay = _optional_number(summary.get("trafficDelayInSeconds"))
        baseline = _optional_number(summary.get("noTrafficTravelTimeInSeconds"))
        live = _optional_number(summary.get("liveTrafficIncidentsTravelTimeInSeconds"))
        # Do not classify traffic if the provider did not return the requested
        # real-time and free-flow metrics. A zero delay is only a reported value.
        status, delay_mins = _traffic_metrics(delay, baseline if live is not None else None)
    return _route_result(distance, duration, "tomtom_routes", status, delay_mins)


async def get_route(origin: tuple[float, float], destination: tuple[float, float],
                    mode: str = "driving") -> dict[str, Any]:
    """Try Google, then TomTom, then an explicitly unverified estimate."""
    _validate_coordinates(origin)
    _validate_coordinates(destination)
    if mode not in TRAVEL_MODES:
        raise ValueError("Phương tiện di chuyển không được hỗ trợ")
    if float(origin[0]) == float(destination[0]) and float(origin[1]) == float(destination[1]):
        return _route_result(0.0, 0.0, "same_coordinates")

    providers = (
        ("Google Routes", (settings.GOOGLE_MAPS_API_KEY or "").strip(), _get_google_route),
        ("TomTom Routing", (settings.TOMTOM_API_KEY or "").strip(), _get_tomtom_route),
    )
    no_route = False
    for name, key, fetch in providers:
        if not key:
            continue
        try:
            return await fetch(origin, destination, mode, key)
        except _NoRouteFound:
            no_route = True
            logger.warning("%s returned no route", name)
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, OverflowError) as exc:
            # Exception strings may contain the request URL and the TomTom key.
            # Log the exception class only, never the exception message or URL.
            logger.warning("%s unavailable (%s); trying fallback", name, type(exc).__name__)

    if no_route:
        # Do not present a straight-line estimate as an alternative to a known
        # unavailable route when no other provider found a route.
        raise HTTPException(422, "Không tìm thấy tuyến đường")
    return estimate_route(origin, destination, mode)


async def get_route_info(origin: tuple[float, float], destination: tuple[float, float],
                         mode: str = "driving") -> dict[str, Any]:
    """Compatibility alias with the travel_time_mins field."""
    result = await get_route(origin, destination, mode)
    return {**result, "travel_time_mins": result["duration_mins"]}

