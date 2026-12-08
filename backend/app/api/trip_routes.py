"""API tạo, chỉnh sửa, đổi điểm và áp dụng lịch trình chuyến đi."""
from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.database.connection import get_db
from app.database.models import Itinerary, Place, Trip, User
from app.database.queries import is_user_in_trip
from app.modules.planning.budget_planner import allocate_budget
from app.modules.planning.feasibility_checker import check_plan_feasibility
from app.modules.planning.planning_service import generate_plan
from app.modules.planning.prompts import DraftDay, PlanDraft
from app.modules.tool_usage.weather_service import get_daily_forecast

router = APIRouter()

PlanNote = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=4000),
]


class GenerateTripRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    notes: PlanNote = ""
    party_size: int = Field(default=1, ge=1, le=30)


class PlanSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: list[DraftDay] = Field(min_length=1, max_length=30)
    party_size: int = Field(default=1, ge=1, le=30)

    def as_plan(self) -> PlanDraft:
        return PlanDraft.model_validate({
            "days": [day.model_dump() for day in self.days]
        })


class ReplanFeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan: PlanSubmission
    day_number: int = Field(ge=1)
    stop_index: int = Field(ge=0)
    rejected_place_id: str = Field(min_length=1, max_length=64)
    feedback_reason: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=500,
        ),
    ]


def _get_trip(db: Session, trip_id: str, user: User) -> Trip:
    trip = db.query(Trip).filter(Trip.id == trip_id).first()

    if trip is None or not is_user_in_trip(db, user.id, trip_id):
        raise HTTPException(status_code=404, detail="Trip not found")

    if trip.start_date is None or trip.end_date is None:
        raise HTTPException(
            status_code=422,
            detail="Trip dates are required for planning",
        )

    return trip


def _plan_days(plan: PlanDraft) -> list[list[dict[str, Any]]]:
    return [
        [stop.model_dump() for stop in day.stops]
        for day in plan.days
    ]


def _get_verified_places(
    db: Session,
    place_ids: set[str],
    city: str,
) -> dict[str, Place]:
    if not place_ids:
        return {}

    places = (
        db.query(Place)
        .filter(
            Place.id.in_(place_ids),
            Place.verification_status == "verified",
            Place.city.ilike(f"%{city}%"),
        )
        .all()
    )
    return {place.id: place for place in places}


async def _get_forecasts(
    start_date: date,
    end_date: date,
    places: list[Place],
) -> list[dict[str, Any]]:
    coordinates = [
        (float(place.latitude), float(place.longitude))
        for place in places
        if place.latitude is not None and place.longitude is not None
    ]

    if not coordinates:
        return []

    latitude = sum(point[0] for point in coordinates) / len(coordinates)
    longitude = sum(point[1] for point in coordinates) / len(coordinates)

    try:
        return await get_daily_forecast(
            latitude,
            longitude,
            start_date,
            end_date,
        )
    except HTTPException:
        # Không chặn việc xem lịch nháp khi dịch vụ thời tiết gặp lỗi.
        return []


async def _check_plan(
    db: Session,
    trip: Trip,
    plan: PlanDraft,
    party_size: int,
):
    place_ids = {
        stop.place_id
        for day in plan.days
        for stop in day.stops
    }

    places = _get_verified_places(
        db,
        place_ids,
        trip.destination_city or "",
    )

    forecasts = await _get_forecasts(
        trip.start_date.date(),
        trip.end_date.date(),
        list(places.values()),
    )

    report = await check_plan_feasibility(
        _plan_days(plan),
        places,
        start_date=trip.start_date.date(),
        total_budget=float(trip.total_budget or 0),
        party_size=party_size,
        forecasts=forecasts,
    )
    return report, places


