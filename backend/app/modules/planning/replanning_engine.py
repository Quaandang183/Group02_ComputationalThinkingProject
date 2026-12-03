"""Replace one rejected stop only when Backend confirms feasibility."""
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal

from pydantic import ValidationError

from ..recommendation.reranker import field, normalized, rank_places
from .prompts import PlanDraft

OptimizeRoute = Callable[[PlanDraft], PlanDraft | None]
CheckFeasible = Callable[[PlanDraft], bool | None]


@dataclass(frozen=True)
class ReplanResult:
    status: Literal["proposed", "no_replacement", "not_verified"]
    plan: PlanDraft | None = None
    replacement_place_id: str | None = None


def _place_counts(plan: PlanDraft) -> dict[int, Counter[str]]:
    return {d.day_number: Counter(s.place_id for s in d.stops) for d in plan.days}


def replan_stop(plan: PlanDraft, *, day_number: int, stop_index: int, rejected_place_id: str,
                feedback_reason: str, candidates: Iterable[object], optimize_route: OptimizeRoute,
                check_feasible: CheckFeasible, profile: object = None,
                excluded_place_ids: Iterable[str] = (), locked_place_ids: Iterable[str] = (),
                max_attempts: int = 5) -> ReplanResult:
    """Use backend-filtered candidates. Index is zero-based; None means unavailable."""
    if not 1 <= day_number <= len(plan.days):
        raise ValueError("Unknown itinerary day")
    day = plan.days[day_number - 1]
    if not 0 <= stop_index < len(day.stops) or day.stops[stop_index].place_id != rejected_place_id:
        raise ValueError("Feedback does not refer to the current stop")
    if not 1 <= len(" ".join(feedback_reason.split())) <= 500 or not 1 <= max_attempts <= 20:
        raise ValueError("Invalid feedback or attempt count")
    if rejected_place_id in set(locked_place_ids):
        raise ValueError("A required stop cannot be replaced")

    used = {s.place_id for d in plan.days for s in d.stops}
    ranked = rank_places(candidates, profile, exclude_ids=used | set(excluded_place_ids))
    if not ranked:
        return ReplanResult("no_replacement")
    if any(word in normalized(feedback_reason) for word in ("mưa", "ngoài trời", "rain", "outdoor")):
        ranked.sort(key=lambda item: field(item.place, "is_indoor") is not True)

    for item in ranked[:max_attempts]:
        data = plan.model_dump()
        data["days"][day_number - 1]["stops"][stop_index].update(
            place_id=item.place_id, ai_reason="Địa điểm thay thế theo phản hồi của bạn.",
        )
        try:
            draft = PlanDraft.model_validate(data)
            expected = _place_counts(draft)
            optimized = optimize_route(draft)
            if optimized is None:
                continue
            checked = PlanDraft.model_validate(optimized.model_dump())
        except ValidationError:
            continue
        if _place_counts(checked) == expected and check_feasible(checked.model_copy(deep=True)) is True:
            return ReplanResult("proposed", checked, item.place_id)
    return ReplanResult("not_verified")
