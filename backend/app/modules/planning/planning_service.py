"""Build a grounded itinerary draft using Gemini and the existing Backend contract."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime
import json
import logging
import math
import re
from typing import Any

import httpx
from fastapi import HTTPException
from pydantic import ValidationError

from app.core.config import DEFAULT_GEMINI_MODEL, settings
from app.core.http_tls import shared_ssl_context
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
from app.modules.planning.schedule_constraints import (
    DEFAULT_DAILY_ACTIVITY_END_MINS,
    apply_daily_scheduling_cutoff,
    format_clock,
    format_end_clock,
    resolve_daily_scheduling_cutoff,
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

_VALIDATE_RESPONSE_REASON_MAP: dict[str, str] = {
    "Wrong number of itinerary days": "WRONG_DAY_COUNT",
    "The plan contains a disallowed place": "DISALLOWED_OR_EXCLUDED_PLACE",
    "The plan omits a required place": "MISSING_REQUIRED_PLACE",
}

_REASON_CODE_HINTS_VI: dict[str, str] = {
    "OUTSIDE_ACTIVITY_WINDOW": "AI xếp hoạt động ngoài khung giờ rảnh (ví dụ trước giờ xe đến hoặc trùng giờ nhận/trả phòng). Hãy thử tạo lại hoặc ghi chú rõ ngày muốn đi sớm/săn mây.",
    "OUTSIDE_OPENING_HOURS": "Một điểm đến AI chọn nằm ngoài giờ mở cửa thực tế. Hãy thử tạo lại lịch trình.",
    "DUPLICATE_PLACE_SAME_DAY": "AI xếp trùng địa điểm trong cùng một ngày. Hãy thử tạo lại lịch trình.",
    "DUPLICATE_PLACE_ACROSS_DAYS": "AI lặp lại cùng một địa điểm ở nhiều ngày khác nhau. Hãy thử tạo lại lịch trình.",
    "EXCEEDS_ACTIVITY_BUDGET": "Tổng chi phí các điểm tham quan AI chọn vượt ngân sách còn lại sau phương tiện/lưu trú. Hãy tăng ngân sách hoặc thử tạo lại.",
    "TRANSPORT_ONLY_DAY_HAS_STOPS": "AI xếp điểm tham quan vào ngày chỉ di chuyển. Hãy thử tạo lại lịch trình.",
    "WRONG_DAY_COUNT": "Số ngày AI trả về không khớp ngày đi/ngày về đã chọn. Hãy thử tạo lại lịch trình.",
    "DISALLOWED_OR_EXCLUDED_PLACE": "AI chọn địa điểm không nằm trong danh mục đã xác minh. Hãy thử tạo lại lịch trình.",
    "MISSING_REQUIRED_PLACE": "Lịch trình AI bỏ sót địa điểm bắt buộc đã chọn. Hãy thử tạo lại lịch trình.",
    "STOP_DAY_UNAVAILABLE": "AI chọn địa điểm đóng cửa vào ngày tham quan đó. Hãy thử tạo lại lịch trình.",
    "INVALID_JSON_SYNTAX": "Phản hồi AI bị gián đoạn định dạng. Hãy thử tạo lại lịch trình.",
    "SCHEMA_VALIDATION_FAILED": "Dữ liệu lịch trình AI chưa đúng cấu trúc yêu cầu. Hãy thử tạo lại lịch trình.",
    "GEMINI_UNFINISHED_DRAFT": "Phản hồi AI chưa hoàn tất (vượt giới hạn độ dài hoặc bị ngắt). Hãy rút gọn ghi chú và thử lại.",
    "GEMINI_SAFETY_REFUSAL": "Yêu cầu bị bộ lọc an toàn của nhà cung cấp AI từ chối. Vui lòng điều chỉnh ghi chú chuyến đi.",
    "GEMINI_EMPTY_TEXT": "AI trả về phản hồi rỗng. Hãy thử tạo lại lịch trình.",
}

_SAFETY_FINISH_REASONS = frozenset({"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST"})

_KNOWN_FINISH_REASONS = frozenset({
    "FINISH_REASON_UNSPECIFIED",
    "STOP",
    "MAX_TOKENS",
    "SAFETY",
    "RECITATION",
    "LANGUAGE",
    "OTHER",
    "BLOCKLIST",
    "PROHIBITED_CONTENT",
    "SPII",
    "MALFORMED_FUNCTION_CALL",
    "IMAGE_SAFETY",
    "UNEXPECTED_TOOL_CALL",
})

_KNOWN_SCHEMA_LOC_FIELDS = frozenset({
    "status",
    "plan",
    "failure",
    "days",
    "day_number",
    "stops",
    "place_id",
    "start_time",
    "end_time",
    "ai_reason",
    "reason",
})
_SAFE_ERR_TYPE_RE = re.compile(r"^[a-z0-9_.-]{1,64}$")


def _sanitize_finish_reason(value: object) -> str:
    """Allowlist known Gemini finishReason tokens; never log arbitrary provider strings."""
    if isinstance(value, str) and value in _KNOWN_FINISH_REASONS:
        return value
    return "UNKNOWN_FINISH_REASON"


def _sanitize_pydantic_loc(raw_loc: object) -> str | None:
    """Allowlist only known schema field names and bounded list indices; mask unknown keys."""
    if not isinstance(raw_loc, (tuple, list)) or not raw_loc:
        return None
    parts: list[str] = []
    for part in raw_loc[:12]:
        if type(part) is int and 0 <= part <= 1000:
            parts.append(str(part))
        elif isinstance(part, str) and part in _KNOWN_SCHEMA_LOC_FIELDS:
            parts.append(part)
        else:
            parts.append("<unknown_field>")
    return ".".join(parts)[:96] if parts else None


class _PlanValidationError(ValueError):
    """Sanitized planning validation failure carrying a bounded reason code and safe structural metadata."""

    def __init__(self, reason_code: str, message: str, **meta: object) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.meta: dict[str, str | int] = {
            k: v for k, v in meta.items() if isinstance(v, (str, int)) and not isinstance(v, bool)
        }


def _classify_validation_error(exc: BaseException) -> tuple[str, dict[str, str | int]]:
    """Map a validation exception to a sanitized reason code and safe structural metadata (never raw text/secrets)."""
    if isinstance(exc, _PlanValidationError):
        return exc.reason_code, dict(exc.meta)
    if isinstance(exc, json.JSONDecodeError):
        return "INVALID_JSON_SYNTAX", {}
    if isinstance(exc, ValidationError):
        errs = exc.errors()
        if any(e.get("type") == "json_invalid" for e in errs):
            return "INVALID_JSON_SYNTAX", {}
        meta: dict[str, str | int] = {"error_count": len(errs)}
        if errs:
            first = errs[0]
            raw_type = str(first.get("type") or "")
            meta["first_error_type"] = raw_type if _SAFE_ERR_TYPE_RE.match(raw_type) else "validation_error"
            safe_loc = _sanitize_pydantic_loc(first.get("loc"))
            if safe_loc:
                meta["first_loc"] = safe_loc
        return "SCHEMA_VALIDATION_FAILED", meta
    if isinstance(exc, ValueError):
        mapped = _VALIDATE_RESPONSE_REASON_MAP.get(str(exc))
        if mapped:
            return mapped, {}
    return "UNEXPECTED_VALIDATION_ERROR", {}


def _format_sanitized_meta(meta: Mapping[str, str | int]) -> str:
    if not meta:
        return ""
    return ", " + ", ".join(f"{k}={v}" for k, v in meta.items())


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
        "requested_departure_time",
        "catalog_departure_time",
        "schedule_time_mismatch",
        "passenger_count",
        "booking_status",
        "selection_state",
        "cost_status",
    )
    # Omit accommodation "place_id" from the prompt summary because non-required stays are
    # deprioritized out of the sightseeing shortlist; exposing their ID here baits Gemini into
    # scheduling check-in/stay IDs outside catalog.keys(), triggering DISALLOWED_OR_EXCLUDED_PLACE.
    a_keys = (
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


class _ProviderUnavailableError(HTTPException):
    """Typed upstream provider failure preserving exact HTTPException semantics for direct callers."""

    def __init__(self, status_code: int, detail: Any, *, reason_code: str, fallback_eligible: bool = True) -> None:
        super().__init__(status_code=status_code, detail=detail)
        self.reason_code = reason_code
        self.fallback_eligible = fallback_eligible


@dataclass(frozen=True)
class GeminiAttemptOutcome:
    """Typed outcome of Stage A (primary Gemini attempt) for hybrid fallback orchestration."""

    response: PlanningResponse | None
    raw_draft_dict: dict[str, Any] | None
    failure_kind: str | None
    reason_code: str | None
    fallback_eligible: bool
    provider_attempts: int
    http_status: int | None
    http_detail: Any
    catalog: dict[str, dict[str, Any]]
    raw_places_by_id: dict[str, dict[str, Any]]
    effective_windows: dict[int, list[tuple[int, int]]] | None
    effective_no_activity_days: set[int]
    cutoff_empty_days: set[int]
    cutoff_mins: int
    cutoff_source: str
    managed_accom_ids: set[str]
    activity_budget_cap: Decimal | None
    meals_reserve_cap: Decimal
    meals_inc_itinerary_food: bool


def _try_parse_raw_draft_dict(raw_text: str | None) -> dict[str, Any] | None:
    """Best-effort parse of raw JSON draft so Stage B local repair can recover valid stops."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        return None
    try:
        parsed = json.loads(raw_text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


async def _request_draft(
    body: dict,
    *,
    model: str | None = None,
    attempt_counter: list[int] | None = None,
) -> str:
    """Allow one bounded transient retry within the Gemini portion of the request budget."""
    resolved_model = (model or "").strip() or _resolve_gemini_model()
    api_key = str(getattr(settings, "GEMINI_API_KEY", "") or "").strip()
    clock = asyncio.get_running_loop().time
    deadline = clock() + _GEMINI_BUDGET_SECONDS
    client_timeout = _build_attempt_timeout(_ATTEMPT_SECONDS)
    async with httpx.AsyncClient(timeout=client_timeout, verify=shared_ssl_context()) as client:
        for attempt in range(_MAX_ATTEMPTS):
            remaining = deadline - clock()
            if remaining <= 0:
                raise _ProviderUnavailableError(
                    503,
                    "Kết nối Gemini lỗi hoặc quá thời gian chờ.",
                    reason_code="GEMINI_TIMEOUT",
                ) from None
            attempt_cap = min(_ATTEMPT_SECONDS, remaining)
            attempt_timeout = _build_attempt_timeout(attempt_cap)
            response = None
            started = clock()
            if attempt_counter is not None:
                attempt_counter[0] += 1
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
                    raise _ProviderUnavailableError(
                        429,
                        "Gemini đang giới hạn lượt gọi. Vui lòng thử lại sau.",
                        reason_code="GEMINI_HTTP_429",
                    ) from None
                raise _ProviderUnavailableError(
                    503 if code in _RETRYABLE else 502,
                    "Gemini chưa thể tạo lịch trình lúc này.",
                    reason_code=f"GEMINI_HTTP_{code}",
                ) from None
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
                raise _ProviderUnavailableError(
                    503,
                    "Kết nối Gemini lỗi hoặc quá thời gian chờ.",
                    reason_code="GEMINI_TIMEOUT" if "timeout" in kind else "GEMINI_TRANSPORT_ERROR",
                ) from None
            break

    data = response.json()
    if not isinstance(data, Mapping):
        _LOGGER.warning("Gemini returned non-object payload (model=%s)", resolved_model)
        raise _PlanValidationError("GEMINI_NON_OBJECT_PAYLOAD", "Gemini returned an unexpected payload")
    candidates = data.get("candidates")
    if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], Mapping):
        _LOGGER.warning("Gemini returned no candidates (model=%s)", resolved_model)
        raise _PlanValidationError("GEMINI_NO_CANDIDATES", "Gemini returned no candidates")
    result = candidates[0]
    finish_reason = result.get("finishReason")
    if finish_reason not in (None, "STOP"):
        safe_finish_reason = _sanitize_finish_reason(finish_reason)
        _LOGGER.warning("Gemini unfinished draft (model=%s, finish_reason=%s)", resolved_model, safe_finish_reason)
        if safe_finish_reason in _SAFETY_FINISH_REASONS:
            raise _PlanValidationError(
                "GEMINI_SAFETY_REFUSAL",
                "Gemini refused the draft for safety policy",
                finish_reason=safe_finish_reason,
            )
        raise _PlanValidationError(
            "GEMINI_UNFINISHED_DRAFT",
            "Gemini did not finish the draft",
            finish_reason=safe_finish_reason,
        )
    content = result.get("content")
    parts = content.get("parts") if isinstance(content, Mapping) else None
    if not isinstance(parts, list):
        _LOGGER.warning("Gemini response missing content parts (model=%s)", resolved_model)
        raise _PlanValidationError("GEMINI_MISSING_CONTENT_PARTS", "Gemini response missing content parts")
    text = "".join(
        part.get("text", "")
        for part in parts
        if isinstance(part, Mapping) and not part.get("thought") and isinstance(part.get("text"), str)
    )
    if not text.strip():
        _LOGGER.warning("Gemini returned empty text output (model=%s)", resolved_model)
        raise _PlanValidationError("GEMINI_EMPTY_TEXT", "Gemini returned empty draft content")
    return text


