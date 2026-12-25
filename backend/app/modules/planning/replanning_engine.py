"""Replan a rejected stop and propose verifiable responses to disruptions."""
import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import date
from math import isfinite
from typing import Any, Literal

import httpx
from fastapi import HTTPException
from pydantic import ValidationError
from app.modules.recommendation.reranker import can_repeat_across_days, field, normalized, rank_places
from app.modules.planning.feasibility_checker import _coordinates, _minutes, replacement_scope
from app.modules.planning.opening_hours_service import evaluate_opening_hours
from app.modules.planning.place_cost_service import estimate_place_cost
from app.modules.planning.prompts import NoticeTrigger, PlanDraft, format_replan_notice
from app.modules.tool_usage.maps_service import haversine_km

OptimizeRoute = Callable[[PlanDraft], PlanDraft | None]
CheckFeasible = Callable[[PlanDraft], bool | None]
RoadDistanceKm = Callable[[str, str], float | None]


@dataclass(frozen=True)
class ReplanResult:
    status: Literal["proposed", "no_replacement", "not_verified"]
    plan: PlanDraft | None = None
    replacement_place_id: str | None = None


def _place_counts(plan: PlanDraft) -> dict[int, Counter[str]]:
    return {d.day_number: Counter(s.place_id for s in d.stops) for d in plan.days}


def _locked_slots(plan: PlanDraft, locked: set[str]) -> dict[tuple[int, int], tuple[str, str, str]]:
    return {(day.day_number,index):(stop.place_id,stop.start_time,stop.end_time)
        for day in plan.days for index,stop in enumerate(day.stops) if stop.place_id in locked}


def replan_stop(plan: PlanDraft, *, day_number: int, stop_index: int, rejected_place_id: str,
                feedback_reason: str, candidates: Iterable[object], optimize_route: OptimizeRoute,
                check_feasible: CheckFeasible, profile: object = None,
                excluded_place_ids: Iterable[str] = (), locked_place_ids: Iterable[str] = (),
                max_attempts: int = 5) -> ReplanResult:
    """Original AI interface: preserve locked stops, verify each optimized proposal."""
    if not 1<=day_number<=len(plan.days): raise ValueError("Unknown itinerary day")
    day=plan.days[day_number-1]
    if not 0<=stop_index<len(day.stops) or day.stops[stop_index].place_id!=rejected_place_id: raise ValueError("Feedback does not refer to the current stop")
    if not 1<=len(" ".join(feedback_reason.split()))<=500 or not 1<=max_attempts<=20: raise ValueError("Invalid feedback or attempt count")
    locked=set(locked_place_ids)
    if rejected_place_id in locked: raise ValueError("A required stop cannot be replaced")
    slots=_locked_slots(plan,locked)
    used={s.place_id for d in plan.days for s in d.stops}
    ranked=rank_places(candidates,profile,exclude_ids=used|set(excluded_place_ids))
    if not ranked: return ReplanResult("no_replacement")
    if any(word in normalized(feedback_reason) for word in ("mưa","ngoài trời","rain","outdoor")):
        ranked.sort(key=lambda item:field(item.place,"is_indoor") is not True)
    empty_days = {d.day_number for d in plan.days if not d.stops}
    validation_ctx = {"transport_only_days": empty_days} if empty_days else None
    for item in ranked[:max_attempts]:
        data=plan.model_dump(); data["days"][day_number-1]["stops"][stop_index].update(place_id=item.place_id,ai_reason="Địa điểm thay thế theo phản hồi của bạn.")
        try:
            draft=PlanDraft.model_validate(data, context=validation_ctx); expected=_place_counts(draft)
            optimized=optimize_route(draft)
            if optimized is None: continue
            checked=PlanDraft.model_validate(optimized.model_dump(), context=validation_ctx)
        except ValidationError: continue
        if _place_counts(checked)==expected and _locked_slots(checked,locked)==slots and check_feasible(checked.model_copy(deep=True)) is True:
            return ReplanResult("proposed",checked,item.place_id)
    return ReplanResult("not_verified")


_NOTICE_TYPES={"rain":"WEATHER","traffic":"TRAFFIC","closure":"CLOSED"}
_INCIDENT_REASONS={"rain":"Dự báo mưa","traffic":"Ùn tắc giao thông","closure":"Điểm đến đóng cửa"}


