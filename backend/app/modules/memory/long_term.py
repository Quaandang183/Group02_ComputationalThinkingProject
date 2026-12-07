"""Aggregate stored traveler preferences for group recommendations."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from ..recommendation.reranker import RankedPlace, field, normalized, rank_places


@dataclass(frozen=True)
class SharedGroupProfile:
    """Represent group preferences without exposing individual member profiles."""

    travel_styles: tuple[str, ...] = ()
    food_preferences: tuple[str, ...] = ()
    disliked_tags: tuple[str, ...] = ()
    budget_level: str | None = None
    member_count: int = 0


def _labels(values: object) -> dict[str, str]:
    if not isinstance(values, (list, tuple, set, frozenset)):
        return {}
    labels = {}
    for value in sorted(v for v in values if isinstance(v, str) and v.strip()):
        label = " ".join(value.split())
        labels.setdefault(normalized(label), label)
    return labels


def build_shared_group_profile(member_profiles: Iterable[object]) -> SharedGroupProfile:
    """Combine one Backend-authorized profile per member, using None when missing.

    Positive interests require a strict majority. Keep any member's dislikes,
    and use the lowest known budget level as the default for shared choices.
    """
    profiles = list(member_profiles)
    minimum_votes = len(profiles) // 2 + 1
    denied = set().union(*(_labels(field(p, "disliked_tags")) for p in profiles))
    budget_order = {"tiết kiệm": "Tiết kiệm", "trung bình": "Trung bình", "cao": "Cao"}
    budgets = {normalized(field(p, "budget_level")) for p in profiles}

    def shared(key: str) -> tuple[str, ...]:
        votes: Counter[str] = Counter()
        labels: dict[str, str] = {}
        for profile in profiles:
            member_labels = _labels(field(profile, key))
            votes.update(member_labels.keys())
            for canonical, display in member_labels.items():
                labels[canonical] = min(labels.get(canonical, display), display)
        return tuple(
            labels[canonical] for canonical in sorted(votes, key=lambda item: (-votes[item], item))
            if votes[canonical] >= minimum_votes and canonical not in denied
        )

    return SharedGroupProfile(
        travel_styles=shared("travel_styles"),
        food_preferences=shared("food_preferences"),
        disliked_tags=tuple(sorted(denied)),
        budget_level=next((label for key, label in budget_order.items() if key in budgets), None),
        member_count=len(profiles),
    )


def recommend_group_places(
    member_profiles: Iterable[object],
    candidates: Iterable[object],
    *,
    exclude_ids: Iterable[str] = (),
) -> list[RankedPlace]:
    """Rank Backend-filtered candidates using the current group preferences."""
    profile = build_shared_group_profile(member_profiles)
    return rank_places(candidates, profile, exclude_ids=exclude_ids)
