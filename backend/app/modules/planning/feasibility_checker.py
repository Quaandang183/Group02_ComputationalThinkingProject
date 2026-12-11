"""Validate schedules and propose safe check-in delay adjustments."""
from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from typing import Any, Awaitable, Callable

from fastapi import HTTPException
from app.modules.tool_usage.maps_service import get_route, estimate_route


@dataclass
class FeasibilityReport:
    feasible: bool
    verified: bool
    issues: list[str]
    warnings: list[str]
    estimated_cost: float
    route_distance_km: float
    route_duration_mins: int

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _minutes(value: str) -> int:
    """Convert a local HH:MM clock to integer minutes."""
    if not isinstance(value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        raise ValueError("Time must use HH:MM")
    h, m = map(int,value.split(":")); return h*60+m


def _clock(minutes: int) -> str:
    if not 0 <= minutes < 1440: raise ValueError("Time exceeds local day")
    return f"{minutes//60:02d}:{minutes%60:02d}"


def _read(item: Any, key: str, default: Any = None) -> Any:
    return item.get(key,default) if isinstance(item,dict) else getattr(item,key,default)


def _coordinates(place: Any) -> tuple[float,float] | None:
    try:
        lat,lng=float(_read(place,"latitude")),float(_read(place,"longitude"))
        if math.isfinite(lat) and math.isfinite(lng) and -90<=lat<=90 and -180<=lng<=180:
            return lat,lng
    except (ValueError,TypeError): pass
    return None


def opening_hours_fit(place: Any, start: int, end: int) -> bool | None:
    """Return None for unstructured or missing hours, never invent a closing time."""
    try:
        opening,closing=_minutes(_read(place,"open_time")),_minutes(_read(place,"close_time"))
    except ValueError:
        return None
    if opening==closing: return None
    if opening<closing: return opening<=start<end<=closing
    return (opening<=start<end<1440) or (0<=start<end<=closing)


async def check_plan_feasibility(days: list[list[dict[str, Any]]], places_by_id: dict[str, Any], *,
        start_date: date,total_budget: float,party_size: int,forecasts: list[dict[str,Any]] | None=None,
        daily_start: str="08:00",daily_end: str="21:00",
        route_provider: Callable[...,Awaitable[dict[str,Any]]]=get_route,
        hard_constraints: dict[str,Any] | None=None) -> FeasibilityReport:
    """Check known costs, time windows, routes and weather; unknown facts become warnings."""
    if isinstance(party_size,bool) or not isinstance(party_size,int) or party_size<1:
        raise ValueError("party_size must be at least one")
    if not math.isfinite(total_budget) or total_budget<0: raise ValueError("Invalid total budget")
    issues=[]; warnings=[]; verified=True; cost=0.0; distance=0.0; duration=0
    day_start,day_end=_minutes(daily_start),_minutes(daily_end)
    if day_end<=day_start: raise ValueError("daily_end must be later than daily_start")
    forecast_map={item.get("date"):item for item in forecasts or []}; constraints=hard_constraints or {}
    used={stop.get("place_id") for day in days for stop in day}
    if set(constraints.get("required_place_ids",[]))-used: issues.append("The itinerary omits a required place")
    if used.intersection(constraints.get("excluded_place_ids",[])): issues.append("The itinerary contains an excluded place")
    route_cache={}
    for index,stops in enumerate(days):
        calendar_day=start_date+timedelta(days=index); forecast=forecast_map.get(calendar_day.isoformat()); outdoor=False
        prev_end=None; prev_place=None
        for stop in stops:
            place=places_by_id.get(stop.get("place_id"))
            if place is None: issues.append(f"Day {index+1}: unknown place id {stop.get('place_id')}"); continue
            name=_read(place,"name",stop.get("place_id"))
            try: start,end=_minutes(stop.get("start_time")),_minutes(stop.get("end_time"))
            except ValueError: issues.append(f"Day {index+1}: invalid clock for {name}"); continue
            if start<day_start or end>day_end: issues.append(f"Day {index+1}: {name} is outside the planned day")
            if end<=start: issues.append(f"Day {index+1}: invalid stop time for {name}")
            if prev_end is not None and start<prev_end: issues.append(f"Day {index+1}: overlapping stops")
            hours=opening_hours_fit(place,start,end)
            if hours is False: issues.append(f"Day {index+1}: {name} is outside listed opening hours")
            elif hours is None: warnings.append(f"Opening hours are unknown for {name}"); verified=False
            indoor=_read(place,"is_indoor") is True; outdoor=outdoor or not indoor
            if constraints.get("must_be_indoor") and not indoor: issues.append(f"{name} violates the indoor-only constraint")
            if constraints.get("accessibility_notes"): warnings.append("Accessibility notes need manual verification against venue details"); verified=False
            try:
                price=float(_read(place,"ticket_price"))
                if price<0 or not math.isfinite(price): raise ValueError
                cost+=price*party_size
            except (ValueError,TypeError): warnings.append(f"Ticket price is unknown for {name}"); verified=False
            if prev_place is not None:
                a,b=_coordinates(prev_place),_coordinates(place)
                if a is None or b is None: warnings.append("A route leg is missing coordinates; travel time cannot be verified"); verified=False
                else:
                    key=(a,b)
                    if key not in route_cache:
                        try:
                            route=await route_provider(a,b,"driving")
                            if not math.isfinite(float(route["duration_mins"])) or float(route["duration_mins"])<0 or not math.isfinite(float(route["distance_km"])) or float(route["distance_km"])<0: raise ValueError
                        except (HTTPException,ValueError,TypeError,KeyError):
                            route=estimate_route(a,b); warnings.append("Maps service unavailable; using rough distance estimate")
                        route_cache[key]=route
                    route=route_cache[key]; travel=math.ceil(float(route["duration_mins"])); duration+=travel; distance+=float(route["distance_km"])
                    if start-prev_end<travel: issues.append(f"Day {index+1}: travel time does not fit between consecutive stops")
                    if not route.get("verified"): warnings.append("At least one route uses an estimate rather than a verified route"); verified=False
            prev_end,prev_place=end,place
        if outdoor:
            if not forecast or not forecast.get("available") or forecast.get("rain_probability_percent") is None:
                warnings.append(f"Weather forecast unavailable for {calendar_day.isoformat()}"); verified=False
            elif float(forecast["rain_probability_percent"])>=70:
                msg=f"Day {index+1}: high rain probability conflicts with outdoor activities"
                if constraints.get("weather_conflicts_are_warnings"):
                    warnings.append(msg)
                else:
                    issues.append(msg)
    if cost>float(total_budget): issues.append("Known ticket costs exceed the total trip budget")
    warnings.append("This estimate includes known ticket prices; meals, transport and accommodation may be additional.")
    return FeasibilityReport(not issues,verified,list(dict.fromkeys(issues)),list(dict.fromkeys(warnings)),round(cost,2),round(distance,2),duration)


def propose_delayed_schedule(rows: list[Any], item_id: str, actual_minutes: int,
        places_by_id: dict[str,Any], protected_ids: set[str] | None=None,
        daily_end: str="21:00") -> tuple[list[dict[str,Any]], list[str]]:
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
    updates=[]; warnings=[]
    for row in ordered:
        if _read(row,"day_number")!=day or _read(row,"order_index")<order: continue
        row_id=_read(row,"id")
        if row_id in protected or _read(row,"status","PENDING") not in {"PENDING",None}:
            return [],["Không dời lịch vì điểm hiện tại hoặc điểm phía sau đã được check-in/xử lý."]
        start=_minutes(_read(row,"start_time"))+delta; end=_minutes(_read(row,"end_time"))+delta
        if end>_minutes(daily_end) or start>=end: return [],["Không thể dời lịch trong quỹ giờ còn lại của ngày."]
        fit=opening_hours_fit(places_by_id.get(_read(row,"place_id")),start,end)
        if fit is False: return [],["Không dời lịch vì vượt giờ mở cửa của một điểm đến."]
        if fit is None: warnings.append("Một điểm đến chưa có giờ mở cửa xác minh.")
        updates.append({"item_id":row_id,"start_time":_clock(start),"end_time":_clock(end)})
    return updates,list(dict.fromkeys(warnings))
