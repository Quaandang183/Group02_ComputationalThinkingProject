"""Rank TripWise candidates by traveller preferences and discovery mode."""
import math
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any


def field(obj: object, name: str, default: Any = None) -> Any:
    return obj.get(name, default) if isinstance(obj, Mapping) else getattr(obj, name, default)


def normalized(value: object) -> str:
    return " ".join(unicodedata.normalize("NFC", str(value)).casefold().split())


def tags(value: object) -> set[str]:
    if not isinstance(value, (list, tuple, set, frozenset)):
        return set()
    return {normalized(item) for item in value if isinstance(item, str) and item.strip()}


@dataclass(frozen=True)
class RankedPlace:
    place_id: str
    match_score: int | None
    rank_score: float
    place: object


def rank_places(places: Iterable[object], profile: object = None, *,
                exclude_ids: Iterable[str] = (), previously_suggested_ids: Iterable[str] = (),
                prefer_new: bool = False) -> list[RankedPlace]:
    wanted = tags(field(profile, "travel_styles")) | tags(field(profile, "food_preferences"))
    disliked = tags(field(profile, "disliked_tags"))
    seen, previous = set(exclude_ids), set(previously_suggested_ids)
    results = []
    for place in places:
        pid = field(place, "id")
        if not isinstance(pid, str) or not pid.strip() or pid in seen:
            continue
        seen.add(pid)
        labels = tags(field(place, "tags"))
        category = field(place, "category")
        if isinstance(category, str) and category.strip():
            labels.add(normalized(category))
        penalty = 25 * min(len(disliked & labels), 2)
        match = max(0, round(100 * len(wanted & labels) / len(wanted)) - penalty) if wanted and labels else None
        score = float(match if match is not None else -penalty)
        if prefer_new and pid in previous:
            score -= 20
        results.append(RankedPlace(pid, match, score, place))

    def rating(item: RankedPlace) -> float:
        try:
            value = float(field(item.place, "rating_score"))
        except (TypeError, ValueError, OverflowError):
            return 0.0
        return value if math.isfinite(value) and 0 <= value <= 5 else 0.0

    return sorted(results, key=lambda item: (-item.rank_score, -rating(item), item.place_id))