def validate_plan_draft_against_context(
    raw_json: str,
    *,
    catalog: Mapping[str, Mapping[str, Any]],
    raw_places_by_id: Mapping[str, Mapping[str, Any]],
    expected_days: int,
    start_date: Any,
    party_size: int,
    required: set[str],
    excluded: set[str],
    windows: Mapping[int, list[tuple[int, int]]] | None,
    effective_no_activity_days: set[int],
    cutoff_empty_days: set[int],
    cutoff_mins: int,
    managed_accom_ids: set[str],
    activity_budget_cap: Decimal | None,
    meals_reserve_cap: Decimal,
    meals_inc_itinerary_food: bool,
) -> PlanningResponse:
    """Unified strict validator shared by Stages A (Gemini), B (Repair), C (Local), and D (Template)."""
    result = validate_planning_response(
        raw_json,
        allowed_place_ids=catalog.keys(),
        expected_days=expected_days,
        required_place_ids=required,
        excluded_place_ids=excluded,
        transport_only_days=effective_no_activity_days if effective_no_activity_days else None,
    )
    seen: set[str] = set()
    non_food_min_cost = Decimal("0.00")
    food_min_cost = Decimal("0.00")
    non_food_strict_lb = False
    food_strict_lb = False
    if result.plan:
        for day in result.plan.days:
            if day.day_number in effective_no_activity_days:
                if day.stops:
                    raise _PlanValidationError(
                        "OUTSIDE_ACTIVITY_WINDOW" if day.day_number in cutoff_empty_days else "TRANSPORT_ONLY_DAY_HAS_STOPS",
                        "Day has no available activity window within the daily cutoff"
                        if day.day_number in cutoff_empty_days
                        else "Transport-only day cannot contain stops",
                        day_number=day.day_number,
                        stops_count=len(day.stops),
                    )
                continue
            used_today: set[str] = set()
            for stop in day.stops:
                place = catalog[stop.place_id]
                if stop.place_id in used_today:
                    raise _PlanValidationError(
                        "DUPLICATE_PLACE_SAME_DAY",
                        "Duplicate itinerary place",
                        day_number=day.day_number,
                        place_id=stop.place_id,
                    )
                if stop.place_id in seen and not place.get("repeatable_across_days"):
                    raise _PlanValidationError(
                        "DUPLICATE_PLACE_ACROSS_DAYS",
                        "Duplicate itinerary place",
                        day_number=day.day_number,
                        place_id=stop.place_id,
                    )
                if windows is not None:
                    avail = place.get("available_days")
                    if avail is not None and day.day_number not in avail:
                        raise _PlanValidationError(
                            "STOP_DAY_UNAVAILABLE",
                            "The stop does not fit a Backend activity window",
                            day_number=day.day_number,
                            place_id=stop.place_id,
                        )
                    if not window_contains(windows.get(day.day_number, ()), stop.start_time, stop.end_time):
                        raise _PlanValidationError(
                            "OUTSIDE_ACTIVITY_WINDOW",
                            "The stop does not fit a Backend activity window",
                            day_number=day.day_number,
                            place_id=stop.place_id,
                            slot=f"{stop.start_time}-{stop.end_time}",
                        )
                start, end = _minutes(stop.start_time), _minutes(stop.end_time)
                if windows is None and end > cutoff_mins:
                    raise _PlanValidationError(
                        "OUTSIDE_ACTIVITY_WINDOW",
                        "The stop exceeds the daily scheduling cutoff",
                        day_number=day.day_number,
                        place_id=stop.place_id,
                        slot=f"{stop.start_time}-{stop.end_time}",
                    )
                visit_date = trip_day_date(start_date, day.day_number)
                full_place = raw_places_by_id.get(stop.place_id, place)
                if opening_hours_fit(full_place, start, end, visit_date=visit_date) is False:
                    raise _PlanValidationError(
                        "OUTSIDE_OPENING_HOURS",
                        "The stop is outside known opening hours",
                        day_number=day.day_number,
                        place_id=stop.place_id,
                        slot=f"{stop.start_time}-{stop.end_time}",
                    )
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
            raise _PlanValidationError(
                "EXCEEDS_ACTIVITY_BUDGET",
                "Planned activity costs exceed remaining activity budget",
                activities_min_vnd=int(activities_min_cost),
                budget_cap_vnd=int(activity_budget_cap),
            )
    return result


