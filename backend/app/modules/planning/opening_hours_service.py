"""Weekly opening-hours evaluation and scheduling helpers (BE05.2).

Evaluates real trip dates in Asia/Ho_Chi_Minh timezone using strict precedence:
1. Normalized ``opening_schedule`` from BE05.1.
2. Legacy ``open_time`` / ``close_time`` ONLY when ``opening_schedule`` has no
   usable weekly/daily schedule and is not check-in/out-only or temporary-only.
3. ``UNKNOWN`` when no reliable opening-hours data exists.

Never falls back to legacy hours when the weekly schedule explicitly marks a
day as CLOSED or omits that weekday.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

WEEKDAY_CODES: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
WEEKDAY_LABELS_VI: dict[str, str] = {
    "mon": "Thứ Hai",
    "tue": "Thứ Ba",
    "wed": "Thứ Tư",
    "thu": "Thứ Năm",
    "fri": "Thứ Sáu",
    "sat": "Thứ Bảy",
    "sun": "Chủ Nhật",
}

_NON_VISIT_SCHEDULE_STATUSES = frozenset({"checkin_checkout_only", "temporary_status_only"})
_FALLBACK_ALLOWED_STATUSES = frozenset({"unknown", "unparsed", ""})

OpeningState = Literal["OPEN", "CLOSED", "UNKNOWN"]
OpeningSource = Literal["opening_schedule", "legacy_open_close", "unknown"]


@dataclass(frozen=True)
class OpeningHoursEvaluation:
    """Result of checking an activity slot against a place's opening schedule."""

    status: OpeningState
    fits: bool | None
    reason: str | None
    source: OpeningSource
    day_code: str | None = None
    visit_date: str | None = None
    day_status: OpeningState = "UNKNOWN"
    shifts: tuple[dict[str, Any], ...] = ()
    is_24h: bool = False


