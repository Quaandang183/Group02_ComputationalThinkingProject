"""API tìm địa điểm văn hóa từ danh mục địa điểm đã xác minh."""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.modules.recommendation.cultural_explorer import (
    explore_cultural_places,
)

router = APIRouter()


@router.get("/culture/places", tags=["Culture & Smart Notice"])
def list_cultural_places(
    city: str = Query(min_length=1, max_length=100),
    limit: int = Query(default=30, ge=1, le=100),
    db: Session = Depends(get_db),
):
    try:
        places = explore_cultural_places(
            db,
            city=city,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    return {
        "city": city.strip(),
        "count": len(places),
        "places": places,
    }