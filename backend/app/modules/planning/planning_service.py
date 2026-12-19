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

from app.core.config import DEFAULT_GEMINI_MODEL, settings
from app.modules.planning.feasibility_checker import (
    _minutes, activity_windows, opening_hours_fit, window_contains,
)
from app.modules.planning.json_schemas import MAX_TRIP_DAYS
from app.modules.planning.logistics_service import is_food_place
from app.modules.planning.opening_hours_service import coerce_visit_date, trip_day_date
from app.modules.planning.place_cost_service import estimate_place_cost, to_decimal_money
from app.modules.planning.prompts import (
    PlanningResponse,
    build_planning_messages,
    planning_response_schema,
    validate_planning_response,
)
from app.modules.recommendation.reranker import shortlist_plan_places

GEMINI_MODEL = DEFAULT_GEMINI_MODEL
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
_CONNECT_TIMEOUT_SECONDS = 8.0
_READ_TIMEOUT_SECONDS = 28.0
_WRITE_TIMEOUT_SECONDS = 10.0
_POOL_TIMEOUT_SECONDS = 5.0
_ATTEMPT_SECONDS = 30.0
_GEMINI_BUDGET_SECONDS = 45.0
_MAX_ATTEMPTS = 2
_MAX_RETRY_WAIT = 3.0
_MIN_RETRY_SECONDS = 10.0
_RETRYABLE = {408, 429, 500, 502, 503, 504}
_LOGGER = logging.getLogger(__name__)


def _resolve_gemini_model() -> str:
    """Resolve effective Gemini model from settings with a consistent fallback."""
    configured = str(getattr(settings, "GEMINI_MODEL", "") or "").strip()
    return configured or GEMINI_MODEL


def _build_attempt_timeout(remaining_seconds: float) -> httpx.Timeout:
    """Distinguish connection/write/pool timeouts from response generation read timeout."""
    bounded = max(0.1, min(_ATTEMPT_SECONDS, remaining_seconds))
    return httpx.Timeout(
        connect=min(_CONNECT_TIMEOUT_SECONDS, bounded),
        read=min(_READ_TIMEOUT_SECONDS, bounded),
        write=min(_WRITE_TIMEOUT_SECONDS, bounded),
        pool=min(_POOL_TIMEOUT_SECONDS, bounded),
    )


def _classify_transport_error(exc: BaseException) -> str:
    """Return a sanitized transport/timeout category without leaking headers or URLs."""
    if isinstance(exc, httpx.ConnectTimeout):
        return "connect_timeout"
    if isinstance(exc, httpx.ReadTimeout):
        return "read_timeout"
    if isinstance(exc, httpx.WriteTimeout):
        return "write_timeout"
    if isinstance(exc, httpx.PoolTimeout):
        return "pool_timeout"
    if isinstance(exc, httpx.ConnectError):
        return "connect_error"
    if isinstance(exc, TimeoutError):
        return "attempt_deadline_timeout"
    return type(exc).__name__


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
        "budget_reserves",
        "meals_reserve_vnd",
        "local_transport_reserve_vnd",
        "contingency_reserve_vnd",
        "total_reserves_vnd",
        "meals_includes_itinerary_food",
        "meal_accounting_mode",
        "committed_min_vnd",
        "committed_max_vnd",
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
        trimmed = raw.strip()
        if trimmed.isascii() and trimmed.isdecimal():
            return float(int(trimmed)) if len(trimmed) < 10 else float("inf")
        try:
            when = parsedate_to_datetime(trimmed)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            pass
    return 0.5