def _read(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def parse_hhmm(value: Any) -> int | None:
    """Parse ``HH:MM`` into minutes since 00:00 (0..1440), returning None if invalid."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    parts = text.split(":")
    if len(parts) != 2:
        return None
    if not (parts[0].isdigit() and parts[1].isdigit()) or len(parts[1]) != 2 or len(parts[0]) not in (1, 2):
        return None
    hour, minute = int(parts[0]), int(parts[1])
    if hour == 24 and minute == 0:
        return 1440
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def format_hhmm(minutes: int) -> str:
    """Format minutes since midnight as ``HH:MM`` (allowing ``24:00``)."""
    mins = max(0, min(1440, int(minutes)))
    if mins == 1440:
        return "24:00"
    return f"{mins // 60:02d}:{mins % 60:02d}"


def coerce_visit_date(value: date | datetime | str | None) -> date | None:
    """Normalize a date, datetime (to Asia/Ho_Chi_Minh), or ISO date string into ``date``."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value.astimezone(LOCAL_TZ).date() if value.tzinfo is not None else value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            if "T" in text:
                if text.endswith("Z"):
                    text = text[:-1] + "+00:00"
                dt = datetime.fromisoformat(text)
                return dt.astimezone(LOCAL_TZ).date() if dt.tzinfo is not None else dt.date()
            return date.fromisoformat(text)
        except ValueError:
            return None
    return None


def trip_day_date(start_date: date | datetime | str | None, day_number: int) -> date | None:
    """Return the actual calendar date for ``day_number`` (1-indexed) from ``start_date``."""
    base = coerce_visit_date(start_date)
    if base is None or isinstance(day_number, bool) or not isinstance(day_number, int) or day_number < 1:
        return None
    return base + timedelta(days=day_number - 1)


def weekday_code(visit_date: date) -> str:
    return WEEKDAY_CODES[visit_date.weekday()]


def previous_weekday_code(visit_date: date) -> str:
    return WEEKDAY_CODES[(visit_date.weekday() - 1) % 7]


def _parse_shift_entry(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    open_raw = raw.get("open")
    close_raw = raw.get("close")
    open_m = parse_hhmm(open_raw)
    close_m = parse_hhmm(close_raw)
    if open_m is None or close_m is None or open_m == close_m:
        return None
    overnight = bool(raw.get("overnight")) if isinstance(raw.get("overnight"), bool) else (close_m < open_m)
    if close_m < open_m:
        overnight = True
    return {
        "open": format_hhmm(open_m),
        "close": format_hhmm(close_m),
        "open_mins": open_m,
        "close_mins": close_m,
        "overnight": overnight,
    }


def _parse_shifts_list(raw_shifts: Any) -> tuple[dict[str, Any], ...] | None:
    if not isinstance(raw_shifts, Sequence) or isinstance(raw_shifts, (str, bytes)):
        return None
    parsed: list[dict[str, Any]] = []
    for entry in raw_shifts:
        item = _parse_shift_entry(entry)
        if item is None:
            return None
        parsed.append(item)
    return tuple(parsed)


def _merge_intervals(intervals: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    valid = sorted((a, b) for a, b in intervals if a < b)
    if not valid:
        return []
    merged = [valid[0]]
    for start, end in valid[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _legacy_day_info(place: Any) -> dict[str, Any] | None:
    open_raw = _read(place, "open_time")
    close_raw = _read(place, "close_time")
    open_m = parse_hhmm(open_raw)
    close_m = parse_hhmm(close_raw)
    if open_m is None or close_m is None or open_m == close_m:
        return None
    if open_m == 0 and close_m in (1439, 1440):
        shift = {
            "open": "00:00",
            "close": "24:00",
            "open_mins": 0,
            "close_mins": 1440,
            "overnight": False,
        }
        return {
            "status": "OPEN",
            "source": "legacy_open_close",
            "is_24h": True,
            "shifts": (shift,),
            "prev_overnight_shifts": (),
            "reason": None,
        }
    overnight = close_m < open_m
    shift = {
        "open": format_hhmm(open_m),
        "close": format_hhmm(close_m),
        "open_mins": open_m,
        "close_mins": close_m,
        "overnight": overnight,
    }
    return {
        "status": "OPEN",
        "source": "legacy_open_close",
        "is_24h": False,
        "shifts": (shift,),
        "prev_overnight_shifts": (shift,) if overnight else (),
        "reason": None,
    }


def _extract_day_entry(day_entry: Any, day_code: str | None) -> dict[str, Any]:
    """Extract normalized state/shifts for a single day object in ``opening_schedule.days``."""
    if not isinstance(day_entry, Mapping):
        return {"status": "UNKNOWN", "is_24h": False, "shifts": (), "reason": "Dữ liệu lịch mở cửa trong ngày không hợp lệ."}

    state_raw = str(day_entry.get("state") or "").strip().upper()
    closed_flag = day_entry.get("closed")
    open_24h_flag = day_entry.get("open_24h") is True

    if state_raw == "CLOSED" or closed_flag is True:
        label = WEEKDAY_LABELS_VI.get(day_code or "", "ngày này")
        return {
            "status": "CLOSED",
            "is_24h": False,
            "shifts": (),
            "reason": f"Địa điểm đóng cửa vào {label}.",
        }

    if open_24h_flag:
        shift = {
            "open": "00:00",
            "close": "24:00",
            "open_mins": 0,
            "close_mins": 1440,
            "overnight": False,
        }
        return {"status": "OPEN", "is_24h": True, "shifts": (shift,), "reason": None}

    if state_raw == "UNKNOWN":
        return {"status": "UNKNOWN", "is_24h": False, "shifts": (), "reason": "Chưa có dữ liệu giờ mở cửa cho ngày này."}

    parsed_shifts = _parse_shifts_list(day_entry.get("shifts"))
    if parsed_shifts is None or len(parsed_shifts) == 0:
        return {"status": "UNKNOWN", "is_24h": False, "shifts": (), "reason": "Chưa có khung giờ mở cửa hợp lệ cho ngày này."}

    # Treat explicit 00:00-23:59 / 00:00-24:00 single shift as all-day open.
    if len(parsed_shifts) == 1 and parsed_shifts[0]["open_mins"] == 0 and parsed_shifts[0]["close_mins"] in (1439, 1440):
        shift = {
            "open": "00:00",
            "close": "24:00",
            "open_mins": 0,
            "close_mins": 1440,
            "overnight": False,
        }
        return {"status": "OPEN", "is_24h": True, "shifts": (shift,), "reason": None}

    return {"status": "OPEN", "is_24h": False, "shifts": parsed_shifts, "reason": None}


def _extract_prev_overnight_shifts(days_map: Mapping[str, Any], prev_code: str) -> tuple[dict[str, Any], ...]:
    prev_entry = days_map.get(prev_code)
    if not isinstance(prev_entry, Mapping):
        return ()
    parsed = _extract_day_entry(prev_entry, prev_code)
    if parsed["status"] != "OPEN":
        return ()
    return tuple(s for s in parsed["shifts"] if s.get("overnight") and s["close_mins"] > 0)


def get_day_opening_info(place: Any, visit_date: date | datetime | str | None = None) -> dict[str, Any]:
    """Resolve effective opening hours for ``place`` on ``visit_date`` with strict precedence."""
    day_d = coerce_visit_date(visit_date)
    d_code = weekday_code(day_d) if day_d is not None else None
    schedule = _read(place, "opening_schedule")

    if isinstance(schedule, Mapping):
        status = str(schedule.get("status") or "").strip().lower()
        days_map = schedule.get("days")
        top_shifts = schedule.get("shifts")

        if status in _NON_VISIT_SCHEDULE_STATUSES:
            msg = (
                "Địa điểm chỉ có giờ nhận/trả phòng, chưa có giờ mở cửa tham quan."
                if status == "checkin_checkout_only"
                else "Địa điểm chỉ có trạng thái hoạt động tạm thời, chưa rõ giờ mở cửa cụ thể."
            )
            return {
                "status": "UNKNOWN",
                "source": "opening_schedule",
                "day_code": d_code,
                "visit_date": day_d.isoformat() if day_d else None,
                "is_24h": False,
                "shifts": (),
                "prev_overnight_shifts": (),
                "reason": msg,
            }

        # Weekly structured schedule (days map).
        if isinstance(days_map, Mapping) and len(days_map) > 0:
            if day_d is not None and d_code is not None:
                prev_overnight = _extract_prev_overnight_shifts(days_map, previous_weekday_code(day_d))
                if d_code not in days_map:
                    # Do NOT fabricate missing weekdays or fall back to legacy open_time/close_time.
                    return {
                        "status": "UNKNOWN",
                        "source": "opening_schedule",
                        "day_code": d_code,
                        "visit_date": day_d.isoformat(),
                        "is_24h": False,
                        "shifts": (),
                        "prev_overnight_shifts": prev_overnight,
                        "reason": f"Chưa có dữ liệu giờ mở cửa cho {WEEKDAY_LABELS_VI[d_code]}.",
                    }
                day_info = _extract_day_entry(days_map.get(d_code), d_code)
                return {
                    "status": day_info["status"],
                    "source": "opening_schedule",
                    "day_code": d_code,
                    "visit_date": day_d.isoformat(),
                    "is_24h": day_info["is_24h"],
                    "shifts": day_info["shifts"],
                    "prev_overnight_shifts": prev_overnight,
                    "reason": day_info["reason"],
                }

            # No visit_date supplied (legacy caller): only decide if all 7 days are identical.
            if all(code in days_map for code in WEEKDAY_CODES):
                extracted = [_extract_day_entry(days_map[code], code) for code in WEEKDAY_CODES]
                signatures = {
                    (
                        e["status"],
                        e["is_24h"],
                        tuple((s["open"], s["close"], s["overnight"]) for s in e["shifts"]),
                    )
                    for e in extracted
                }
                if len(signatures) == 1:
                    first = extracted[0]
                    prev_ov = tuple(s for s in first["shifts"] if s.get("overnight") and s["close_mins"] > 0)
                    return {
                        "status": first["status"],
                        "source": "opening_schedule",
                        "day_code": None,
                        "visit_date": None,
                        "is_24h": first["is_24h"],
                        "shifts": first["shifts"],
                        "prev_overnight_shifts": prev_ov,
                        "reason": first["reason"],
                    }
            return {
                "status": "UNKNOWN",
                "source": "opening_schedule",
                "day_code": None,
                "visit_date": None,
                "is_24h": False,
                "shifts": (),
                "prev_overnight_shifts": (),
                "reason": "Lịch mở cửa thay đổi theo ngày trong tuần; cần ngày tham quan cụ thể để kiểm tra.",
            }

        # Open 24h without day map (e.g. raw "Mở cửa 24/24").
        if status == "open_24h":
            shift = {
                "open": "00:00",
                "close": "24:00",
                "open_mins": 0,
                "close_mins": 1440,
                "overnight": False,
            }
            return {
                "status": "OPEN",
                "source": "opening_schedule",
                "day_code": d_code,
                "visit_date": day_d.isoformat() if day_d else None,
                "is_24h": True,
                "shifts": (shift,),
                "prev_overnight_shifts": (),
                "reason": None,
            }

        # Daily uniform shifts (daily_single_shift / daily_multi_shift).
        if top_shifts is not None:
            parsed = _parse_shifts_list(top_shifts)
            if parsed is not None and len(parsed) > 0:
                is_24h = (
                    len(parsed) == 1
                    and parsed[0]["open_mins"] == 0
                    and parsed[0]["close_mins"] in (1439, 1440)
                )
                if is_24h:
                    parsed = ({
                        "open": "00:00",
                        "close": "24:00",
                        "open_mins": 0,
                        "close_mins": 1440,
                        "overnight": False,
                    },)
                prev_ov = tuple(s for s in parsed if s.get("overnight") and s["close_mins"] > 0)
                return {
                    "status": "OPEN",
                    "source": "opening_schedule",
                    "day_code": d_code,
                    "visit_date": day_d.isoformat() if day_d else None,
                    "is_24h": is_24h,
                    "shifts": parsed,
                    "prev_overnight_shifts": prev_ov,
                    "reason": None,
                }
            return {
                "status": "UNKNOWN",
                "source": "opening_schedule",
                "day_code": d_code,
                "visit_date": day_d.isoformat() if day_d else None,
                "is_24h": False,
                "shifts": (),
                "prev_overnight_shifts": (),
                "reason": "Dữ liệu ca mở cửa không hợp lệ.",
            }

        # If status explicitly claims weekly_variable/weekly_uniform/daily_* but is malformed, don't mask with legacy.
        if status not in _FALLBACK_ALLOWED_STATUSES:
            return {
                "status": "UNKNOWN",
                "source": "opening_schedule",
                "day_code": d_code,
                "visit_date": day_d.isoformat() if day_d else None,
                "is_24h": False,
                "shifts": (),
                "prev_overnight_shifts": (),
                "reason": "Dữ liệu lịch mở cửa chưa đầy đủ hoặc sai định dạng.",
            }

    elif schedule is not None:
        # Malformed non-dict opening_schedule (e.g. broken JSON string or int).
        return {
            "status": "UNKNOWN",
            "source": "unknown",
            "day_code": d_code,
            "visit_date": day_d.isoformat() if day_d else None,
            "is_24h": False,
            "shifts": (),
            "prev_overnight_shifts": (),
            "reason": "Dữ liệu lịch mở cửa không đúng định dạng.",
        }

    # Priority 2: Legacy open_time / close_time fallback.
    legacy = _legacy_day_info(place)
    if legacy is not None:
        return {
            **legacy,
            "day_code": d_code,
            "visit_date": day_d.isoformat() if day_d else None,
        }

    # Priority 3: UNKNOWN.
    return {
        "status": "UNKNOWN",
        "source": "unknown",
        "day_code": d_code,
        "visit_date": day_d.isoformat() if day_d else None,
        "is_24h": False,
        "shifts": (),
        "prev_overnight_shifts": (),
        "reason": "Chưa có dữ liệu giờ mở cửa đáng tin cậy.",
    }


def _open_intervals_extended(info: Mapping[str, Any]) -> list[tuple[int, int]]:
    """Build merged open intervals on the timeline [0, 2880] (current day + overnight tail)."""
    intervals: list[tuple[int, int]] = []
    for prev_shift in info.get("prev_overnight_shifts", ()):
        close_m = int(prev_shift["close_mins"])
        if close_m > 0:
            intervals.append((0, close_m))

    if info.get("status") == "OPEN":
        if info.get("is_24h"):
            intervals.append((0, 1440))
        else:
            for shift in info.get("shifts", ()):
                o_m = int(shift["open_mins"])
                c_m = int(shift["close_mins"])
                if shift.get("overnight") or c_m < o_m:
                    intervals.append((o_m, c_m + 1440))
                else:
                    intervals.append((o_m, c_m))
    return _merge_intervals(intervals)


def available_intervals_for_day(
    place: Any,
    visit_date: date | datetime | str | None = None,
) -> list[tuple[int, int]] | None:
    """Return merged open intervals within ``[0, 1440]`` for ``visit_date``.

    Returns ``[]`` if definitely CLOSED all day (including no overnight continuation),
    or ``None`` if opening hours are UNKNOWN.
    """
    info = get_day_opening_info(place, visit_date)
    if info["status"] == "UNKNOWN" and not info.get("prev_overnight_shifts"):
        return None
    raw = _open_intervals_extended(info)
    clamped = [(max(0, a), min(1440, b)) for a, b in raw if a < 1440 and b > 0]
    merged = _merge_intervals(clamped)
    if info["status"] == "UNKNOWN" and not merged:
        return None
    return merged


def evaluate_opening_hours(
    place: Any,
    start: int | str,
    end: int | str,
    *,
    visit_date: date | datetime | str | None = None,
) -> OpeningHoursEvaluation:
    """Evaluate whether ``place`` is open throughout the entire interval ``[start, end]``.

    Supports:
    - Same-day slots (``start < end`` within ``0..1440``).
    - Overnight slots (e.g. ``start="23:00", end="01:00"`` or ``start=1380, end=1500``).
    - Previous day's overnight shift continuing past midnight (e.g. ``01:00..01:30``).
    - Multi-shift schedules (rejects intervals spanning the break between two shifts).
    - Explicit closed weekdays (never falls back to legacy open/close).
    """
    start_m = parse_hhmm(start) if isinstance(start, str) else (int(start) if isinstance(start, int) and not isinstance(start, bool) else None)
    end_m = parse_hhmm(end) if isinstance(end, str) else (int(end) if isinstance(end, int) and not isinstance(end, bool) else None)
    if start_m is None or end_m is None or start_m < 0 or start_m >= 1440 or end_m < 0 or end_m > 2880:
        return OpeningHoursEvaluation(
            status="UNKNOWN",
            fits=None,
            reason="Khung giờ hoạt động không hợp lệ.",
            source="unknown",
        )
    if end_m == start_m:
        return OpeningHoursEvaluation(
            status="UNKNOWN",
            fits=None,
            reason="Khung giờ hoạt động phải có thời lượng dương.",
            source="unknown",
        )
    if end_m < start_m:
        # Overnight activity crossing midnight (e.g. 23:00 -> 01:00 becomes 1380 -> 1500).
        end_m += 1440

    info = get_day_opening_info(place, visit_date)
    day_status: OpeningState = info["status"]
    source: OpeningSource = info["source"]
    d_code = info.get("day_code")
    v_date = info.get("visit_date")
    shifts = tuple(info.get("shifts", ()))
    is_24h = bool(info.get("is_24h"))

    open_intervals = _open_intervals_extended(info)

    # First check if an explicit known open interval (including previous day's overnight tail) covers [start_m, end_m].
    for iv_start, iv_end in open_intervals:
        if iv_start <= start_m and end_m <= iv_end:
            return OpeningHoursEvaluation(
                status="OPEN",
                fits=True,
                reason=None,
                source=source,
                day_code=d_code,
                visit_date=v_date,
                day_status=day_status,
                shifts=shifts,
                is_24h=is_24h,
            )

    if day_status == "UNKNOWN":
        return OpeningHoursEvaluation(
            status="UNKNOWN",
            fits=None,
            reason=info.get("reason") or "Chưa có dữ liệu giờ mở cửa đáng tin cậy.",
            source=source,
            day_code=d_code,
            visit_date=v_date,
            day_status="UNKNOWN",
            shifts=shifts,
            is_24h=False,
        )

    place_name = str(_read(place, "name") or _read(place, "id") or "Địa điểm")
    day_label = WEEKDAY_LABELS_VI.get(d_code or "", "")

    if day_status == "CLOSED":
        day_suffix = f" vào {day_label}" if day_label else ""
        return OpeningHoursEvaluation(
            status="CLOSED",
            fits=False,
            reason=f"{place_name} đóng cửa{day_suffix}.",
            source=source,
            day_code=d_code,
            visit_date=v_date,
            day_status="CLOSED",
            shifts=(),
            is_24h=False,
        )

    # Day is OPEN on some shifts, but [start_m, end_m] falls outside or crosses a break.
    shifts_text = ", ".join(f"{s['open']}–{s['close']}" for s in shifts)
    day_prefix = f" ({day_label})" if day_label else ""
    return OpeningHoursEvaluation(
        status="CLOSED",
        fits=False,
        reason=(
            f"{place_name} không hoạt động xuyên suốt khung {format_hhmm(start_m)}–{format_hhmm(end_m % 1440 if end_m > 1440 else end_m)}"
            f"{day_prefix}; giờ mở cửa: {shifts_text}."
        ),
        source=source,
        day_code=d_code,
        visit_date=v_date,
        day_status="OPEN",
        shifts=shifts,
        is_24h=is_24h,
    )


def summarize_day_opening_hours(
    place: Any,
    visit_date: date | datetime | str | None = None,
) -> dict[str, Any]:
    """Build a concise, safe summary of a place's opening hours for API & Assistant Context."""
    info = get_day_opening_info(place, visit_date)
    status: OpeningState = info["status"]
    is_24h = bool(info.get("is_24h"))
    shifts = info.get("shifts", ())
    shift_labels = [f"{s['open']}–{s['close']}" for s in shifts]

    if status == "CLOSED":
        display = "Đóng cửa"
    elif status == "OPEN" and is_24h:
        display = "Mở cửa cả ngày"
    elif status == "OPEN" and shift_labels:
        display = ", ".join(shift_labels)
    else:
        display = "Chưa rõ giờ mở cửa"

    return {
        "status": status,
        "source": info["source"],
        "day_code": info.get("day_code"),
        "visit_date": info.get("visit_date"),
        "is_24h": is_24h,
        "shifts": shift_labels,
        "display": display,
    }


def find_open_slot_for_day(
    place: Any,
    duration_mins: int,
    windows: Sequence[tuple[int, int]],
    *,
    visit_date: date | datetime | str | None = None,
    blocked_intervals: Sequence[tuple[int, int]] = (),
) -> tuple[int, int] | None:
    """Find the earliest slot ``(start_mins, end_mins)`` of ``duration_mins`` within ``windows``.

    Returns ``None`` if the place is CLOSED or no open unblocked slot fits ``duration_mins``.
    """
    if isinstance(duration_mins, bool) or not isinstance(duration_mins, int) or duration_mins < 1:
        return None
    open_ivs = available_intervals_for_day(place, visit_date)
    if open_ivs is not None and len(open_ivs) == 0:
        return None
    effective_open = open_ivs if open_ivs is not None else [(0, 1440)]
    blocked = _merge_intervals([(int(a), int(b)) for a, b in blocked_intervals if a < b])

    for win_start, win_end in sorted(windows):
        if win_end - win_start < duration_mins:
            continue
        for o_start, o_end in effective_open:
            seg_start = max(win_start, o_start)
            seg_end = min(win_end, o_end)
            if seg_end - seg_start < duration_mins:
                continue
            # Subtract blocked intervals from [seg_start, seg_end].
            free_segments = [(seg_start, seg_end)]
            for b_start, b_end in blocked:
                next_free: list[tuple[int, int]] = []
                for f_start, f_end in free_segments:
                    if b_end <= f_start or b_start >= f_end:
                        next_free.append((f_start, f_end))
                    else:
                        if b_start > f_start:
                            next_free.append((f_start, b_start))
                        if b_end < f_end:
                            next_free.append((b_end, f_end))
                free_segments = next_free
            for f_start, f_end in free_segments:
                if f_end - f_start >= duration_mins:
                    return (f_start, f_start + duration_mins)
    return None
