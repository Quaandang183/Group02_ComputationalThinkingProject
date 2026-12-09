"""Check schedule, opening hours, route time, weather and known costs."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, timedelta
from typing import Any, Awaitable, Callable

from fastapi import HTTPException

from app.modules.tool_usage.maps_service import get_route, haversine_km


@dataclass
class FeasibilityReport:
    feasible: bool
    verified: bool
    issues: list[str]
    warnings: list[str]
    estimated_cost: float
    route_distance_km: float
    route_duration_mins: int

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


async def check_plan_feasibility(
    days: list[list[dict[str, Any]]],
    places_by_id: dict[str, Any],
    *,
    start_date: date,
    total_budget: float,
    party_size: int,
    forecasts: list[dict[str, Any]] | None = None,
    daily_start: str = "08:00",
    daily_end: str = "21:00",
    route_provider: Callable[..., Awaitable[dict[str, Any]]] = get_route,
    hard_constraints: dict[str, Any] | None = None,
) -> FeasibilityReport:
    if party_size < 1:
        raise ValueError("party_size must be at least one")

    issues: list[str] = []
    warnings: list[str] = []
    verified = True
    estimated_cost = 0.0
    total_distance = 0.0
    total_travel = 0
    forecast_map = {item.get("date"): item for item in (forecasts or [])}
    constraints = hard_constraints or {}

    used_ids = {stop.get("place_id") for day in days for stop in day}
    if set(constraints.get("required_place_ids", [])) - used_ids:
        issues.append("The itinerary omits a required place")
    if used_ids.intersection(constraints.get("excluded_place_ids", [])):
        issues.append("The itinerary contains an excluded place")

    day_start = _minutes(daily_start)
    day_end = _minutes(daily_end)
    if day_end <= day_start:
        raise ValueError("daily_end must be later than daily_start")

    for index, stops in enumerate(days):
        calendar_day = start_date + timedelta(days=index)
        forecast = forecast_map.get(calendar_day.isoformat())
        outdoor_stops = False
        previous_place = None
        previous_end = None

        for stop in stops:
            place_id = stop.get("place_id")
            place = places_by_id.get(place_id)
            if place is None:
                issues.append(f"Day {index + 1}: unknown place id {place_id}")
                continue

            name = _read(place, "name", place_id)
            start = _minutes(stop.get("start_time", "00:00"))
            end = _minutes(stop.get("end_time", "00:00"))

            if start < day_start or end > day_end:
                issues.append(f"Day {index + 1}: {name} is outside the planned day")
            if end <= start:
                issues.append(f"Day {index + 1}: invalid stop time for {name}")

            opening = _read(place, "open_time")
            closing = _read(place, "close_time")
            if opening and closing:
                if start < _minutes(str(opening)[:5]) or end > _minutes(str(closing)[:5]):
                    issues.append(
                        f"Day {index + 1}: {name} is outside listed opening hours"
                    )
            else:
                warnings.append(f"Opening hours are unknown for {name}")
                verified = False

            indoor = bool(_read(place, "is_indoor", False))
            outdoor_stops = outdoor_stops or not indoor
            if constraints.get("must_be_indoor") is True and not indoor:
                issues.append(f"{name} violates the indoor-only constraint")
            if constraints.get("accessibility_notes"):
                warnings.append(
                    "Accessibility notes need manual verification against venue details"
                )
                verified = False

            price = _read(place, "ticket_price")
            if price is None:
                warnings.append(f"Ticket price is unknown for {name}")
                verified = False
            else:
                estimated_cost += max(0.0, float(price)) * party_size

            if previous_place is not None and previous_end is not None:
                origin = _coordinates(previous_place)
                destination = _coordinates(place)

                if origin is None or destination is None:
                    warnings.append(
                        "A route leg is missing coordinates; travel time cannot be verified"
                    )
                    verified = False
                else:
                    try:
                        route = await route_provider(origin, destination, "driving")
                    except HTTPException:
                        distance = haversine_km(origin, destination)
                        route = {
                            "distance_km": distance,
                            "duration_mins": max(1, round(distance / 25 * 60)),
                            "verified": False,
                        }
                        warnings.append(
                            "Maps service unavailable; travel time uses a rough distance estimate"
                        )
                        verified = False

                    travel = max(0, int(route.get("duration_mins", 0)))
                    total_distance += max(0.0, float(route.get("distance_km", 0)))
                    total_travel += travel

                    if start - previous_end < travel:
                        issues.append(
                            f"Day {index + 1}: travel time does not fit between consecutive stops"
                        )
                    if not route.get("verified", False):
                        warnings.append(
                            "At least one route uses an estimate rather than a verified route"
                        )
                        verified = False

            previous_place, previous_end = place, end

        if outdoor_stops:
            if not forecast or not forecast.get("available"):
                warnings.append(
                    f"Weather forecast unavailable for {calendar_day.isoformat()}"
                )
                verified = False
            elif float(forecast.get("rain_probability_percent") or 0) >= 70:
                issues.append(
                    f"Day {index + 1}: high rain probability conflicts with outdoor activities"
                )

    if estimated_cost > float(total_budget):
        issues.append("Known ticket costs exceed the total trip budget")

    warnings.append(
        "This estimate includes known ticket prices; meals, transport and accommodation may be additional."
    )

    return FeasibilityReport(
        feasible=not issues,
        verified=verified,
        issues=issues,
        warnings=warnings,
        estimated_cost=round(estimated_cost, 2),
        route_distance_km=round(total_distance, 2),
        route_duration_mins=total_travel,
    )


def _minutes(value: str) -> int:
    try:
        hour, minute = map(int, value[:5].split(":"))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError
        return hour * 60 + minute
    except (TypeError, ValueError) as exc:
        raise ValueError("Time must use HH:MM") from exc


def _read(item: Any, key: str, default: Any = None) -> Any:
    return item.get(key, default) if isinstance(item, dict) else getattr(item, key, default)


def _coordinates(place: Any) -> tuple[float, float] | None:
    latitude = _read(place, "latitude")
    longitude = _read(place, "longitude")
    if latitude is None or longitude is None:
        return None
    return float(latitude), float(longitude)