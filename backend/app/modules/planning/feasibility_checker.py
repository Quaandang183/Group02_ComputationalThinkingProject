"""Validate schedules and propose safe check-in delay adjustments."""
from __future__ import annotations

import math
import re
from collections.abc import Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Awaitable, Callable

import httpx
from fastapi import HTTPException
from app.modules.planning.budget_planner import CENT
from app.modules.planning.opening_hours_service import (
    evaluate_opening_hours,
    find_open_slot_for_day,
    format_hhmm,
    trip_day_date,
)
from app.modules.planning.place_cost_service import (
    build_budget_status_message,
    estimate_place_cost,
    format_vnd,
    to_decimal_money,
)
from app.modules.recommendation.reranker import can_repeat_across_days
from app.modules.tool_usage.maps_service import get_route, estimate_route


_REPLACEMENT_SCOPE: ContextVar[tuple[int, int] | None] = ContextVar("tripwise_replacement_scope", default=None)


@contextmanager
def replacement_scope(day_number: int, stop_index: int):
    """Scope provider checks without changing the existing Backend callback signature."""
    token = _REPLACEMENT_SCOPE.set((day_number, stop_index))
    try:
        yield
    finally:
        _REPLACEMENT_SCOPE.reset(token)


@dataclass
class FeasibilityReport:
    feasible: bool
    verified: bool
    issues: list[str]
    warnings: list[str]
    estimated_cost: float
    route_distance_km: float
    route_duration_mins: int

    _stop_verified: dict[tuple[int, int], bool] = field(default_factory=dict)
    _route_verified: dict[tuple[int, int], bool] = field(default_factory=dict)
    _traffic_status: dict[tuple[int, int], str | None] = field(default_factory=dict)
    _scoped_issues: dict[str, set[tuple[int, int]]] = field(default_factory=dict)
    _stop_prices: dict[tuple[int, int], float] = field(default_factory=dict)
    _cost_complete: bool = False
    _activities_confirmed_free: bool = False

    def as_dict(self) -> dict[str, Any]:
        """Preserve the original public report shape."""
        return {
            "feasible": self.feasible, "verified": self.verified, "issues": self.issues,
            "warnings": self.warnings, "estimated_cost": self.estimated_cost,
            "route_distance_km": self.route_distance_km, "route_duration_mins": self.route_duration_mins,
        }

    def replacement_is_verified(self, day: int, index: int, old_ticket_price: Any, *, traffic: bool = False) -> bool:
        """Require verified evidence for the changed stop, adjacent legs and budget impact."""
        target = (day, index)
        if not self._stop_verified.get(target):
            return False
        if not self.feasible and not self.issues:
            return False
        for issue in self.issues:
            slots = self._scoped_issues.get(issue)
            if not slots or target in slots:
                return False
        if any(not self._route_verified.get(key, True) for key in ((day, index), (day, index + 1))):
            return False
        if traffic and self._traffic_status.get(target) != "NORMAL":
            return False
        if self._cost_complete:
            return True
        old = _price(old_ticket_price)
        return old is not None and self._stop_prices[target] <= old


