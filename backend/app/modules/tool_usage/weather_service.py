"""Lấy dự báo OpenWeather và gom dữ liệu theo ngày giờ Việt Nam."""
from __future__ import annotations

import logging
import math
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from app.core.config import settings
from app.core.http_tls import shared_ssl_context

logger = logging.getLogger(__name__)

FORECAST_URL = "https://api.openweathermap.org/data/2.5/forecast"
LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
WEATHER_TIMEOUT_SECONDS = 15.0


def _date_range(start_date: date, end_date: date):
    current = start_date
    while current <= end_date:
        yield current
        current += timedelta(days=1)


def _normalize_date(value: date | datetime) -> date:
    """Chuẩn hóa date/datetime sang ngày dương lịch địa phương (Asia/Ho_Chi_Minh với aware datetime)."""
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(LOCAL_TZ).date()
        return value.date()
    if isinstance(value, date) and not isinstance(value, bool):
        return value
    raise ValueError("Ngày dự báo không hợp lệ")


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _rain_probability_percent(raw_pop: Any) -> float | None:
    """Chuyển đổi xác suất mưa OpenWeather (0..1) sang phần trăm (0..100) đúng một lần."""
    pop = _finite_number(raw_pop)
    if pop is None or not (0.0 <= pop <= 1.0):
        return None
    return round(pop * 100.0, 1)


def _unavailable_days(start_date: date, end_date: date, reason: str) -> list[dict[str, Any]]:
    return [
        {
            "date": day.isoformat(),
            "available": False,
            "rain_probability_percent": None,
            "reason": reason,
        }
        for day in _date_range(start_date, end_date)
    ]


async def get_daily_forecast(
    latitude: float,
    longitude: float,
    start_date: date,
    end_date: date,
) -> list[dict[str, Any]]:
    lat = _finite_number(latitude)
    lng = _finite_number(longitude)
    if lat is None or lng is None or not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise ValueError("Tọa độ không hợp lệ")

    start = _normalize_date(start_date)
    end = _normalize_date(end_date)
    if end < start:
        raise ValueError("Ngày kết thúc phải bằng hoặc sau ngày bắt đầu")
    if (end - start).days > 15:
        raise ValueError("Chỉ yêu cầu tối đa 16 ngày")

    api_key = (settings.OPENWEATHER_API_KEY or "").strip()
    if not api_key:
        return _unavailable_days(start, end, "API key chưa được cấu hình")

    params = {
        "lat": lat,
        "lon": lng,
        "appid": api_key,
        "units": "metric",
        "lang": "vi",
    }

    try:
        async with httpx.AsyncClient(timeout=WEATHER_TIMEOUT_SECONDS, verify=shared_ssl_context()) as client:
            response = await client.get(FORECAST_URL, params=params)
            response.raise_for_status()
        payload = response.json()
    except httpx.TimeoutException:
        # Không log URL hoặc exception message vì query string chứa OpenWeather API key.
        logger.warning("OpenWeather unavailable (TimeoutException)")
        return _unavailable_days(start, end, "OpenWeather quá thời gian chờ")
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code if exc.response is not None else "unknown"
        logger.warning("OpenWeather unavailable (HTTP %s)", status_code)
        if status_code == 429:
            return _unavailable_days(start, end, "OpenWeather tạm thời vượt giới hạn truy vấn")
        return _unavailable_days(start, end, "OpenWeather hiện không khả dụng")
    except httpx.HTTPError as exc:
        logger.warning("OpenWeather unavailable (%s)", type(exc).__name__)
        return _unavailable_days(start, end, "OpenWeather hiện không khả dụng")
    except (ValueError, TypeError):
        logger.warning("OpenWeather returned invalid JSON payload")
        return _unavailable_days(start, end, "Dữ liệu dự báo từ OpenWeather không hợp lệ")

    if not isinstance(payload, dict) or not isinstance(payload.get("list"), list):
        logger.warning("OpenWeather returned unexpected payload structure")
        return _unavailable_days(start, end, "Dữ liệu dự báo từ OpenWeather không hợp lệ")

    city_info = payload.get("city")
    tz_offset = city_info.get("timezone") if isinstance(city_info, dict) else None
    if (
        isinstance(tz_offset, int)
        and not isinstance(tz_offset, bool)
        and -43200 <= tz_offset <= 50400
    ):
        target_tz = LOCAL_TZ if tz_offset == 25200 else timezone(timedelta(seconds=tz_offset))
    else:
        target_tz = LOCAL_TZ

    forecasts_by_day: dict[date, list[dict[str, Any]]] = {}
    for item in payload["list"]:
        if not isinstance(item, dict):
            continue
        dt_val = _finite_number(item.get("dt"))
        if dt_val is None:
            continue
        try:
            timestamp = datetime.fromtimestamp(int(dt_val), tz=timezone.utc).astimezone(target_tz)
        except (OSError, OverflowError, ValueError):
            continue
        forecasts_by_day.setdefault(timestamp.date(), []).append(item)

    result: list[dict[str, Any]] = []
    for day in _date_range(start, end):
        items = forecasts_by_day.get(day, [])
        if not items:
            result.append({
                "date": day.isoformat(),
                "available": False,
                "rain_probability_percent": None,
                "reason": "Ngày này nằm ngoài khoảng dự báo của nhà cung cấp",
            })
            continue

        temperatures: list[float] = []
        rain_probabilities: list[float] = []
        rain_samples = []
        descriptions: set[str] = set()

        for item in items:
            main = item.get("main")
            if isinstance(main, dict):
                temp = _finite_number(main.get("temp"))
                if temp is not None:
                    temperatures.append(temp)

            rain_pct = _rain_probability_percent(item.get("pop"))
            if rain_pct is not None:
                rain_probabilities.append(rain_pct)
                at = datetime.fromtimestamp(int(item["dt"]), tz=timezone.utc).astimezone(target_tz)
                rain_samples.append({"time": at.strftime("%H:%M"), "percent": rain_pct})

            weather_list = item.get("weather")
            if isinstance(weather_list, list) and weather_list:
                first_weather = weather_list[0]
                if isinstance(first_weather, dict):
                    desc = first_weather.get("description")
                    if isinstance(desc, str) and desc.strip():
                        descriptions.add(desc.strip())

        if not temperatures and not rain_probabilities:
            result.append({
                "date": day.isoformat(),
                "available": False,
                "rain_probability_percent": None,
                "reason": "Dữ liệu dự báo không đầy đủ",
            })
            continue

        result.append({
            "date": day.isoformat(),
            "available": True,
            "rain_samples": sorted(rain_samples, key=lambda s: s["time"]),
            "rain_probability_percent": max(rain_probabilities) if rain_probabilities else None,
            "min_temperature_c": round(min(temperatures), 1) if temperatures else None,
            "max_temperature_c": round(max(temperatures), 1) if temperatures else None,
            "summary": ", ".join(sorted(descriptions)),
        })

    return result
