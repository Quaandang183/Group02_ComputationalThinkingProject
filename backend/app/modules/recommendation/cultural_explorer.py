"""Search the verified local catalogue for cultural and heritage places."""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.database.models import Place

CULTURAL_TERMS = (
    "culture", "cultural", "museum", "temple", "pagoda", "heritage",
    "di tích", "văn hóa", "bảo tàng", "chùa", "đền", "nhà thờ", "làng nghề",
)


def explore_cultural_places(
    db: Session, *, city: str, limit: int = 30
) -> list[dict[str, Any]]:
    """Return verified cultural places in a city, ranked by rating."""
    clean_city = city.strip()
    if not clean_city:
        raise ValueError("city must not be empty")
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")

    candidates = (
        db.query(Place)
        .filter(
            Place.verification_status == "verified",
            Place.city.ilike(f"%{clean_city}%"),
        )
        .order_by(Place.rating_score.desc().nullslast(), Place.name.asc())
        .limit(500)
        .all()
    )

    results = []
    for place in candidates:
        tags = place.tags if isinstance(place.tags, list) else []
        searchable = " ".join((
            place.category or "",
            place.cultural_note or "",
            " ".join(tags),
            place.name or "",
        )).casefold()

        if not any(term in searchable for term in CULTURAL_TERMS):
            continue

        results.append({
            "id": place.id,
            "name": place.name,
            "city": place.city,
            "category": place.category,
            "address": place.address,
            "latitude": place.latitude,
            "longitude": place.longitude,
            "cultural_note": place.cultural_note,
            "open_time": place.open_time,
            "close_time": place.close_time,
            "ticket_price": (
                float(place.ticket_price)
                if place.ticket_price is not None else None
            ),
            "rating_score": (
                float(place.rating_score)
                if place.rating_score is not None else None
            ),
            "tags": tags,
        })
        if len(results) >= limit:
            break

    return results