@router.post("/{trip_id}/generate")
async def generate_trip_plan(
    trip_id: str,
    payload: GenerateTripRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    trip = _get_trip(db, trip_id, user)

    number_of_days = (
        trip.end_date.date() - trip.start_date.date()
    ).days + 1

    if not 1 <= number_of_days <= 30:
        raise HTTPException(
            status_code=422,
            detail="Trip duration must be between 1 and 30 days",
        )

    places = (
        db.query(Place)
        .filter(
            Place.verification_status == "verified",
            Place.city.ilike(f"%{trip.destination_city}%"),
        )
        .order_by(Place.rating_score.desc().nullslast())
        .limit(100)
        .all()
    )

    if not places:
        raise HTTPException(
            status_code=422,
            detail="No verified places found for this destination",
        )

    budget = allocate_budget(trip.total_budget or 0)

    candidates = [
        {
            "id": place.id,
            "name": place.name,
            "city": place.city,
            "category": place.category,
            "address": place.address,
            "latitude": place.latitude,
            "longitude": place.longitude,
            "open_time": place.open_time,
            "close_time": place.close_time,
            "ticket_price": (
                float(place.ticket_price)
                if place.ticket_price is not None else None
            ),
            "avg_duration_mins": place.avg_duration_mins or 60,
            "is_indoor": bool(place.is_indoor),
            "rating_score": (
                float(place.rating_score)
                if place.rating_score is not None else None
            ),
            "tags": place.tags or [],
            "cultural_note": place.cultural_note,
        }
        for place in places
    ]

    response = await generate_plan(
        {
            "destination_city": trip.destination_city,
            "start_date": trip.start_date.date().isoformat(),
            "end_date": trip.end_date.date().isoformat(),
            "number_of_days": number_of_days,
            "party_size": payload.party_size,
            "total_budget_vnd": float(trip.total_budget or 0),
            "budget_breakdown_vnd": {
                key: float(value)
                for key, value in budget.items()
            },
            "user_notes": payload.notes,
            "places": candidates,
        },
        allowed_place_ids={place.id for place in places},
        expected_days=number_of_days,
    )

    if response.status == "no_plan":
        return {
            "status": "no_plan",
            "reason": response.failure.reason,
        }

    report, _ = await _check_plan(
        db,
        trip,
        response.plan,
        payload.party_size,
    )

    return {
        "status": "DRAFT",
        "trip_id": trip.id,
        "plan": response.plan.model_dump(mode="json"),
        "feasibility": report.as_dict(),
        "message": "Review the draft and feasibility warnings before applying it.",
    }


@router.put("/{trip_id}/manual-edit")
async def validate_manual_edit(
    trip_id: str,
    payload: PlanSubmission,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    trip = _get_trip(db, trip_id, user)
    plan = payload.as_plan()

    expected_days = (
        trip.end_date.date() - trip.start_date.date()
    ).days + 1

    if len(plan.days) != expected_days:
        raise HTTPException(
            status_code=422,
            detail="Plan must contain one entry per trip day",
        )

    report, _ = await _check_plan(
        db,
        trip,
        plan,
        payload.party_size,
    )

    return {
        "status": "DRAFT",
        "plan": plan.model_dump(mode="json"),
        "feasibility": report.as_dict(),
    }


@router.post("/{trip_id}/replan-feedback")
async def replan_feedback(
    trip_id: str,
    payload: ReplanFeedbackRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    trip = _get_trip(db, trip_id, user)
    plan = payload.plan.as_plan()

    if payload.day_number > len(plan.days):
        raise HTTPException(
            status_code=422,
            detail="day_number is outside the submitted plan",
        )

    day = plan.days[payload.day_number - 1]
    if (
        payload.stop_index >= len(day.stops)
        or day.stops[payload.stop_index].place_id != payload.rejected_place_id
    ):
        raise HTTPException(
            status_code=409,
            detail="Feedback does not match the selected stop",
        )

    used_ids = {
        stop.place_id
        for plan_day in plan.days
        for stop in plan_day.stops
    }

    candidates = (
        db.query(Place)
        .filter(
            Place.verification_status == "verified",
            Place.city.ilike(f"%{trip.destination_city}%"),
            Place.id.notin_(used_ids),
        )
        .order_by(Place.rating_score.desc().nullslast())
        .limit(100)
        .all()
    )

    if any(
        keyword in payload.feedback_reason.casefold()
        for keyword in ("mưa", "rain", "ngoài trời", "outdoor")
    ):
        candidates.sort(key=lambda place: not bool(place.is_indoor))

    for candidate in candidates:
        updated_data = plan.model_dump()
        updated_data["days"][payload.day_number - 1]["stops"][
            payload.stop_index
        ].update(
            place_id=candidate.id,
            ai_reason="Địa điểm thay thế được đề xuất theo phản hồi của bạn.",
        )

        revised_plan = PlanDraft.model_validate(updated_data)
        report, _ = await _check_plan(
            db,
            trip,
            revised_plan,
            payload.plan.party_size,
        )

        if report.feasible:
            return {
                "status": "DRAFT",
                "plan": revised_plan.model_dump(mode="json"),
                "replacement_place_id": candidate.id,
                "feasibility": report.as_dict(),
            }

    return {
        "status": "no_replacement",
        "message": "No feasible unused place was found.",
    }


@router.post("/{trip_id}/apply")
async def apply_trip_plan(
    trip_id: str,
    payload: PlanSubmission,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    trip = _get_trip(db, trip_id, user)
    plan = payload.as_plan()

    expected_days = (
        trip.end_date.date() - trip.start_date.date()
    ).days + 1

    if len(plan.days) != expected_days:
        raise HTTPException(
            status_code=422,
            detail="Plan must contain one entry per trip day",
        )

    report, places = await _check_plan(
        db,
        trip,
        plan,
        payload.party_size,
    )

    if not report.feasible:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Plan is not feasible",
                "issues": report.issues,
            },
        )

    from app.modules.tool_usage.maps_service import get_route

    itinerary_rows = []

    for day in plan.days:
        previous_place = None

        for order_index, stop in enumerate(day.stops):
            place = places.get(stop.place_id)
            if place is None:
                raise HTTPException(
                    status_code=422,
                    detail=f"Unknown or unverified place id: {stop.place_id}",
                )

            travel_mins = 0
            distance_km = 0.0

            has_coordinates = previous_place and all(
                value is not None
                for value in (
                    previous_place.latitude,
                    previous_place.longitude,
                    place.latitude,
                    place.longitude,
                )
            )

            if has_coordinates:
                route = await get_route(
                    (
                        float(previous_place.latitude),
                        float(previous_place.longitude),
                    ),
                    (
                        float(place.latitude),
                        float(place.longitude),
                    ),
                    "driving",
                )
                travel_mins = int(route.get("duration_mins", 0))
                distance_km = float(route.get("distance_km", 0))

            itinerary_rows.append(
                Itinerary(
                    trip_id=trip.id,
                    place_id=place.id,
                    day_number=day.day_number,
                    order_index=order_index,
                    start_time=stop.start_time,
                    end_time=stop.end_time,
                    travel_time_mins=travel_mins,
                    distance_km=distance_km,
                    estimated_cost=(
                        float(place.ticket_price or 0) * payload.party_size
                    ),
                    ai_reason=stop.ai_reason,
                    status="PENDING",
                )
            )

            previous_place = place

    try:
        db.query(Itinerary).filter(
            Itinerary.trip_id == trip.id
        ).delete(synchronize_session=False)

        db.add_all(itinerary_rows)
        trip.status = "ACTIVE"
        db.commit()
    except Exception:
        db.rollback()
        raise

    return {
        "status": "ACTIVE",
        "trip_id": trip.id,
        "warnings": report.warnings,
    }