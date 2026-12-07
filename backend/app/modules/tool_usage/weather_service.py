"""Lấy dự báo OpenWeather và gom dữ liệu theo ngày giờ Việt Nam."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException

from app.core.config import settings


FORECAST_URL = "https://api.openweathermap.org/data/2.5/forecast"
LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def _date_range(start_date: date, end_date: date):
    current = start_date
    while current <= end_date:
        yield current
        current += timedelta(days=1)


async def get_daily_forecast(
    latitude: float,
    longitude: float,
    start_date: date,
    end_date: date,
) -> list[dict[str, Any]]:
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise ValueError("Tọa độ không hợp lệ")
    if end_date < start_date:
        raise ValueError("Ngày kết thúc phải bằng hoặc sau ngày bắt đầu")
    if (end_date - start_date).days > 15:
        raise ValueError("Chỉ yêu cầu tối đa 16 ngày")

    api_key = settings.OPENWEATHER_API_KEY
    if not api_key:
        return [
            {
                "date": day.isoformat(),
                "available": False,
                "reason": "API key chưa được cấu hình",
            }
            for day in _date_range(start_date, end_date)
        ]

    params = {
        "lat": latitude,
        "lon": longitude,
        "appid": api_key,
        "units": "metric",
        "lang": "vi",
    }

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(FORECAST_URL, params=params)
            response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail="OpenWeather hiện không khả dụng",
        ) from exc

    forecasts_by_day: dict[date, list[dict[str, Any]]] = {}
    for item in response.json().get("list", []):
        timestamp = datetime.fromtimestamp(
            int(item["dt"]),
            tz=ZoneInfo("UTC"),
        ).astimezone(LOCAL_TZ)
        forecasts_by_day.setdefault(timestamp.date(), []).append(item)

    result = []
    for day in _date_range(start_date, end_date):
        items = forecasts_by_day.get(day, [])
        if not items:
            result.append({
                "date": day.isoformat(),
                "available": False,
                "reason": "Ngày này nằm ngoài khoảng dự báo của nhà cung cấp",
            })
            continue

        temperatures = [item["main"]["temp"] for item in items]
        rain_probabilities = [item.get("pop", 0) * 100 for item in items]
        descriptions = {
            item["weather"][0]["description"]
            for item in items
            if item.get("weather")
        }

        result.append({
            "date": day.isoformat(),
            "available": True,
            "rain_probability_percent": round(max(rain_probabilities), 1),
            "min_temperature_c": round(min(temperatures), 1),
            "max_temperature_c": round(max(temperatures), 1),
            "summary": ", ".join(sorted(descriptions)),
        })

    return result