@dataclass(frozen=True)
class IncidentReplan:
    result: ReplanResult
    notification: dict[str,object]


def suggest_nearby_replan(plan: PlanDraft, *, day_number: int, stop_index: int, affected_place: object,
        trigger: NoticeTrigger,candidates: Iterable[object],road_distance_km: RoadDistanceKm,
        optimize_route: OptimizeRoute,check_feasible: CheckFeasible,profile: object=None,
        locked_place_ids: Iterable[str]=(),excluded_place_ids: Iterable[str]=(),radius_km: float=5.0) -> IncidentReplan:
    """Original synchronous AI interface, retained for other modules."""
    if trigger not in _NOTICE_TYPES: raise ValueError("Unsupported disruption")
    if isinstance(radius_km,bool) or not isfinite(radius_km) or radius_km<=0: raise ValueError("Search radius must be positive and finite")
    affected_id=field(affected_place,"id")
    if not 1<=day_number<=len(plan.days): raise ValueError("Unknown itinerary day")
    day=plan.days[day_number-1]
    if not 0<=stop_index<len(day.stops) or day.stops[stop_index].place_id!=affected_id: raise ValueError("Incident does not refer to the current stop")
    locked=set(locked_place_ids); excluded=set(excluded_place_ids)|{s.place_id for d in plan.days for s in d.stops}
    nearby={}; result=ReplanResult("no_replacement")
    if affected_id not in locked:
        for place in candidates:
            pid=field(place,"id")
            if not isinstance(pid,str) or not pid.strip() or pid in excluded or pid in nearby: continue
            if trigger=="rain" and field(place,"is_indoor") is not True: continue
            distance=road_distance_km(affected_id,pid)
            if isinstance(distance,(int,float)) and not isinstance(distance,bool) and 0<=distance<=radius_km: nearby[pid]=place
        result=replan_stop(plan,day_number=day_number,stop_index=stop_index,rejected_place_id=affected_id,
            feedback_reason=_INCIDENT_REASONS[trigger],candidates=nearby.values(),optimize_route=optimize_route,
            check_feasible=check_feasible,profile=profile,excluded_place_ids=excluded,locked_place_ids=locked)
    suggested_id=result.replacement_place_id; action={}; new_name=None
    if result.status=="proposed" and suggested_id is not None:
        new_name=str(field(nearby[suggested_id],"name") or "địa điểm được đề xuất")
        action={"day_number":day_number,"stop_index":stop_index,"affected_place_id":affected_id,"suggested_place_id":suggested_id}
    title,message=format_replan_notice(trigger,str(field(affected_place,"name") or "điểm hẹn"),new_name)
    return IncidentReplan(result,{"type":_NOTICE_TYPES[trigger],"title":title,"message":message,"action_payload":action})


@dataclass(frozen=True)
class ReplacementEvidence:
    """A verified replacement with the original full-trip feasibility report."""

    full_trip_report: Any
    verified: bool = True

    @property
    def budget_certain(self) -> bool:
        """False while any trip cost is unknown, so the total cannot be promised to fit the budget."""
        return bool(getattr(self.full_trip_report, "_cost_complete", False))

    def as_dict(self) -> dict:
        """Return the Backend's existing full-trip report, including its global flags."""
        return self.full_trip_report.as_dict()


@dataclass(frozen=True)
class AsyncReplanResult:
    plan: PlanDraft | None
    candidate: Any | None
    report: Any | None
    reason: str | None = None
    reference: Any | None = None