async def attempt_gemini_plan(
    context: dict,
    *,
    allowed_place_ids: set[str],
    expected_days: int,
    required_place_ids: set[str] | None = None,
    excluded_place_ids: set[str] | None = None,
) -> GeminiAttemptOutcome:
    """Execute Stage A (Gemini primary generation) and return a typed outcome for hybrid fallback."""
    if type(expected_days) is not int or not 1 <= expected_days <= MAX_TRIP_DAYS:
        raise HTTPException(422, "Số ngày chuyến đi không hợp lệ.")
    required = required_place_ids or set()
    excluded = excluded_place_ids or set()
    cutoff_mins, cutoff_source = resolve_daily_scheduling_cutoff(context.get("user_notes"))
    explicit_client_windows = bool(context.get("has_explicit_client_activity_windows"))
    cutoff_empty_days: set[int] = set()
    try:
        raw_windows = activity_windows(context.get("activity_windows"), expected_days)
        transport = context.get("transport_only_days", [])
        if (not isinstance(transport, list)
                or any(type(day) is not int or not 1 <= day <= expected_days for day in transport)
                or len(set(transport)) != len(transport)):
            raise ValueError("Invalid transport-only days")
        transport_set = set(transport)
        active_days = set(range(1, expected_days + 1)) - transport_set
        if raw_windows is not None:
            if set(raw_windows) != active_days:
                raise ValueError("Activity windows must match the active days")
            clipped_map = apply_daily_scheduling_cutoff(
                raw_windows,
                cutoff_mins=cutoff_mins,
                preserve_explicit_client_windows=explicit_client_windows,
            )
            cutoff_empty_days = {day for day, ranges in clipped_map.items() if not ranges}
            windows = {day: ranges for day, ranges in clipped_map.items() if ranges}
        elif transport:
            raise ValueError("Transport-only days require explicit activity windows")
        else:
            windows = None
        effective_no_activity_days = transport_set | cutoff_empty_days
        effective_active_days = set(range(1, expected_days + 1)) - effective_no_activity_days
        if not effective_active_days:
            if cutoff_empty_days and active_days:
                resp = PlanningResponse.model_validate({
                    "status": "no_plan",
                    "plan": None,
                    "failure": {
                        "reason": (
                            f"Khung giờ rảnh nằm ngoài giới hạn kết thúc ngày ({format_end_clock(cutoff_mins)}); "
                            "vui lòng ghi chú nếu muốn hoạt động muộn hơn hoặc điều chỉnh giờ di chuyển."
                        )
                    },
                })
            elif required:
                resp = PlanningResponse.model_validate({
                    "status": "no_plan", "plan": None,
                    "failure": {"reason": "Chuyến đi chỉ có lịch di chuyển cố định nên không thể xếp địa điểm bắt buộc."},
                })
            else:
                resp = PlanningResponse.model_validate(
                    {
                        "status": "draft",
                        "plan": {"days": [{"day_number": day_num, "stops": []} for day_num in range(1, expected_days + 1)]},
                        "failure": None,
                    },
                    context={"transport_only_days": transport_set},
                )
            return GeminiAttemptOutcome(
                response=resp, raw_draft_dict=None, failure_kind=None, reason_code=None,
                fallback_eligible=False, provider_attempts=0, http_status=None, http_detail=None,
                catalog={}, raw_places_by_id={}, effective_windows=windows,
                effective_no_activity_days=effective_no_activity_days, cutoff_empty_days=cutoff_empty_days,
                cutoff_mins=cutoff_mins, cutoff_source=cutoff_source, managed_accom_ids=set(),
                activity_budget_cap=None, meals_reserve_cap=Decimal("0.00"), meals_inc_itinerary_food=False,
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
    raw_logistics_ctx = context.get("logistics_summary")
    if isinstance(raw_logistics_ctx, Mapping):
        for stay in raw_logistics_ctx.get("accommodations", ()):
            if isinstance(stay, Mapping) and stay.get("booking_status") != "CANCELLED" and stay.get("place_id"):
                managed_accom_ids.add(str(stay["place_id"]))

    # Upfront cutoff vs opening-hours infeasibility check when no explicit activity_windows are supplied:
    # if no catalog place can open before cutoff_mins on an active day, fail cleanly with 0 Gemini calls.
    cutoff_blocks_all_places = False
    if windows is None and not explicit_client_windows and cutoff_mins < DEFAULT_DAILY_ACTIVITY_END_MINS and catalog:
        from app.modules.planning.opening_hours_service import available_intervals_for_day

        for day_num in effective_active_days:
            vdate = trip_day_date(start_date, day_num)
            any_open_before_cutoff = False
            for pid, place_item in catalog.items():
                full_p = raw_places_by_id.get(pid, place_item)
                intervals = available_intervals_for_day(full_p, vdate)
                if intervals is None:
                    any_open_before_cutoff = True
                    break
                if any(min(iv_end, cutoff_mins) - iv_start >= 15 for iv_start, iv_end in intervals):
                    any_open_before_cutoff = True
                    break
            if not any_open_before_cutoff:
                cutoff_blocks_all_places = True
                break

    if not catalog or required - catalog.keys() or cutoff_blocks_all_places or (
        windows is not None and (
            any(not any(day in place["available_days"] for place in places) for day in windows)
        )
    ):
        reason_msg = (
            f"Không có địa điểm nào mở cửa trước giới hạn kết thúc ngày ({format_end_clock(cutoff_mins)}). "
            "Vui lòng điều chỉnh giờ kết thúc ngày hoặc ghi chú lịch trình."
            if cutoff_blocks_all_places
            else "Chưa đủ điểm phù hợp hoặc khung giờ rảnh để xếp lịch cho từng ngày."
        )
        resp = PlanningResponse.model_validate({
            "status": "no_plan", "plan": None,
            "failure": {"reason": reason_msg},
        })
        return GeminiAttemptOutcome(
            response=resp, raw_draft_dict=None, failure_kind=None, reason_code=None,
            fallback_eligible=False, provider_attempts=0, http_status=None, http_detail=None,
            catalog=catalog, raw_places_by_id=raw_places_by_id, effective_windows=windows,
            effective_no_activity_days=effective_no_activity_days, cutoff_empty_days=cutoff_empty_days,
            cutoff_mins=cutoff_mins, cutoff_source=cutoff_source, managed_accom_ids=managed_accom_ids,
            activity_budget_cap=activity_budget_cap, meals_reserve_cap=meals_reserve_cap,
            meals_inc_itinerary_food=meals_inc_itinerary_food,
        )

    if not str(getattr(settings, "GEMINI_API_KEY", "") or "").strip():
        return GeminiAttemptOutcome(
            response=None, raw_draft_dict=None, failure_kind="PROVIDER_UNAVAILABLE",
            reason_code="GEMINI_API_KEY_MISSING", fallback_eligible=True, provider_attempts=0,
            http_status=503, http_detail="GEMINI_API_KEY is not configured",
            catalog=catalog, raw_places_by_id=raw_places_by_id, effective_windows=windows,
            effective_no_activity_days=effective_no_activity_days, cutoff_empty_days=cutoff_empty_days,
            cutoff_mins=cutoff_mins, cutoff_source=cutoff_source, managed_accom_ids=managed_accom_ids,
            activity_budget_cap=activity_budget_cap, meals_reserve_cap=meals_reserve_cap,
            meals_inc_itinerary_food=meals_inc_itinerary_food,
        )

    payload = {key: context[key] for key in (
        "origin_city", "destination_city", "start_date", "end_date", "number_of_days", "party_size",
        "total_budget_vnd", "budget_breakdown_vnd", "user_notes", "activity_windows",
        "transport_only_days", "fixed_events",
    ) if key in context}
    if windows is not None:
        payload["activity_windows"] = [
            {
                "day_number": day_num,
                "start_time": format_clock(low),
                "end_time": format_end_clock(high),
            }
            for day_num in sorted(windows)
            for low, high in windows[day_num]
        ]
    if cutoff_empty_days:
        payload["transport_only_days"] = sorted(effective_no_activity_days)
    payload["daily_activity_cutoff"] = {
        "end_time": format_end_clock(cutoff_mins),
        "source": cutoff_source,
        "explicit_client_windows": explicit_client_windows,
    }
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
            "responseJsonSchema": planning_response_schema(allowed_place_ids=catalog.keys()),
            "temperature": 0.2,
        },
    }
    model = _resolve_gemini_model()
    if model.startswith("gemini-3"):
        body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": "LOW"}

    attempt_counter = [0]
    raw_json: str | None = None
    try:
        raw_json = await _request_draft(body, model=model, attempt_counter=attempt_counter)
        result = validate_plan_draft_against_context(
            raw_json,
            catalog=catalog,
            raw_places_by_id=raw_places_by_id,
            expected_days=expected_days,
            start_date=start_date,
            party_size=party_size,
            required=required,
            excluded=excluded,
            windows=windows,
            effective_no_activity_days=effective_no_activity_days,
            cutoff_empty_days=cutoff_empty_days,
            cutoff_mins=cutoff_mins,
            managed_accom_ids=managed_accom_ids,
            activity_budget_cap=activity_budget_cap,
            meals_reserve_cap=meals_reserve_cap,
            meals_inc_itinerary_food=meals_inc_itinerary_food,
        )
        return GeminiAttemptOutcome(
            response=result, raw_draft_dict=None, failure_kind=None, reason_code=None,
            fallback_eligible=False, provider_attempts=attempt_counter[0], http_status=None, http_detail=None,
            catalog=catalog, raw_places_by_id=raw_places_by_id, effective_windows=windows,
            effective_no_activity_days=effective_no_activity_days, cutoff_empty_days=cutoff_empty_days,
            cutoff_mins=cutoff_mins, cutoff_source=cutoff_source, managed_accom_ids=managed_accom_ids,
            activity_budget_cap=activity_budget_cap, meals_reserve_cap=meals_reserve_cap,
            meals_inc_itinerary_food=meals_inc_itinerary_food,
        )
    except _ProviderUnavailableError as exc:
        return GeminiAttemptOutcome(
            response=None, raw_draft_dict=None, failure_kind="PROVIDER_UNAVAILABLE",
            reason_code=exc.reason_code, fallback_eligible=exc.fallback_eligible,
            provider_attempts=attempt_counter[0], http_status=exc.status_code, http_detail=exc.detail,
            catalog=catalog, raw_places_by_id=raw_places_by_id, effective_windows=windows,
            effective_no_activity_days=effective_no_activity_days, cutoff_empty_days=cutoff_empty_days,
            cutoff_mins=cutoff_mins, cutoff_source=cutoff_source, managed_accom_ids=managed_accom_ids,
            activity_budget_cap=activity_budget_cap, meals_reserve_cap=meals_reserve_cap,
            meals_inc_itinerary_food=meals_inc_itinerary_food,
        )
    except (KeyError, IndexError, AttributeError, TypeError, ValueError) as exc:
        reason_code, diag_meta = _classify_validation_error(exc)
        _LOGGER.warning(
            "Gemini plan validation failed (model=%s, reason_code=%s, exc=%s%s)",
            model,
            reason_code,
            type(exc).__name__,
            _format_sanitized_meta(diag_meta),
        )
        is_safety = reason_code == "GEMINI_SAFETY_REFUSAL"
        hint_vi = _REASON_CODE_HINTS_VI.get(
            reason_code,
            "Lịch trình AI đề xuất chưa đáp ứng ràng buộc thực tế. Vui lòng thử tạo lại hoặc điều chỉnh giờ khởi hành / ghi chú.",
        )
        detail = {
            "code": "GEMINI_PLAN_VALIDATION_FAILED",
            "reason_code": reason_code,
            "message": "Gemini trả về lịch trình không hợp lệ.",
            "hint": hint_vi,
        }
        return GeminiAttemptOutcome(
            response=None,
            raw_draft_dict=_try_parse_raw_draft_dict(raw_json),
            failure_kind="SAFETY_REFUSAL" if is_safety else (
                "PROVIDER_MALFORMED"
                if reason_code in {
                    "INVALID_JSON_SYNTAX",
                    "SCHEMA_VALIDATION_FAILED",
                    "GEMINI_NO_CANDIDATES",
                    "GEMINI_NON_OBJECT_PAYLOAD",
                    "GEMINI_UNFINISHED_DRAFT",
                    "GEMINI_MISSING_CONTENT_PARTS",
                    "GEMINI_EMPTY_TEXT",
                }
                else "PLAN_VALIDATION_FAILED"
            ),
            reason_code=reason_code,
            fallback_eligible=not is_safety,
            provider_attempts=attempt_counter[0],
            http_status=502,
            http_detail=detail,
            catalog=catalog,
            raw_places_by_id=raw_places_by_id,
            effective_windows=windows,
            effective_no_activity_days=effective_no_activity_days,
            cutoff_empty_days=cutoff_empty_days,
            cutoff_mins=cutoff_mins,
            cutoff_source=cutoff_source,
            managed_accom_ids=managed_accom_ids,
            activity_budget_cap=activity_budget_cap,
            meals_reserve_cap=meals_reserve_cap,
            meals_inc_itinerary_food=meals_inc_itinerary_food,
        )


async def generate_plan(
    context: dict,
    *,
    allowed_place_ids: set[str],
    expected_days: int,
    required_place_ids: set[str] | None = None,
    excluded_place_ids: set[str] | None = None,
) -> PlanningResponse:
    """Shortlist trusted catalog entries, then validate Gemini's draft before returning it.

    Direct callers preserve strict HTTPException semantics; hybrid multi-stage fallback
    orchestration is provided by ``fallback_planner.generate_reliable_plan``.
    """
    outcome = await attempt_gemini_plan(
        context,
        allowed_place_ids=allowed_place_ids,
        expected_days=expected_days,
        required_place_ids=required_place_ids,
        excluded_place_ids=excluded_place_ids,
    )
    if outcome.response is not None:
        return outcome.response
    raise HTTPException(outcome.http_status or 502, detail=outcome.http_detail) from None
