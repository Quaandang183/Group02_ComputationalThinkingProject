"""Build a grounded itinerary draft using Gemini and the existing Backend contract."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Mapping
from datetime import datetime, timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime

import httpx
from fastapi import HTTPException

from app.core.config import settings
from app.modules.planning.feasibility_checker import (
    _minutes, activity_windows, opening_hours_fit, window_contains,
)
from app.modules.planning.json_schemas import MAX_TRIP_DAYS
from app.modules.planning.opening_hours_service import coerce_visit_date, trip_day_date
from app.modules.planning.place_cost_service import estimate_place_cost, to_decimal_money
from app.modules.planning.prompts import (
    PlanningResponse,
    build_planning_messages,
    planning_response_schema,
    validate_planning_response,
)
from app.modules.recommendation.reranker import shortlist_plan_places

GEMINI_MODEL = "gemini-3.5-flash"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
_ATTEMPT_SECONDS = 28
_GEMINI_BUDGET_SECONDS = 30
_MAX_RETRY_WAIT = 2
_MIN_RETRY_SECONDS = 8
_RETRYABLE = {408, 429, 500, 502, 503, 504}
_LOGGER = logging.getLogger(__name__)


def _sanitize_activity_budget(raw: object) -> dict | None:
    """Keep only allowlisted, safe activity-budget fields for the Gemini payload."""
    if not isinstance(raw, Mapping):
        return None
    allowed_keys = (
        "currency",
        "total_trip_budget_vnd",
        "transport_min_vnd",
        "transport_max_vnd",
        "accommodation_min_vnd",
        "accommodation_max_vnd",
        "logistics_min_vnd",
        "logistics_max_vnd",
        "logistics_cost_status",
        "lower_bound_operator",
        "has_unknown_logistics_costs",
        "has_lower_bound_logistics_costs",
        "remaining_min_vnd",
        "remaining_max_vnd",
        "logistics_exceeds_budget",
        "shortfall_min_vnd",
        "within_budget_certain",
        "scope_note",
    )
    sanitized = {k: raw[k] for k in allowed_keys if k in raw}
    return sanitized or None


def _sanitize_logistics_summary(raw: object) -> dict | None:
    """Keep only allowlisted, non-PII transport/accommodation fields for Gemini."""
    if not isinstance(raw, Mapping):
        return None
    t_keys = (
        "direction",
        "transport_mode",
        "provider_name",
        "departure_location",
        "arrival_location",
        "meeting_location",
        "meeting_at",
        "departure_at",
        "arrival_at",
        "passenger_count",
        "booking_status",
        "selection_state",
        "cost_status",
    )
    a_keys = (
        "place_id",
        "name",
        "accommodation_type",
        "address",
        "checkin_at",
        "checkout_at",
        "nights",
        "room_count",
        "unit_count",
        "guest_count",
        "latitude",
        "longitude",
        "booking_status",
        "selection_state",
        "cost_status",
    )
    transports = [
        {k: leg.get(k) for k in t_keys if k in leg}
        for leg in (raw.get("transportation") or ())
        if isinstance(leg, Mapping) and leg.get("booking_status") != "CANCELLED"
    ]
    accommodations = [
        {k: stay.get(k) for k in a_keys if k in stay}
        for stay in (raw.get("accommodations") or ())
        if isinstance(stay, Mapping) and stay.get("booking_status") != "CANCELLED"
    ]
    if not transports and not accommodations:
        return None
    return {"transportation": transports, "accommodations": accommodations}


def _retry_delay(response: httpx.Response | None) -> float:
    """Honor a provider retry hint within the foreground request budget."""
    raw = response.headers.get("Retry-After") if response is not None else None
    if raw:
        if raw.isascii() and raw.isdecimal():
            return float(int(raw)) if len(raw) < 10 else float("inf")
        try:
            when = parsedate_to_datetime(raw)
            return max(0, (when - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            pass
    return 0.5


async def _request_draft(body: dict) -> str:
    """Allow one transient retry within the Gemini portion of the frontend deadline."""
    clock = asyncio.get_running_loop().time
    deadline = clock() + _GEMINI_BUDGET_SECONDS
    async with httpx.AsyncClient(timeout=_ATTEMPT_SECONDS) as client:
        for attempt in range(2):
            response = None
            started = clock()
            try:
                async with asyncio.timeout(min(_ATTEMPT_SECONDS, deadline - clock())):
                    response = await client.post(
                        GEMINI_URL.format(model=getattr(settings, "GEMINI_MODEL", "") or GEMINI_MODEL),
                        headers={"x-goog-api-key": settings.GEMINI_API_KEY},
                        json=body,
                    )
                response.raise_for_status()
            except httpx.HTTPStatusError:
                code = response.status_code
                delay = _retry_delay(response)
                if (not attempt and code in _RETRYABLE and delay <= _MAX_RETRY_WAIT
                        and clock() + delay + _MIN_RETRY_SECONDS <= deadline):
                    await asyncio.sleep(delay)
                    continue
                if code == 429:
                    raise HTTPException(429, "Gemini đang giới hạn lượt gọi. Vui lòng thử lại sau.") from None
                raise HTTPException(503 if code in _RETRYABLE else 502,
                                    "Gemini chưa thể tạo lịch trình lúc này.") from None
            except (httpx.TransportError, TimeoutError) as exc:
                _LOGGER.warning(
                    "Gemini attempt %s ended after %.1f seconds (%s)",
                    attempt + 1, clock() - started, type(exc).__name__,
                )
                delay = _retry_delay(None)
                if not attempt and clock() + delay + _MIN_RETRY_SECONDS <= deadline:
                    await asyncio.sleep(delay)
                    continue
                raise HTTPException(503, "Kết nối Gemini lỗi hoặc quá thời gian chờ.") from None
            break

    result = response.json()["candidates"][0]
    if result.get("finishReason") not in (None, "STOP"):
        raise ValueError("Gemini did not finish the draft")
    return "".join(part.get("text", "") for part in result["content"]["parts"] if not part.get("thought"))


async def generate_plan(
    context: dict,
    *,
    allowed_place_ids: set[str],
    expected_days: int,
    required_place_ids: set[str] | None = None,
    excluded_place_ids: set[str] | None = None,
) -> PlanningResponse:
    """Shortlist trusted catalog entries, then validate Gemini's draft before returning it.

    The optional Backend-calculated activity_windows are day_number/start_time/end_time
    records. Only activities go in the draft; fixed travel and stays remain Backend data.
    Without windows, the legacy caller continues to work without claiming fixed times.
    """
    if type(expected_days) is not int or not 1 <= expected_days <= MAX_TRIP_DAYS:
        raise HTTPException(422, "Số ngày chuyến đi không hợp lệ.")
    required = required_place_ids or set()
    excluded = excluded_place_ids or set()
    try:
        windows = activity_windows(context.get("activity_windows"), expected_days)
        transport = context.get("transport_only_days", [])
        if (not isinstance(transport, list)
                or any(type(day) is not int or not 1 <= day <= expected_days for day in transport)
                or len(set(transport)) != len(transport)):
            raise ValueError("Invalid transport-only days")
        transport_set = set(transport)
        active_days = set(range(1, expected_days + 1)) - transport_set
        if windows is not None:
            if set(windows) != active_days:
                raise ValueError("Activity windows must match the active days")
        elif transport:
            raise ValueError("Transport-only days require explicit activity windows")
        if not active_days:
            if required:
                return PlanningResponse.model_validate({
                    "status": "no_plan", "plan": None,
                    "failure": {"reason": "Chuyến đi chỉ có lịch di chuyển cố định nên không thể xếp địa điểm bắt buộc."},
                })
            return PlanningResponse.model_validate(
                {
                    "status": "draft",
                    "plan": {"days": [{"day_number": day_num, "stops": []} for day_num in range(1, expected_days + 1)]},
                    "failure": None,
                },
                context={"transport_only_days": transport_set},
            )
        places = shortlist_plan_places(context, allowed_place_ids - excluded, required, expected_days, windows)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, "Dữ liệu điểm đến hoặc khung giờ hoạt động không hợp lệ.") from exc
    catalog = {place["id"]: place for place in places}
    raw_places_by_id = {
        p["id"]: p
        for p in context.get("places", ())
        if isinstance(p, dict) and isinstance(p.get("id"), str)
    }
    start_date = coerce_visit_date(context.get("start_date"))
    if not catalog or required - catalog.keys() or (
        windows is not None and (
            any(not any(day in place["available_days"] for place in places) for day in windows)
        )
    ):
        return PlanningResponse.model_validate({
            "status": "no_plan", "plan": None,
            "failure": {"reason": "Chưa đủ điểm phù hợp hoặc khung giờ rảnh để xếp lịch cho từng ngày."},
        })
    if not settings.GEMINI_API_KEY:
        raise HTTPException(503, "GEMINI_API_KEY is not configured")

    payload = {key: context[key] for key in (
        "origin_city", "destination_city", "start_date", "end_date", "number_of_days", "party_size",
        "total_budget_vnd", "budget_breakdown_vnd", "user_notes", "activity_windows",
        "transport_only_days", "fixed_events",
    ) if key in context}
    raw_remaining = context.get("remaining_budget_for_activities_vnd")
    if isinstance(raw_remaining, (int, float)) and not isinstance(raw_remaining, bool) and math.isfinite(raw_remaining) and raw_remaining >= 0:
        payload["remaining_budget_for_activities_vnd"] = float(raw_remaining)
    sanitized_activity_budget = _sanitize_activity_budget(context.get("activity_budget_vnd"))
    if sanitized_activity_budget is not None:
        payload["activity_budget_vnd"] = sanitized_activity_budget
    sanitized_logistics = _sanitize_logistics_summary(context.get("logistics_summary"))
    if sanitized_logistics is not None:
        payload["logistics_summary"] = sanitized_logistics
    payload.update(places=places, required_place_ids=sorted(required))
    system, user = build_planning_messages(payload, include_schema=False)
    body = {
        "systemInstruction": {"parts": [{"text": system["content"]}]},
        "contents": [{"role": "user", "parts": [{"text": user["content"]}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseJsonSchema": planning_response_schema(),
            "temperature": 0.2,
        },
    }
    # Use the provider defaults for 2.5 rather than sending a level meant for Gemini 3.
    model = getattr(settings, "GEMINI_MODEL", "") or GEMINI_MODEL
    if model.startswith("gemini-3"):
        body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": "LOW"}
    raw_party = context.get("party_size", 1)
    party_size = raw_party if (isinstance(raw_party, int) and not isinstance(raw_party, bool) and raw_party >= 1) else 1
    activity_budget_cap: Decimal | None = None
    managed_accom_ids: set[str] = set()
    if isinstance(context.get("activity_budget_vnd"), Mapping):
        ab = context["activity_budget_vnd"]
        managed_accom_ids = {str(x) for x in (ab.get("managed_accommodation_place_ids") or ()) if x}
        activity_budget_cap = to_decimal_money(ab.get("remaining_max_vnd"))
    elif context.get("remaining_budget_for_activities_vnd") is not None:
        activity_budget_cap = to_decimal_money(context.get("remaining_budget_for_activities_vnd"))
    elif context.get("total_budget_vnd") is not None:
        activity_budget_cap = to_decimal_money(context.get("total_budget_vnd"))
    if isinstance(sanitized_logistics, Mapping):
        for stay in sanitized_logistics.get("accommodations", ()):
            if isinstance(stay, Mapping) and stay.get("place_id"):
                managed_accom_ids.add(str(stay["place_id"]))

    try:
        raw_json = await _request_draft(body)
        result = validate_planning_response(
            raw_json,
            allowed_place_ids=catalog.keys(),
            expected_days=expected_days,
            required_place_ids=required,
            excluded_place_ids=excluded,
            transport_only_days=transport_set if transport_set else None,
        )
        seen: set[str] = set()
        activities_min_cost = Decimal("0.00")
        has_strict_lb = False
        if result.plan:
            for day in result.plan.days:
                if day.day_number in transport_set:
                    if day.stops:
                        raise ValueError("Transport-only day cannot contain stops")
                    continue
                used_today: set[str] = set()
                for stop in day.stops:
                    place = catalog[stop.place_id]
                    if stop.place_id in used_today or (
                        stop.place_id in seen and not place.get("repeatable_across_days")
                    ):
                        raise ValueError("Duplicate itinerary place")
                    if windows is not None and (
                        day.day_number not in place["available_days"]
                        or not window_contains(windows.get(day.day_number, ()), stop.start_time, stop.end_time)
                    ):
                        raise ValueError("The stop does not fit a Backend activity window")
                    start, end = _minutes(stop.start_time), _minutes(stop.end_time)
                    visit_date = trip_day_date(start_date, day.day_number)
                    full_place = raw_places_by_id.get(stop.place_id, place)
                    if opening_hours_fit(full_place, start, end, visit_date=visit_date) is False:
                        raise ValueError("The stop is outside known opening hours")
                    if stop.place_id not in managed_accom_ids:
                        cost_est = estimate_place_cost(full_place, party_size=party_size)
                        if cost_est.known_exact is not None:
                            activities_min_cost += cost_est.known_exact
                        elif (cost_est.is_range or cost_est.is_lower_bound) and cost_est.min_total is not None:
                            activities_min_cost += cost_est.min_total
                            if cost_est.is_lower_bound and cost_est.operator == ">":
                                has_strict_lb = True
                    used_today.add(stop.place_id)
                    seen.add(stop.place_id)
            if activity_budget_cap is not None and (
                activities_min_cost > activity_budget_cap
                or (has_strict_lb and activities_min_cost >= activity_budget_cap)
            ):
                raise ValueError("Planned activity costs exceed remaining activity budget")
        return result
    except (KeyError, IndexError, AttributeError, TypeError, ValueError) as exc:
        raise HTTPException(502, "Gemini trả về lịch trình không hợp lệ.") from exc
