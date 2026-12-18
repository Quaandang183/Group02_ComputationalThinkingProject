"""Recommend packing items from normalized forecasts and place attributes."""
from collections.abc import Iterable
from datetime import date
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

from ..recommendation.reranker import field, normalized, tags


class DayForecast(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    date: date
    available: bool
    rain_probability_percent: Annotated[float, Field(ge=0, le=100)] | None = None
    min_temperature_c: FiniteFloat | None = None
    max_temperature_c: FiniteFloat | None = None


def generate_checklist(trip_dates: Iterable[date], forecasts: Iterable[DayForecast] = (),
                       places: Iterable[object] = (), *, destination_city: str | None = None) -> list[str]:
    days = set(trip_dates)
    known = {f.date: f for f in forecasts if f.available and f.date in days}
    items = ["Giấy tờ tùy thân", "Sạc điện thoại", "Bình nước cá nhân"]
    if any(f.rain_probability_percent is not None and f.rain_probability_percent >= 50 for f in known.values()):
        items.extend(["Áo mưa hoặc ô gấp", "Túi chống nước cho điện thoại"])
    if any(f.min_temperature_c is not None and f.min_temperature_c <= 18 for f in known.values()):
        items.append("Áo khoác giữ ấm")
    if any(f.max_temperature_c is not None and f.max_temperature_c >= 30 for f in known.values()):
        items.extend(["Kem chống nắng", "Mũ hoặc nón"])
    missing = sorted(day for day in days if day not in known or known[day].rain_probability_percent is None)
    if missing:
        dates = ", ".join(day.strftime("%d/%m/%Y") for day in missing)
        items.append(f"Kiểm tra lại dự báo thời tiết: {dates}")
    if normalized(destination_city) in {"đà lạt", "da lat", "dalat"}:
        items.append("Áo khoác mỏng cho sáng sớm và buổi tối")
    for place in places:
        if field(place, "is_indoor") is False:
            items.extend(["Kem chống nắng", "Mũ hoặc nón"])
        labels = tags(field(place, "tags"))
        if labels & {"trekking", "hiking", "đi bộ đường dài", "leo núi", "thác nước"}:
            items.append("Giày có độ bám tốt")
        if labels & {"đền", "chùa", "tâm linh", "temple", "pagoda"}:
            items.append("Trang phục kín đáo khi vào nơi thờ tự")
    return list(dict.fromkeys(items))
