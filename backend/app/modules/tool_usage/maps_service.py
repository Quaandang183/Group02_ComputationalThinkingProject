"""Gọi Google Routes API để lấy khoảng cách và thời gian di chuyển."""
from __future__ import annotations

import math
import re
from typing import Any

import httpx
from fastapi import HTTPException

from app.core.config import settings


ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
TRAVEL_MODES = {
    "driving": "DRIVE",
    "walking": "WALK",
    "cycling": "BICYCLE",
}


def _validate_coordinates(point: tuple[float, float]) -> None:
    latitude, longitude = point
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise ValueError("Tọa độ không hợp lệ")


def haversine_km(
    origin: tuple[float, float],
    destination: tuple[float, float],
) -> float:
    """Ước tính khoảng cách đường chim bay giữa hai tọa độ."""
    _validate_coordinates(origin)
    _validate_coordinates(destination)

    lat1, lon1 = map(math.radians, origin)
    lat2, lon2 = map(math.radians, destination)
    delta_lat = lat2 - lat1
    delta_lon = lon2 - lon1

    value = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lon / 2) ** 2
    )
    return 6371.0 * 2 * math.asin(math.sqrt(value))


async def get_route(
    origin: tuple[float, float],
    destination: tuple[float, float],
    mode: str = "driving",
) -> dict[str, Any]:
    """Lấy quãng đường và thời gian; nếu thiếu API key thì trả về ước tính."""
    _validate_coordinates(origin)
    _validate_coordinates(destination)

    if mode not in TRAVEL_MODES:
        raise ValueError("Phương tiện chưa được hỗ trợ")

    api_key = settings.GOOGLE_MAPS_API_KEY
    if not api_key:
        distance = haversine_km(origin, destination)
        speeds = {"driving": 25, "walking": 4.5, "cycling": 12}
        return {
            "distance_km": round(distance, 2),
            "duration_mins": max(1, round(distance / speeds[mode] * 60)),
            "source": "haversine_estimate",
            "verified": False,
        }

    body = {
        "origin": {
            "location": {
                "latLng": {"latitude": origin[0], "longitude": origin[1]}
            }
        },
        "destination": {
            "location": {
                "latLng": {
                    "latitude": destination[0],
                    "longitude": destination[1],
                }
            }
        },
        "travelMode": TRAVEL_MODES[mode],
        "languageCode": "vi",
        "regionCode": "VN",
    }
    if mode == "driving":
        body["routingPreference"] = "TRAFFIC_AWARE"

    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": "routes.distanceMeters,routes.duration",
    }

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                ROUTES_URL,
                json=body,
                headers=headers,
            )
            response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail="Google Routes API hiện không khả dụng",
        ) from exc

    routes = response.json().get("routes", [])
    if not routes:
        raise HTTPException(status_code=422, detail="Không tìm thấy tuyến đường")

    route = routes[0]
    seconds = int(re.sub(r"[^0-9]", "", route.get("duration", "0")) or 0)

    return {
        "distance_km": round(route["distanceMeters"] / 1000, 2),
        "duration_mins": max(1, math.ceil(seconds / 60)),
        "source": "google_routes",
        "verified": True,
    }