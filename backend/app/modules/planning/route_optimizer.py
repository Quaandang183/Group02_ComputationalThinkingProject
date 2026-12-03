"""Optimize daily TripWise stop order using directed road travel times."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable, Collection, Mapping
from itertools import permutations
from math import ceil
from pathlib import Path

from .prompts import DraftDay, DraftStop, PlanDraft

Leg = tuple[str, str]
TravelTimes = Mapping[Leg, float | None]
RoadLookup = Callable[[dict[str, float], dict[str, float]], Mapping[str, object] | None]
OpeningWindows = Mapping[tuple[int, str], Collection[tuple[str, str]]]
RouteOptimizer = Callable[[PlanDraft], PlanDraft | None]
MAX_EXACT_STOPS = 7


def _coordinate(value: object, limit: int) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return round(value, 6) if -limit <= value <= limit else None


def load_colab_coordinates(path: str | Path) -> dict[str, dict[str, float]]:
    """Read the enriched Colab export; exclude missing or ambiguous coordinates.

    Exported place_id is the exact ORM Place.id value. This is a consistency
    check within this export, not independent verification of a location.
    """
    with Path(path).open(encoding="utf-8-sig") as stream:
        rows = json.load(stream)
    if not isinstance(rows, list):
        raise ValueError("Expected a JSON list from dalat_enriched_places.json")

    points_by_id: dict[str, set[tuple[float, float]]] = defaultdict(set)
    ids_by_point: dict[tuple[float, float], set[str]] = defaultdict(set)
    for row in rows:
        if not isinstance(row, dict):
            continue
        place_id, point = row.get("place_id"), row.get("coordinates")
        if not isinstance(place_id, str) or not place_id.strip() or not isinstance(point, dict):
            continue
        lat = _coordinate(point.get("lat"), 90)
        lng = _coordinate(point.get("lng"), 180)
        if lat is None or lng is None:
            continue
        points_by_id[place_id].add((lat, lng))
        ids_by_point[lat, lng].add(place_id)

    coordinates = {}
    for place_id, points in points_by_id.items():
        if len(points) != 1:
            continue
        lat, lng = next(iter(points))
        if len(ids_by_point[lat, lng]) == 1:
            coordinates[place_id] = {"lat": lat, "lng": lng}
    return coordinates


def _minute(clock: str) -> int:
    if len(clock) != 5 or not clock.isascii() or clock[2] != ":" or not (
        clock[:2].isdigit() and clock[3:].isdigit()
    ):
        raise ValueError("Expected a time in HH:MM format")
    hour, minute = int(clock[:2]), int(clock[3:])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("Time must be within the same day")
    return hour * 60 + minute


def _clock(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _drive_minutes(value: object) -> int | None:
    # Zero for distinct IDs often indicates invalid or coincident routing data.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not 0 < value < 24 * 60:
        return None
    return ceil(value)


def _schedule_day(
    day: DraftDay,
    travel: Callable[[str, str], int | None],
    locked_ids: Collection[str],
    opening_windows: OpeningWindows,
) -> list[DraftStop] | None:
    stops = day.stops
    starts = [_minute(s.start_time) for s in stops]
    ends = [_minute(s.end_time) for s in stops]
    earliest, latest = starts[0], ends[-1]
    original = tuple(range(len(stops)))
    fixed = {i for i, stop in enumerate(stops) if stop.place_id in locked_ids}
    movable = tuple(i for i in original if i not in fixed)
    windows: list[list[tuple[int, int]]] = []
    for stop in stops:
        raw = opening_windows.get((day.day_number, stop.place_id))
        if raw is None:
            windows.append([(earliest, latest)])
            continue
        intervals = sorted((_minute(start), _minute(end)) for start, end in raw)
        if any(start >= end for start, end in intervals):
            raise ValueError("Opening windows must end after they start")
        windows.append(intervals)

    best_key = None
    best_times = None
    orders = permutations(movable) if len(movable) <= MAX_EXACT_STOPS else (movable,)
    for candidate in orders:
        remaining = iter(candidate)
        order = tuple(i if i in fixed else next(remaining) for i in original)
        available = earliest
        previous = None
        total_drive = 0
        times = []
        for i in order:
            if previous is not None:
                leg = travel(stops[previous].place_id, stops[i].place_id)
                if leg is None:
                    break
                total_drive += leg
                available += leg
                if best_key is not None and total_drive > best_key[0]:
                    break
            duration = ends[i] - starts[i]
            start = None
            for opens, closes in windows[i]:
                lower = max(available, opens)
                proposed = starts[i] if i in fixed else lower
                if lower <= proposed and proposed + duration <= min(closes, latest):
                    start = proposed
                    break
            if start is None:
                break
            available = start + duration
            times.append((i, start, available))
            previous = i
        else:
            key = (total_drive, order != original, available, order)
            if best_key is None or key < best_key:
                best_key, best_times = key, times

    if best_times is None:
        return None
    return [
        DraftStop.model_validate({
            **stops[i].model_dump(),
            "start_time": _clock(start),
            "end_time": _clock(end),
        })
        for i, start, end in best_times
    ]


def optimize_route(
    draft: PlanDraft,
    travel_minutes: TravelTimes,
    *,
    locked_place_ids: Collection[str] = (),
    opening_windows: OpeningWindows | None = None,
) -> PlanDraft | None:
    """Use a directed Maps/OSRM matrix in minutes; missing legs are unavailable."""
    return _optimize(draft, travel_minutes.get, locked_place_ids, opening_windows)


def _optimize(
    draft: PlanDraft,
    get_minutes: Callable[[Leg], object],
    locked_place_ids: Collection[str],
    opening_windows: OpeningWindows | None,
) -> PlanDraft | None:
    cache: dict[Leg, int | None] = {}

    def travel(origin: str, destination: str) -> int | None:
        if origin == destination:
            return 0
        leg = origin, destination
        if leg not in cache:
            cache[leg] = _drive_minutes(get_minutes(leg))
        return cache[leg]

    locked_ids = frozenset(locked_place_ids)
    days = []
    for day in draft.days:
        stops = _schedule_day(day, travel, locked_ids, opening_windows or {})
        if stops is None:
            return None
        days.append({"day_number": day.day_number, "stops": [s.model_dump() for s in stops]})
    return PlanDraft.model_validate({"days": days})


def make_colab_route_optimizer(
    places_json: str | Path,
    road_lookup: RoadLookup,
    *,
    locked_place_ids: Collection[str] = (),
    opening_windows: OpeningWindows | None = None,
) -> RouteOptimizer:
    """Bind Colab places and a Maps/OSRM lookup for replan_stop.

    The lookup receives the same lat/lng dictionaries as Colab get_road_route.
    Return a result with duration_minutes, or None for unverified routes.
    The caller handles provider errors, traffic assumptions, and cache expiry.
    """
    coordinates = load_colab_coordinates(places_json)
    locked_ids = frozenset(locked_place_ids)

    def get_minutes(leg: Leg) -> object:
        origin, destination = (coordinates.get(place_id) for place_id in leg)
        if origin is None or destination is None:
            return None
        result = road_lookup(origin.copy(), destination.copy())
        return result.get("duration_minutes") if result is not None else None

    def optimize(draft: PlanDraft) -> PlanDraft | None:
        return _optimize(draft, get_minutes, locked_ids, opening_windows)

    return optimize