def _minutes(value: str) -> int:
    """Convert a local HH:MM clock to integer minutes."""
    if not isinstance(value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        raise ValueError("Time must use HH:MM")
    h, m = map(int,value.split(":")); return h*60+m


def _boundary(value: str) -> int:
    return 1440 if value == "24:00" else _minutes(value)


def activity_windows(raw: Any, expected_days: int) -> dict[int, list[tuple[int, int]]] | None:
    """Read local daytime windows computed after Backend travel and lodging blocks."""
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise ValueError("activity_windows must be a list")
    windows: dict[int, list[tuple[int, int]]] = {}
    for record in raw:
        if not isinstance(record, dict):
            raise ValueError("Invalid activity window")
        day = record.get("day_number")
        if type(day) is not int or not 1 <= day <= expected_days:
            raise ValueError("Invalid activity window day")
        start, end = _minutes(record.get("start_time")), _boundary(record.get("end_time"))
        if start >= end:
            raise ValueError("Activity windows cannot cross midnight")
        windows.setdefault(day, []).append((start, end))
    for ranges in windows.values():
        ranges.sort()
        if any(first[1] > second[0] for first, second in zip(ranges, ranges[1:])):
            raise ValueError("Activity windows cannot overlap")
    return windows


def window_contains(windows: Sequence[tuple[int, int]], start: str, end: str) -> bool:
    """Check that a daytime activity fits inside one free window."""
    a, b = _minutes(start), _minutes(end)
    return any(low <= a < b <= high for low, high in windows)


def _price(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) and result >= 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def _clock(minutes: int) -> str:
    if not 0 <= minutes < 1440: raise ValueError("Time exceeds local day")
    return f"{minutes//60:02d}:{minutes%60:02d}"


def _read(item: Any, key: str, default: Any = None) -> Any:
    return item.get(key,default) if isinstance(item,dict) else getattr(item,key,default)


def _coordinates(place: Any) -> tuple[float, float] | None:
    raw_lat = _read(place, "latitude")
    raw_lng = _read(place, "longitude")
    if raw_lat is None or raw_lng is None or isinstance(raw_lat, bool) or isinstance(raw_lng, bool):
        return None
    try:
        lat, lng = float(raw_lat), float(raw_lng)
        if not (math.isfinite(lat) and math.isfinite(lng) and -90 <= lat <= 90 and -180 <= lng <= 180):
            return None
        # Never treat Null Island (0, 0) as valid real-world trip coordinates.
        if lat == 0.0 and lng == 0.0:
            return None
        return lat, lng
    except (ValueError, TypeError):
        return None


def opening_hours_fit(place: Any, start: int, end: int, visit_date: date | None = None) -> bool | None:
    """Return True if open for full [start, end], False if closed/out-of-hours, None if unknown."""
    return evaluate_opening_hours(place, start, end, visit_date=visit_date).fits


async def check_plan_feasibility(
    days: list[list[dict[str, Any]]], places_by_id: dict[str, Any], *,
    start_date: date, total_budget: float, party_size: int, forecasts: list[dict[str, Any]] | None = None,
    daily_start: str = "00:00", daily_end: str = "24:00",
    route_provider: Callable[..., Awaitable[dict[str, Any]]] = get_route,
    hard_constraints: dict[str, Any] | None = None,
) -> FeasibilityReport:
    """Check local activities; fixed overnight transport stays outside the activity list."""
    if isinstance(party_size, bool) or not isinstance(party_size, int) or party_size < 1:
        raise ValueError("party_size must be at least one")
    if not math.isfinite(total_budget) or total_budget < 0:
        raise ValueError("Invalid total budget")
    daily = (_minutes(daily_start), _boundary(daily_end))
    if daily[1] <= daily[0]:
        raise ValueError("daily_end must be later than daily_start")
    constraints = hard_constraints or {}
    windows = activity_windows(constraints.get("activity_windows"), len(days))
    forecast_map = {str(item.get("date")): item for item in forecasts or []}
    report = FeasibilityReport(True, True, [], [], 0, 0, 0, _cost_complete=True)
    route_cache = {}
    scope = _REPLACEMENT_SCOPE.get()
    skipped_routes = False

    def issue(message: str, *slots: tuple[int, int]) -> None:
        report.issues.append(message)
        if slots:
            report._scoped_issues.setdefault(message, set()).update(slots)

    first_visit: dict[Any, tuple[int, int]] = {}
    first_today: dict[tuple[int, Any], tuple[int, int]] = {}
    used = {stop.get("place_id") for day in days for stop in day}
    if set(constraints.get("required_place_ids", [])) - used:
        issue("Lịch trình thiếu địa điểm bắt buộc.")
    if used.intersection(constraints.get("excluded_place_ids", [])):
        issue("Lịch trình có địa điểm đã bị loại.")
    known_cost_dec = Decimal("0.00")
    uncertain_min_dec = Decimal("0.00")
    uncertain_max_dec = Decimal("0.00")
    has_lower_bound = False
    has_strict_lower_bound = False
    unknown_cost_count = 0
    seen_lodging_cost_ids: set[str] = set()
    managed_accom_ids = {str(x) for x in (constraints.get("managed_accommodation_place_ids") or ()) if x}
    logi_min_dec = to_decimal_money(constraints.get("logistics_min_cost")) or Decimal("0.00")
    logi_max_raw = constraints.get("logistics_max_cost")
    logi_max_dec = to_decimal_money(logi_max_raw) if logi_max_raw is not None else None
    logi_has_unknown = bool(constraints.get("logistics_has_unknown"))
    logi_has_lb = bool(constraints.get("logistics_has_lower_bound"))
    logi_has_strict_lb = bool(constraints.get("logistics_has_strict_lower_bound"))
    has_logistics_budget = bool(
        constraints.get("has_logistics_budget")
        or logi_min_dec > 0
        or logi_has_unknown
        or logi_has_lb
    )
    for n, stops in enumerate(days, 1):
        day = start_date + timedelta(days=n - 1)
        prefix = f"Ngày {day:%d/%m/%Y}"
        forecast = forecast_map.get(day.isoformat())
        probability = _price(forecast.get("rain_probability_percent")) if forecast and forecast.get("available") else None
        probability = probability if probability is not None and probability <= 100 else None
        for index, stop in enumerate(stops):
            slot = (n, index)
            report._stop_verified[slot] = False
            pid = stop.get("place_id")
            place = places_by_id.get(pid)
            name = _read(place, "name", pid)
            if place is not None:
                previous_visit = first_today.get((n, pid))
                if previous_visit is None and not can_repeat_across_days(place):
                    previous_visit = first_visit.get(pid)
                if previous_visit is not None:
                    first_day = start_date + timedelta(days=previous_visit[0] - 1)
                    issue(f"{name} bị xếp trùng vào ngày {first_day:%d/%m/%Y} và {day:%d/%m/%Y}.",
                          previous_visit, slot)
                first_today.setdefault((n, pid), slot)
                first_visit.setdefault(pid, slot)

            cost_est = estimate_place_cost(place, party_size=party_size) if place is not None else None
            cost_verified = False
            if place is not None and pid and str(pid) in managed_accom_ids:
                # Managed accommodation cost is already accounted for in logistics; never double-count.
                cost_verified = True
                report._stop_prices[slot] = 0.0
            elif place is None or cost_est is None:
                report._cost_complete = False
                unknown_cost_count += 1
                report.warnings.append(f"{prefix}: chưa xác minh giá vé tại {name}.")
            elif cost_est.is_lodging_rate:
                # Lodging room/unit rates belong to accommodation logistics; never multiply by party_size.
                report._cost_complete = False
                if not pid or pid not in seen_lodging_cost_ids:
                    if pid:
                        seen_lodging_cost_ids.add(str(pid))
                    unknown_cost_count += 1
                    report.warnings.append(
                        f"{prefix}: {name} tính giá theo phòng/nguyên căn mỗi đêm; cần cấu hình ở mục lưu trú để tránh tính sai theo đầu người."
                    )
            elif cost_est.is_unknown:
                report._cost_complete = False
                unknown_cost_count += 1
                if cost_est.pricing_model in ("per_glass", "per_item", "unknown_unit"):
                    report.warnings.append(f"{prefix}: {name} ({cost_est.summary_vi}).")
                else:
                    report.warnings.append(f"{prefix}: chưa xác minh giá tại {name}.")
            elif cost_est.is_lower_bound:
                report._cost_complete = False
                has_lower_bound = True
                if cost_est.operator == ">":
                    has_strict_lower_bound = True
                if cost_est.min_total is not None:
                    uncertain_min_dec += cost_est.min_total
                report.warnings.append(f"{prefix}: chi phí tại {name} là giá cận dưới ({cost_est.summary_vi}).")
            elif cost_est.is_range:
                report._cost_complete = False
                if cost_est.min_total is not None:
                    uncertain_min_dec += cost_est.min_total
                if cost_est.max_total is not None:
                    uncertain_max_dec += cost_est.max_total
                report.warnings.append(f"{prefix}: chi phí tại {name} ước tính theo khoảng ({cost_est.summary_vi}).")
            elif cost_est.known_exact is not None:
                cost_verified = True
                if cost_est.unit_price_min is not None:
                    report._stop_prices[slot] = float(cost_est.unit_price_min)
                known_cost_dec += cost_est.known_exact
                if cost_est.pricing_model == "estimated_per_person":
                    report.warnings.append(f"{prefix}: chi phí tại {name} là mức ước tính theo đầu người ({cost_est.summary_vi}).")

            if place is None:
                issue(f"{prefix}: không tìm thấy điểm {name} trong catalog.", slot)
            else:
                try:
                    start, end = _minutes(stop.get("start_time")), _minutes(stop.get("end_time"))
                except ValueError:
                    issue(f"{prefix}: giờ tham quan tại {name} không hợp lệ.", slot)
                else:
                    bounds = windows.get(n, ()) if windows is not None else (daily,)
                    if not any(a <= start < end <= b for a, b in bounds):
                        issue(f"{prefix}: {name} nằm ngoài khung giờ hoạt động.", slot)
                    avg_dur = _read(place, "avg_duration_mins")
                    if isinstance(avg_dur, int) and not isinstance(avg_dur, bool) and avg_dur >= 30:
                        min_reasonable = max(15, avg_dur // 3)
                        if 0 < (end - start) < min_reasonable:
                            report.warnings.append(
                                f"{prefix}: thời lượng tham quan tại {name} ({end - start} phút) ngắn hơn nhiều so với mức gợi ý ({avg_dur} phút)."
                            )
                    hours_eval = evaluate_opening_hours(place, start, end, visit_date=day)
                    hours = hours_eval.fits
                    if hours is False:
                        detail = f" ({hours_eval.reason})" if hours_eval.reason else ""
                        issue(f"{prefix}: {name} nằm ngoài giờ mở cửa{detail}", slot)
                        alt_slot = find_open_slot_for_day(place, end - start, bounds, visit_date=day)
                        if alt_slot is not None:
                            report.warnings.append(
                                f"{prefix}: gợi ý khung giờ khác cho {name}: {format_hhmm(alt_slot[0])}–{format_hhmm(alt_slot[1])}."
                            )
                    elif hours is None:
                        report.warnings.append(
                            f"{prefix}: chưa xác minh giờ mở cửa tại {name}"
                            + (f" ({hours_eval.reason})" if hours_eval.reason else ".")
                        )
                    status = _read(place, "verification_status")
                    if status is not None and status != "verified":
                        issue(f"{prefix}: địa điểm {name} chưa được xác minh.", slot)
                    raw_indoor = _read(place, "is_indoor")
                    indoor = raw_indoor is True
                    outdoor = raw_indoor is False
                    weather_unknown = raw_indoor is None
                    if constraints.get("must_be_indoor") and not indoor:
                        issue(f"{prefix}: {name} không đáp ứng yêu cầu trong nhà.", slot)
                    accessibility = bool(constraints.get("accessibility_notes"))
                    if accessibility:
                        report.warnings.append(f"{prefix}: cần kiểm tra khả năng tiếp cận tại {name}.")
                    if outdoor:
                        if probability is None:
                            report.warnings.append(f"{prefix}: chưa có dự báo mưa để kiểm tra hoạt động ngoài trời.")
                        elif probability >= 70:
                            msg = f"{prefix}: khả năng mưa cao tại điểm ngoài trời {name}."
                            if constraints.get("weather_conflicts_are_warnings"):
                                report.warnings.append(msg)
                            else:
                                issue(msg, slot)
                    elif weather_unknown:
                        if probability is None:
                            report.warnings.append(
                                f"{prefix}: chưa rõ không gian trong nhà/ngoài trời và chưa có dự báo mưa tại {name}."
                            )
                        elif probability >= 70:
                            msg = f"{prefix}: khả năng mưa cao ({probability}%) và {name} chưa xác định không gian trong nhà hay ngoài trời."
                            if constraints.get("weather_conflicts_are_warnings"):
                                report.warnings.append(msg)
                            else:
                                issue(msg, slot)
                    weather_verified = indoor or (outdoor and probability is not None and probability < 70)
                    report._stop_verified[slot] = (
                        hours is True and cost_verified and not accessibility
                        and status == "verified" and weather_verified
                    )

            if not index:
                continue
            previous = stops[index - 1]
            adjacent = ((n, index - 1), slot)
            report._route_verified[slot] = False
            try:
                gap = _minutes(stop.get("start_time")) - _minutes(previous.get("end_time"))
            except ValueError:
                continue
            # The pair index identifies the leg entering the current stop.
            if gap < 0:
                issue(f"{prefix}, chặng {index}: hai hoạt động trùng giờ.", *adjacent)
            if scope is not None and scope not in adjacent:
                skipped_routes = True
                continue
            a, b = _coordinates(places_by_id.get(previous.get("place_id"))), _coordinates(place)
            label = f"{prefix}, chặng {index}"
            if a is None or b is None:
                report.warnings.append(f"{label}: thiếu tọa độ để xác minh thời gian đi.")
                continue
            if (a, b) not in route_cache:
                try:
                    route = await route_provider(a, b, "driving")
                    if _price(route.get("distance_km")) is None or _price(route.get("duration_mins")) is None:
                        raise ValueError("Missing route measurements")
                except (HTTPException, httpx.RequestError, TimeoutError, ValueError, TypeError, AttributeError):
                    route = estimate_route(a, b)
                route_cache[a, b] = route
            route = route_cache[a, b]
            travel = math.ceil(float(route["duration_mins"]))
            report.route_duration_mins += travel
            report.route_distance_km += float(route["distance_km"])
            route_verified = route.get("verified") is True
            report._route_verified[slot] = route_verified
            report._traffic_status[slot] = route.get("traffic_status") if route_verified else None
            if not route_verified:
                report.warnings.append(f"{label}: thời gian đi chỉ là ước tính, chưa xác minh.")
            if 0 <= gap < travel:
                msg = f"{label}: không đủ thời gian di chuyển giữa hai điểm."
                if route_verified:
                    issue(msg, *adjacent)
                else:
                    report.warnings.append(msg)
            if route_verified and route.get("traffic_status") == "HEAVY":
                report.warnings.append(f"{label}: tuyến đường đang có độ trễ do ùn tắc.")
    report.estimated_cost = float(known_cost_dec.quantize(CENT, rounding=ROUND_HALF_UP))
    # Capture activity certainty before folding in uncertain transport and room prices.
    report._activities_confirmed_free = report._cost_complete and known_cost_dec == 0
    total_budget_dec = to_decimal_money(total_budget) or Decimal("0.00")
    if has_logistics_budget:
        if logi_has_unknown:
            unknown_cost_count += 1
            report._cost_complete = False
        if logi_has_lb:
            has_lower_bound = True
            report._cost_complete = False
        if logi_has_strict_lb:
            has_strict_lower_bound = True
        if logi_max_dec is not None and logi_max_dec > logi_min_dec:
            uncertain_min_dec += logi_min_dec
            uncertain_max_dec += logi_max_dec
        elif logi_min_dec > 0:
            uncertain_min_dec += logi_min_dec
            if not logi_has_unknown and not logi_has_lb:
                uncertain_max_dec += logi_min_dec
    min_floor_dec = (known_cost_dec + uncertain_min_dec).quantize(CENT, rounding=ROUND_HALF_UP)
    max_ceiling_dec: Decimal | None = (
        None
        if (has_lower_bound or unknown_cost_count > 0)
        else (known_cost_dec + uncertain_max_dec).quantize(CENT, rounding=ROUND_HALF_UP)
    )
    if max_ceiling_dec is not None and total_budget_dec > 0 and max_ceiling_dec > total_budget_dec:
        report._cost_complete = False
    strict_over = total_budget_dec > 0 and (
        min_floor_dec > total_budget_dec or (has_strict_lower_bound and min_floor_dec >= total_budget_dec)
    )
    if strict_over or (total_budget_dec == 0 and min_floor_dec > 0):
        status_msg, _ = build_budget_status_message(
            total_budget=total_budget_dec,
            known_total=known_cost_dec,
            unknown_count=unknown_cost_count,
            uncertain_min_extra=uncertain_min_dec,
            uncertain_max_extra=None if (has_lower_bound or unknown_cost_count > 0) else uncertain_max_dec,
            has_lower_bound=has_lower_bound,
            has_strict_lower_bound=has_strict_lower_bound,
        )
        issue(status_msg if total_budget_dec > 0 else f"Tổng chi phí dự kiến tối thiểu ({format_vnd(min_floor_dec)}) vượt ngân sách chuyến đi (0đ).")
    elif unknown_cost_count > 0 or has_lower_bound or uncertain_max_dec > uncertain_min_dec:
        status_msg, _ = build_budget_status_message(
            total_budget=total_budget_dec,
            known_total=known_cost_dec,
            unknown_count=unknown_cost_count,
            uncertain_min_extra=uncertain_min_dec,
            uncertain_max_extra=None if (has_lower_bound or unknown_cost_count > 0) else uncertain_max_dec,
            has_lower_bound=has_lower_bound,
            has_strict_lower_bound=has_strict_lower_bound,
        )
        report.warnings.append(status_msg)
    if skipped_routes:
        report.warnings.append("Chỉ kiểm tra các chặng liền kề điểm thay thế; các chặng khác chưa xác minh lại.")
    if has_logistics_budget:
        report.warnings.append("Ước tính đã tính kèm phương tiện/lưu trú và các điểm tham quan có giá xác định; chi phí ăn uống và khoản chưa rõ giá có thể phát sinh thêm.")
    else:
        report.warnings.append("Ước tính chỉ gồm chi phí điểm tham quan đã biết, chưa gồm phương tiện và lưu trú.")
    report.feasible = not report.issues
    report.verified = (
        bool(report._stop_verified) and all(report._stop_verified.values())
        and all(report._route_verified.values())
    )
    report.issues = list(dict.fromkeys(report.issues))
    report.warnings = list(dict.fromkeys(report.warnings))
    report.route_distance_km = round(report.route_distance_km, 2)
    return report


def propose_delayed_schedule(rows: list[Any], item_id: str, actual_minutes: int,
        places_by_id: dict[str,Any], protected_ids: set[str] | None=None,
        daily_end: str="24:00", *, daily_start: str = "00:00",
        windows_by_day: dict[int, list[tuple[int, int]]] | None = None,
        start_date: date | None = None) -> tuple[list[dict[str,Any]], list[str]]:
    """Shift only the current and following pending stops on the same day.

    The proposal preserves visit duration and existing travel gaps. Return no updates
    if a stop was already visited, if the day overflows, or known hours conflict.
    """
    protected=protected_ids or set()
    ordered=sorted(rows,key=lambda x:(_read(x,"day_number"),_read(x,"order_index")))
    target=next((x for x in ordered if _read(x,"id")==item_id),None)
    if target is None: raise ValueError("Unknown itinerary item")
    delta=max(0,actual_minutes-_minutes(_read(target,"start_time")))
    if not delta: return [],[]
    day=_read(target,"day_number"); order=_read(target,"order_index")
    visit_day = trip_day_date(start_date, day)
    daily_bounds = (_minutes(daily_start), _boundary(daily_end))
    if daily_bounds[0] >= daily_bounds[1]:
        raise ValueError("Invalid daily activity bounds")
    bounds = windows_by_day.get(day, ()) if windows_by_day is not None else (daily_bounds,)
    updates=[]; warnings=[]
    for row in ordered:
        if _read(row,"day_number")!=day or _read(row,"order_index")<order: continue
        row_id=_read(row,"id")
        if row_id in protected or _read(row,"status","PENDING") not in {"PENDING",None}:
            return [],["Không dời lịch vì điểm hiện tại hoặc điểm phía sau đã được check-in/xử lý."]
        old_start, old_end = _minutes(_read(row, "start_time")), _minutes(_read(row, "end_time"))
        start, end = old_start + delta, old_end + delta
        if end >= 1440 or not any(low <= old_start < old_end <= high and low <= start < end <= high
                                  for low, high in bounds):
            return [], ["Không thể dời lịch: hoạt động vượt khung rảnh hoặc giờ kết thúc của ngày."]
        fit=opening_hours_fit(places_by_id.get(_read(row,"place_id")),start,end,visit_date=visit_day)
        if fit is False: return [],["Không dời lịch vì vượt giờ mở cửa của một điểm đến."]
        if fit is None: warnings.append("Một điểm đến chưa có giờ mở cửa xác minh.")
        updates.append({"item_id":row_id,"start_time":_clock(start),"end_time":_clock(end)})
    return updates,list(dict.fromkeys(warnings))
