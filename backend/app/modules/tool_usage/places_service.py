"""Tìm địa điểm bằng Google Places API và bổ sung dữ liệu từ catalog TripWise."""
from __future__ import annotations

from typing import Any

import httpx
from fastapi import HTTPException

from app.core.config import settings


PLACES_TEXT_URL = "https://places.googleapis.com/v1/places:searchText"
FIELD_MASK = ",".join([
    "places.id",
    "places.displayName",
    "places.formattedAddress",
    "places.location",
    "places.rating",
    "places.priceLevel",
    "places.regularOpeningHours",
    "places.currentOpeningHours",
    "places.businessStatus",
    "places.types",
    "places.primaryType",
])


def normalize_place(place: dict[str, Any]) -> dict[str, Any]:
    location = place.get("location") or {}

    return {
        "provider_place_id": place.get("id"),
        "name": (place.get("displayName") or {}).get("text"),
        "address": place.get("formattedAddress"),
        "latitude": location.get("latitude"),
        "longitude": location.get("longitude"),
        "rating": place.get("rating"),
        "price_level": place.get("priceLevel"),
        "opening_hours": place.get("regularOpeningHours"),
        "current_opening_hours": place.get("currentOpeningHours"),
        "business_status": place.get("businessStatus"),
        "types": place.get("types") or [],
        "primary_type": place.get("primaryType"),
        # Google Places không đảm bảo cung cấp giá vé vào cửa.
        "ticket_price": None,
        "ticket_price_source": "not_provided_by_places_api",
    }


async def search_places(
    query: str,
    *,
    latitude: float | None = None,
    longitude: float | None = None,
    max_results: int = 10,
    language: str = "vi",
) -> list[dict[str, Any]]:
    if not query.strip():
        raise ValueError("Từ khóa tìm địa điểm không được để trống")
    if (latitude is None) != (longitude is None):
        raise ValueError("Cần truyền cả latitude và longitude")
    if latitude is not None and not (-90 <= latitude <= 90):
        raise ValueError("Latitude không hợp lệ")
    if longitude is not None and not (-180 <= longitude <= 180):
        raise ValueError("Longitude không hợp lệ")

    api_key = settings.GOOGLE_MAPS_API_KEY
    if not api_key:
        return []

    body: dict[str, Any] = {
        "textQuery": query,
        "maxResultCount": max(1, min(max_results, 20)),
        "languageCode": language,
        "regionCode": "VN",
    }
    if latitude is not None and longitude is not None:
        body["locationBias"] = {
            "circle": {
                "center": {
                    "latitude": latitude,
                    "longitude": longitude,
                },
                "radius": 25000,
            }
        }

    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": FIELD_MASK,
    }

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                PLACES_TEXT_URL,
                json=body,
                headers=headers,
            )
            response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail="Google Places hiện không khả dụng",
        ) from exc

    return [
        normalize_place(place)
        for place in response.json().get("places", [])
    ]


def enrich_catalog_place(
    place: Any,
    google_place: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Ưu tiên giá vé và giờ cơ bản trong catalog TripWise."""
    external = google_place or {}

    return {
        "id": str(place.id),
        "name": place.name,
        "city": place.city,
        "category": place.category,
        "address": place.address or external.get("address"),
        "latitude": (
            place.latitude
            if place.latitude is not None
            else external.get("latitude")
        ),
        "longitude": (
            place.longitude
            if place.longitude is not None
            else external.get("longitude")
        ),
        "open_time": place.open_time,
        "close_time": place.close_time,
        "opening_hours": external.get("opening_hours"),
        "price_level": external.get("price_level"),
        "ticket_price": float(place.ticket_price or 0),
        "avg_duration_mins": int(place.avg_duration_mins or 60),
        "is_indoor": bool(place.is_indoor),
        "tags": place.tags or [],
        "rating_score": (
            float(place.rating_score)
            if place.rating_score is not None
            else external.get("rating")
        ),
        "google_maps_url": place.google_maps_url,
        "source": "tripwise_catalog",
    }