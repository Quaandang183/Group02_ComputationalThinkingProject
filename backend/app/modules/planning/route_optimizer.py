"""Sắp xếp điểm tham quan theo thuật toán Greedy gần nhất."""
from __future__ import annotations

import math
from typing import Any, Callable, Iterable

from app.modules.planning.prompts import DraftDay, DraftStop, PlanDraft
from app.modules.tool_usage.maps_service import get_route, haversine_km


def _value(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def _coordinates(place: Any) -> tuple[float, float] | None:
    latitude = _value(place, "latitude", _value(place, "lat"))
    longitude = _value(place, "longitude", _value(place, "lng"))

    try:
        latitude = float(latitude)
        longitude = float(longitude)
    except (TypeError, ValueError):
        return None

    if (
        not math.isfinite(latitude)
        or not math.isfinite(longitude)
        or not -90 <= latitude <= 90
        or not -180 <= longitude <= 180
    ):
        return None

    return latitude, longitude


def optimize_route_greedy(
    places: Iterable[Any],
    *,
    start: tuple[float, float] | None = None,
    distance_fn: Callable[
        [tuple[float, float], tuple[float, float]], float
    ] = haversine_km,
) -> list[Any]:
    """Chọn lần lượt địa điểm gần nhất; giữ địa điểm đầu nếu không có điểm xuất phát."""
    remaining = list(places)
    if len(remaining) < 2:
        return remaining

    if start is None:
        ordered = [remaining.pop(0)]
        current = _coordinates(ordered[0])
    else:
        ordered = []
        current = start

    while remaining:
        if current is None:
            # Không có tọa độ để tính khoảng cách, giữ thứ tự các điểm còn lại.
            ordered.extend(remaining)
            break

        reachable = []
        for index, place in enumerate(remaining):
            point = _coordinates(place)
            if point is not None:
                reachable.append(
                    (distance_fn(current, point), str(_value(place, "id", "")), index)
                )

        if not reachable:
            ordered.extend(remaining)
            break

        _, _, selected_index = min(reachable)
        selected = remaining.pop(selected_index)
        ordered.append(selected)
        current = _coordinates(selected)

    return ordered


def route_length_km(
    places: Iterable[Any],
    *,
    start: tuple[float, float] | None = None,
) -> float:
    """Tính tổng khoảng cách đường chim bay qua các điểm có tọa độ."""
    total = 0.0
    current = start

    for place in places:
        point = _coordinates(place)
        if point is None:
            continue
        if current is not None:
            total += haversine_km(current, point)
        current = point

    return round(total, 2)


async def optimize_plan_schedule(
    plan: PlanDraft,
    places_by_id: dict[str, Any],
    *,
    daily_start: str = "08:00",
    daily_end: str = "21:00",
) -> PlanDraft | None:
    """Sắp xếp điểm trong từng ngày rồi tạo lại giờ theo thời gian di chuyển.

    Trả về None nếu thứ tự mới không thể hoàn thành trong ngày hoặc trong
    giờ mở cửa của địa điểm.
    """
    cursor_start = _to_minutes(daily_start)
    day_end = _to_minutes(daily_end)

    if day_end <= cursor_start:
        raise ValueError("daily_end phải sau daily_start")

    new_days: list[DraftDay] = []

    for day in plan.days:
        stops_by_id = {stop.place_id: stop for stop in day.stops}

        if len(stops_by_id) != len(day.stops):
            # Tránh làm mất dữ liệu nếu một địa điểm bị lặp trong cùng ngày.
            return None

        places = []
        for stop in day.stops:
            place = places_by_id.get(stop.place_id)
            if place is None:
                return None
            places.append(place)

        ordered_places = optimize_route_greedy(places)
        cursor = cursor_start
        previous_place = None
        scheduled_stops: list[DraftStop] = []

        for place in ordered_places:
            place_id = str(_value(place, "id"))
            original_stop = stops_by_id[place_id]

            original_duration = (
                _to_minutes(original_stop.end_time)
                - _to_minutes(original_stop.start_time)
            )
            if original_duration <= 0:
                return None

            if previous_place is not None:
                origin = _coordinates(previous_place)
                destination = _coordinates(place)

                if origin is not None and destination is not None:
                    route = await get_route(origin, destination, "driving")
                    cursor += max(0, int(route.get("duration_mins", 0)))

            opening = _value(place, "open_time")
            closing = _value(place, "close_time")

            if opening:
                cursor = max(cursor, _to_minutes(str(opening)[:5]))

            end_time = cursor + original_duration

            if end_time > day_end:
                return None
            if closing and end_time > _to_minutes(str(closing)[:5]):
                return None

            scheduled_stops.append(
                DraftStop(
                    place_id=place_id,
                    start_time=_to_clock(cursor),
                    end_time=_to_clock(end_time),
                    ai_reason=original_stop.ai_reason,
                )
            )

            cursor = end_time
            previous_place = place

        new_days.append(
            DraftDay(
                day_number=day.day_number,
                stops=scheduled_stops,
            )
        )

    return PlanDraft(days=new_days)


def _to_minutes(value: str) -> int:
    try:
        hour, minute = map(int, value[:5].split(":"))
    except (TypeError, ValueError) as exc:
        raise ValueError("Thời gian phải theo định dạng HH:MM") from exc

    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("Thời gian phải theo định dạng HH:MM")

    return hour * 60 + minute


def _to_clock(value: int) -> str:
    if not 0 <= value < 24 * 60:
        raise ValueError("Thời gian vượt quá một ngày")
    return f"{value // 60:02d}:{value % 60:02d}"