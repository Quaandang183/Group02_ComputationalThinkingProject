"""Google Routes, distance estimation and GPS geofencing for TripWise."""
from __future__ import annotations

import math
import re
from typing import Any

import httpx
from fastapi import HTTPException
from app.core.config import settings

ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
TRAVEL_MODES = {"driving": "DRIVE", "walking": "WALK", "cycling": "BICYCLE"}
CHECKIN_RADIUS_METERS = 300.0


def _validate_coordinates(point: tuple[float, float]) -> None:
    """Reject non-finite or out-of-range WGS84 coordinates."""
    lat, lng = point
    if any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) for x in point) or not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise ValueError("Toa do GPS khong hop le")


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
    if not math.isfinite(radius_meters) or radius_meters <= 0:
        raise ValueError("radius must be positive and finite")
    return calculate_haversine_meters(user_lat, user_lng, target_lat, target_lng) <= radius_meters


def estimate_route(origin: tuple[float, float], destination: tuple[float, float], mode: str = "driving") -> dict[str, Any]:
    """Explicitly unverified fallback when live routing is unavailable."""
    if mode not in TRAVEL_MODES:
        raise ValueError("Unsupported travel mode")
    distance = haversine_km(origin, destination)
    speed = {"driving": 25, "walking": 4.5, "cycling": 12}[mode]
    return {"distance_km": round(distance, 2), "duration_mins": math.ceil(distance/speed*60),
            "source": "haversine_estimate", "verified": False, "traffic_status": "UNKNOWN", "traffic_delay_mins": None}


def _seconds(value: str) -> float:
    """Parse Google's protobuf Duration, including fractional seconds."""
    if not isinstance(value, str) or not re.fullmatch(r"\d+(?:\.\d+)?s", value):
        raise ValueError("Invalid route duration")
    return float(value[:-1])


async def get_route(origin: tuple[float, float], destination: tuple[float, float], mode: str = "driving") -> dict[str, Any]:
    """Return road distance, duration and traffic evidence when available."""
    _validate_coordinates(origin)
    _validate_coordinates(destination)
    if mode not in TRAVEL_MODES:
        raise ValueError("Unsupported travel mode")
    if origin == destination:
        return {"distance_km": 0.0, "duration_mins": 0, "source": "same_coordinates", "verified": True, "traffic_status": "UNKNOWN", "traffic_delay_mins": None}
    if not settings.GOOGLE_MAPS_API_KEY:
        return estimate_route(origin, destination, mode)
    body = {"origin": {"location": {"latLng": {"latitude": origin[0], "longitude": origin[1]}}},
            "destination": {"location": {"latLng": {"latitude": destination[0], "longitude": destination[1]}}},
            "travelMode": TRAVEL_MODES[mode], "languageCode": "vi", "regionCode": "VN"}
    if mode == "driving":
        body["routingPreference"] = "TRAFFIC_AWARE"
    headers = {"Content-Type": "application/json", "X-Goog-Api-Key": settings.GOOGLE_MAPS_API_KEY,
               "X-Goog-FieldMask": "routes.distanceMeters,routes.duration,routes.staticDuration"}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(ROUTES_URL, json=body, headers=headers)
            response.raise_for_status()
        routes = response.json().get("routes", [])
        if not routes:
            raise HTTPException(422, "Khong tim thay tuyen duong")
        route = routes[0]
        seconds = _seconds(route["duration"])
        distance = float(route["distanceMeters"])
        if not math.isfinite(distance) or distance < 0:
            raise ValueError("Invalid route distance")
        static = _seconds(route["staticDuration"]) if route.get("staticDuration") and mode == "driving" else None
        delay = max(0, math.ceil((seconds-static)/60)) if static is not None else None
        traffic = "HEAVY" if delay is not None and delay >= 10 and seconds >= static*1.25 else "NORMAL" if delay is not None else "UNKNOWN"
        return {"distance_km": round(distance/1000, 2), "duration_mins": math.ceil(seconds/60),
                "source": "google_routes", "verified": True, "traffic_status": traffic, "traffic_delay_mins": delay}
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(502, "Google Routes API hien khong kha dung") from exc


async def get_route_info(origin: tuple[float, float], destination: tuple[float, float], mode: str = "driving") -> dict[str, Any]:
    """Compatibility alias with the travel_time_mins field."""
    result = await get_route(origin, destination, mode)
    return {**result, "travel_time_mins": result["duration_mins"]}