async def _request_draft(body: dict, *, model: str | None = None) -> str:
    """Allow one bounded transient retry within the Gemini portion of the request budget."""
    resolved_model = (model or "").strip() or _resolve_gemini_model()
    api_key = str(getattr(settings, "GEMINI_API_KEY", "") or "").strip()
    clock = asyncio.get_running_loop().time
    deadline = clock() + _GEMINI_BUDGET_SECONDS
    client_timeout = _build_attempt_timeout(_ATTEMPT_SECONDS)
    async with httpx.AsyncClient(timeout=client_timeout) as client:
        for attempt in range(_MAX_ATTEMPTS):
            remaining = deadline - clock()
            if remaining <= 0:
                raise HTTPException(503, "Kết nối Gemini lỗi hoặc quá thời gian chờ.") from None
            attempt_cap = min(_ATTEMPT_SECONDS, remaining)
            attempt_timeout = _build_attempt_timeout(attempt_cap)
            response = None
            started = clock()
            try:
                async with asyncio.timeout(attempt_cap):
                    response = await client.post(
                        GEMINI_URL.format(model=resolved_model),
                        headers={"x-goog-api-key": api_key},
                        json=body,
                        timeout=attempt_timeout,
                    )
                response.raise_for_status()
            except httpx.HTTPStatusError:
                code = response.status_code
                elapsed = clock() - started
                _LOGGER.warning(
                    "Gemini HTTP error: model=%s attempt=%d/%d status=%d retryable=%s elapsed=%.2fs",
                    resolved_model, attempt + 1, _MAX_ATTEMPTS, code, code in _RETRYABLE, elapsed,
                )
                delay = _retry_delay(response)
                if (attempt + 1 < _MAX_ATTEMPTS and code in _RETRYABLE and delay <= _MAX_RETRY_WAIT
                        and clock() + delay + _MIN_RETRY_SECONDS <= deadline):
                    await asyncio.sleep(delay)
                    continue
                if code == 429:
                    raise HTTPException(429, "Gemini đang giới hạn lượt gọi. Vui lòng thử lại sau.") from None
                raise HTTPException(503 if code in _RETRYABLE else 502,
                                    "Gemini chưa thể tạo lịch trình lúc này.") from None
            except (httpx.TransportError, TimeoutError) as exc:
                elapsed = clock() - started
                kind = _classify_transport_error(exc)
                _LOGGER.warning(
                    "Gemini attempt %d/%d ended after %.2fs (model=%s, kind=%s, exc=%s)",
                    attempt + 1, _MAX_ATTEMPTS, elapsed, resolved_model, kind, type(exc).__name__,
                )
                delay = _retry_delay(None)
                if attempt + 1 < _MAX_ATTEMPTS and clock() + delay + _MIN_RETRY_SECONDS <= deadline:
                    await asyncio.sleep(delay)
                    continue
                raise HTTPException(503, "Kết nối Gemini lỗi hoặc quá thời gian chờ.") from None
            break

    data = response.json()
    if not isinstance(data, Mapping):
        _LOGGER.warning("Gemini returned non-object payload (model=%s)", resolved_model)
        raise ValueError("Gemini returned an unexpected payload")
    candidates = data.get("candidates")
    if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], Mapping):
        _LOGGER.warning("Gemini returned no candidates (model=%s)", resolved_model)
        raise ValueError("Gemini returned no candidates")
    result = candidates[0]
    finish_reason = result.get("finishReason")
    if finish_reason not in (None, "STOP"):
        _LOGGER.warning("Gemini unfinished draft (model=%s, finish_reason=%s)", resolved_model, finish_reason)
        raise ValueError("Gemini did not finish the draft")
    content = result.get("content")
    parts = content.get("parts") if isinstance(content, Mapping) else None
    if not isinstance(parts, list):
        raise ValueError("Gemini response missing content parts")
    text = "".join(
        part.get("text", "")
        for part in parts
        if isinstance(part, Mapping) and not part.get("thought") and isinstance(part.get("text"), str)
    )
    if not text.strip():
        _LOGGER.warning("Gemini returned empty text output (model=%s)", resolved_model)
        raise ValueError("Gemini returned empty draft content")
    return text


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
    if not str(getattr(settings, "GEMINI_API_KEY", "") or "").strip():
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
    model = _resolve_gemini_model()
    if model.startswith("gemini-3"):
        body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": "LOW"}
    raw_party = context.get("party_size", 1)
    party_size = raw_party if (isinstance(raw_party, int) and not isinstance(raw_party, bool) and raw_party >= 1) else 1
    activity_budget_cap: Decimal | None = None
    managed_accom_ids: set[str] = set()
    meals_reserve_cap = Decimal("0.00")
    meals_inc_itinerary_food = False
    if isinstance(context.get("activity_budget_vnd"), Mapping):
        ab = context["activity_budget_vnd"]
        managed_accom_ids = {str(x) for x in (ab.get("managed_accommodation_place_ids") or ()) if x}
        activity_budget_cap = to_decimal_money(ab.get("remaining_max_vnd"))
        if isinstance(ab.get("budget_reserves"), Mapping):
            meals_reserve_cap = to_decimal_money(ab.get("meals_reserve_vnd")) or Decimal("0.00")
            meals_inc_itinerary_food = bool(ab.get("meals_includes_itinerary_food", True))
    elif context.get("remaining_budget_for_activities_vnd") is not None:
        activity_budget_cap = to_decimal_money(context.get("remaining_budget_for_activities_vnd"))
    elif context.get("total_budget_vnd") is not None:
        activity_budget_cap = to_decimal_money(context.get("total_budget_vnd"))
    if isinstance(sanitized_logistics, Mapping):
        for stay in sanitized_logistics.get("accommodations", ()):
            if isinstance(stay, Mapping) and stay.get("place_id"):
                managed_accom_ids.add(str(stay["place_id"]))

    try:
        raw_json = await _request_draft(body, model=model)
        result = validate_planning_response(
            raw_json,
            allowed_place_ids=catalog.keys(),
            expected_days=expected_days,
            required_place_ids=required,
            excluded_place_ids=excluded,
            transport_only_days=transport_set if transport_set else None,
        )
        seen: set[str] = set()
        non_food_min_cost = Decimal("0.00")
        food_min_cost = Decimal("0.00")
        non_food_strict_lb = False
        food_strict_lb = False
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
                        stop_food = is_food_place(full_place)
                        if cost_est.known_exact is not None:
                            if stop_food:
                                food_min_cost += cost_est.known_exact
                            else:
                                non_food_min_cost += cost_est.known_exact
                        elif (cost_est.is_range or cost_est.is_lower_bound) and cost_est.min_total is not None:
                            if stop_food:
                                food_min_cost += cost_est.min_total
                                if cost_est.is_lower_bound and cost_est.operator == ">":
                                    food_strict_lb = True
                            else:
                                non_food_min_cost += cost_est.min_total
                                if cost_est.is_lower_bound and cost_est.operator == ">":
                                    non_food_strict_lb = True
                    used_today.add(stop.place_id)
                    seen.add(stop.place_id)
            if meals_inc_itinerary_food:
                food_overshoot = max(Decimal("0.00"), food_min_cost - meals_reserve_cap)
                activities_min_cost = non_food_min_cost + food_overshoot
                has_strict_lb = non_food_strict_lb or (food_strict_lb and food_min_cost >= meals_reserve_cap)
            else:
                activities_min_cost = non_food_min_cost + food_min_cost
                has_strict_lb = non_food_strict_lb or food_strict_lb
            if activity_budget_cap is not None and (
                activities_min_cost > activity_budget_cap
                or (has_strict_lb and activities_min_cost >= activity_budget_cap)
            ):
                raise ValueError("Planned activity costs exceed remaining activity budget")
        return result
    except (KeyError, IndexError, AttributeError, TypeError, ValueError) as exc:
        _LOGGER.warning("Gemini plan validation failed (%s)", type(exc).__name__)
        raise HTTPException(502, "Gemini trả về lịch trình không hợp lệ.") from None