async def propose_replacement(plan: PlanDraft, *, day_number: int, stop_index: int, affected_place: Any,
        candidates: Iterable[Any], check_feasible: Callable[[PlanDraft], Awaitable[Any]],
        trigger: str="feedback", radius_km: float | None=None, max_attempts: int=8,
        verification_timeout_seconds: float=8.0, visit_date: date | None=None,
        profile: Any = None, preview_only: bool = False, edit_ranking=None) -> AsyncReplanResult:
    """Async Backend adapter: choose unused catalog ID, check each candidate without mutation.

    For weather, only indoor alternatives (is_indoor is True, never None/False) are accepted.
    Missing/invalid GPS candidates are rejected when distance or incident routing is required.
    Candidates known to be closed for the target slot on ``visit_date`` are pre-filtered out
    before consuming verification attempts.
    When ``profile`` is supplied, user travel-style/preference affinity prioritizes matching
    nearby candidates without relaxing proximity, indoor, opening-hours, or feasibility checks.
    """
    if not 1<=day_number<=len(plan.days): raise ValueError("Unknown day")
    day=plan.days[day_number-1]; affected_id=field(affected_place,"id")
    if not 0<=stop_index<len(day.stops) or day.stops[stop_index].place_id!=affected_id: raise ValueError("Stale stop")
    if not 1<=max_attempts<=20: raise ValueError("Invalid attempt limit")
    if trigger == "traffic" and stop_index == 0:
        return AsyncReplanResult(None, None, None)
    if not isfinite(verification_timeout_seconds) or verification_timeout_seconds <= 0:
        raise ValueError("Verification timeout must be positive and finite")
    target_stop = day.stops[stop_index]
    try:
        slot_start, slot_end = _minutes(target_stop.start_time), _minutes(target_stop.end_time)
    except ValueError:
        slot_start, slot_end = None, None
    affected_coords = _coordinates(affected_place)
    affected_is_lodging = can_repeat_across_days(affected_place)
    transit_labels = {"flight", "bus", "train", "intercity_transport", "chuyến bay", "xe khách", "tàu hỏa"}
    old_ticket_price = field(affected_place, "ticket_price")
    if old_ticket_price is None:
        affected_cost = estimate_place_cost(affected_place, party_size=1)
        if affected_cost.known_exact is not None:
            old_ticket_price = float(affected_cost.known_exact)
    used={stop.place_id for d in plan.days for stop in d.stops}; eligible=[]
    for place in candidates:
        pid=field(place,"id")
        if not pid or pid in used or field(place,"verification_status")!="verified": continue
        cat_labels = {normalized(label) for label in str(field(place, "category") or "").split(",") if label.strip()}
        if cat_labels & transit_labels or field(place, "kind") == "intercity_transport":
            continue
        if not affected_is_lodging and can_repeat_across_days(place):
            continue
        if trigger=="rain" and field(place,"is_indoor") is not True: continue
        if slot_start is not None and slot_end is not None:
            hours_eval = evaluate_opening_hours(place, slot_start, slot_end, visit_date=visit_date)
            if hours_eval.fits is False:
                continue
        cand_coords = _coordinates(place)
        if trigger in ("rain", "traffic", "closure") and cand_coords is None:
            continue
        dist=float("inf")
        if affected_coords is not None and cand_coords is not None:
            try:
                dist = haversine_km(affected_coords, cand_coords)
            except (TypeError, ValueError):
                dist = float("inf")
        if radius_km is not None and dist > radius_km:
            continue
        score=float(field(place,"rating_score",0) or 0)
        eligible.append((dist, score, str(pid), place))

    pref_scores: dict[str, tuple[int, float]] = {}
    if profile is not None and eligible:
        for ranked_item in rank_places([entry[3] for entry in eligible], profile):
            pref_scores[str(ranked_item.place_id)] = (
                int(ranked_item.disliked_tag_matches),
                float(ranked_item.rank_score),
            )

    ranked = []
    for dist, score, pid_str, place in eligible:
        if pref_scores:
            disliked, pref_rank = pref_scores.get(pid_str, (0, 0.0))
            sort_key = (disliked, -pref_rank, dist, -score, pid_str)
        else:
            sort_key = (dist, -score, pid_str)
        if preview_only:
            # Prefer places with verifiable hours and weather evidence.
            known_hours = evaluate_opening_hours(place, slot_start, slot_end, visit_date=visit_date).fits is True
            sort_key = (not known_hours, field(place, "is_indoor") is None, *sort_key)
        ranked.append((sort_key, place))

    empty_days = {d.day_number for d in plan.days if not d.stops}
    validation_ctx = {"transport_only_days": empty_days} if empty_days else None
    ordered = [place for _, place in sorted(ranked, key=lambda item: item[0])]
    if preview_only and edit_ranking is not None:
        ordered = edit_ranking.filter_choices(ordered)
        ordered = await edit_ranking.rank(ordered, target_stop.start_time, target_stop.end_time)
        # Avoid spending the same time budget on multiple venues sharing one route.
        unique, repeated, seen = [], [], set()
        for venue in ordered:
            coords = _coordinates(venue)
            if coords is not None and coords in seen:
                repeated.append(venue)
            else:
                unique.append(venue)
                seen.add(coords)
        ordered = unique + repeated
        if not ordered:
            return AsyncReplanResult(None, None, None, "NO_MATCH")
    reason = "NO_MATCH" if not ranked else "NOT_VERIFIED"
    reference = None

    async def evaluate(candidate):
        data = plan.model_dump()
        data["days"][day_number - 1]["stops"][stop_index].update(
            place_id=field(candidate, "id"),
            ai_reason="Điểm thay thế phù hợp với lịch trình hiện tại.",
        )
        try:
            changed = PlanDraft.model_validate(data, context=validation_ctx)
        except ValidationError:
            return None, None
        with replacement_scope(day_number, stop_index):
            if preview_only and edit_ranking is not None:
                # A deliberate one-venue recheck can wait for both adjacent legs.
                limit = 33.0 if getattr(edit_ranking, "verify_place_id", None) else 7.5
                async with asyncio.timeout(limit):
                    report = await check_feasible(changed)
            else:
                report = await check_feasible(changed)
        return changed, report


    async def bounded(candidate):
        try:
            return await evaluate(candidate)
        except (TimeoutError, httpx.TimeoutException):
            if not preview_only or edit_ranking is None:
                raise
            return None, "TIMEOUT"
        except httpx.RequestError:
            if not preview_only or edit_ranking is None:
                raise
            return None, "NETWORK"

    # Only run independent, read-only edit checks in parallel. Keep ranked order.
    width = 2 if preview_only and edit_ranking is not None else 1
    pending = []
    batch = []
    current_check = None
    try:
        async with asyncio.timeout(verification_timeout_seconds):
            for offset in range(0, min(len(ordered), max_attempts), width):
                batch = ordered[offset:min(offset + width, max_attempts)]
                failed_routes = 0
                pending = [asyncio.create_task(bounded(p)) for p in batch]
                for candidate, task in zip(batch, pending):
                    current_check = candidate
                    changed, report = await task
                    current_check = None
                    if changed is None:
                        if report:
                            failed_routes += 1
                        if report and reference is None:
                            reference, reason = candidate, report
                        continue
                    scoped_check = getattr(report, "replacement_is_verified", None)
                    price_rule = {"allow_unknown_old_price": True} if preview_only else {}
                    verified = (
                        scoped_check(day_number, stop_index, old_ticket_price, traffic=trigger == "traffic", **price_rule)
                        if scoped_check is not None else trigger != "traffic" and report.feasible and report.verified
                    )
                    if verified:
                        return AsyncReplanResult(changed, candidate, ReplacementEvidence(report))
                    if preview_only and reference is None and getattr(report, "feasible", False):
                        target = (day_number, stop_index)
                        legs = getattr(report, "_route_verified", {})
                        if any(legs.get(key) is False for key in (target, (day_number, stop_index + 1))):
                            reason = "ROUTE_UNVERIFIED"
                            if (getattr(report, "_stop_verified", {}).get(target)
                                    and not any("không đủ thời gian" in str(w).casefold() for w in report.warnings)):
                                reference = candidate
                pending = []
                if reference is not None and edit_ranking is not None and (offset >= 2 or failed_routes == len(batch)):
                    break
    except (TimeoutError, httpx.TimeoutException):
        if preview_only and edit_ranking is not None and reference is None:
            reference = current_check
        if reference is None or reference is current_check:
            reason = "TIMEOUT"
    except httpx.RequestError:
        reason = "NETWORK"
    except HTTPException as exc:
        if exc.status_code not in {408, 429, 502, 503, 504}:
            raise
        reason = "RATE_LIMIT" if exc.status_code == 429 else "NETWORK"
    finally:
        if pending:
            for task in pending:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
    return AsyncReplanResult(None, None, None, reason if preview_only else None, reference)
