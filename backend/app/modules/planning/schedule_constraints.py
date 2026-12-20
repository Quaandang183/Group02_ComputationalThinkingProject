"""Backend-owned trip schedule constraints and activity window engine (BE-02).

Computes authoritative sightseeing activity windows and transport-only days from
fixed trip events (outbound/return transport, check-in/check-out, transfers,
meetings, personal blocks) in Asia/Ho_Chi_Minh timezone.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from app.modules.planning.feasibility_checker import (
    _boundary,
    _minutes,
    activity_windows as parse_ai_activity_windows,
    window_contains,
)

LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
SCHEDULE_META_KEY = "_schedule"
SCHEDULE_META_VERSION = 1

DEFAULT_DAILY_ACTIVITY_END_MINS = 22 * 60
DEFAULT_DAILY_ACTIVITY_END_TIME = "22:00"
DEFAULT_EARLY_FINISH_END_MINS = 20 * 60 + 30
DEFAULT_LATE_NIGHT_END_MINS = 23 * 60 + 30

_CLAUSE_SPLIT_RE = re.compile(r"[\n.;,!?]+")
_CONJUNCTION_SPLIT_RE = re.compile(r"\b(?:và|va|nhưng|nhung|mà|ma|còn|con|rồi|roi|and|but)\b", re.IGNORECASE)

# Negation markers evaluated within the immediate sub-phrase before a target expression.
_NEGATION_RE = re.compile(
    r"\b(?:không|khong|chẳng|chang|tránh|tranh|đừng|dung|hạn\s*chế|han\s*che|no|not|don['’]t|do\s+not|avoid|without|never)\b",
    re.IGNORECASE,
)

# Continuation phrases after a daytime rest/hotel return ("rồi ăn tối", "sau đó đi chơi") -> temporary break, NOT end-of-day.
_CONTINUATION_AFTER_REST_RE = re.compile(
    r"\b(?:rồi|roi|sau\s*đó|sau\s*do|xong\s*rồi|xong\s*đi|tiếp\s*tục|ăn\s*tối|an\s*toi|đi\s*ăn|đi\s*chơi|tham\s*quan|then|before\s+dinner)\b",
    re.IGNORECASE,
)

# Explicit end-of-day early-finish clock patterns (12:00..21:59 ONLY; never meals/arrivals/check-in/temporary rest).
_EARLY_FINISH_CLOCK_RE = re.compile(
    r"(?:"
    r"kết\s*thúc(?:\s+(?:lịch(?:\s+trình)?|ngày|chuyến|hoạt\s*động|tham\s*quan|chơi))?\s*(?:sớm\s*)?(?:lúc|trước|vào|khoảng|từ)?|"
    r"về\s+(?:khách\s*sạn|homestay|resort|phòng|chỗ\s*ở|nhà\s*nghỉ)\s*(?:sớm\s*)?(?:lúc|trước|vào|khoảng)?|"
    r"về\s+sớm\s*(?:lúc|trước|vào|khoảng)?|"
    r"nghỉ\s+(?:sớm|tối|hết\s+ngày)\s*(?:lúc|trước|vào|khoảng|từ)?|"
    r"ngủ(?:\s+sớm)?\s*(?:lúc|trước|vào|khoảng)?|"
    r"không\s+(?:đi|chơi|hoạt\s*động|xếp\s+lịch)\s+(?:sau|quá|muộn\s+hơn)|"
    r"finish(?:\s+the\s+day)?\s*(?:by|at|before)|"
    r"wrap\s+up\s*(?:by|at|before)|"
    r"back\s+at\s+(?:the\s+)?(?:hotel|homestay|room)\s*(?:by|before)|"
    r"curfew\s*(?:at|by)?"
    r")\s*(\d{1,2})\s*(?:h|:|giờ)\s*(\d{2})?",
    re.IGNORECASE,
)

# Explicit late-finish clock patterns (22:01..24:00 ONLY, excluding arrival/transport/check-in timestamps).
_NON_ACTIVITY_TIME_PREFIX_RE = re.compile(
    r"\b(?:xe|tàu|tau|máy\s*bay|may\s*bay|chuyến|chuyen|khởi\s*hành|khoi\s*hanh|hạ\s*cánh|ha\s*canh|"
    r"nhận\s*phòng|nhan\s*phong|trả\s*phòng|tra\s*phong|check[\s\-]?in|check[\s\-]?out|tập\s*trung|tap\s*trung|"
    r"ăn\s*trưa|an\s*trua|ăn\s*sáng|an\s*sang|bữa\s*trưa|bua\s*trua)\b",
    re.IGNORECASE,
)
_LATE_FINISH_CLOCK_RE = re.compile(
    r"(?:"
    r"(?:chơi|đi\s+chơi|hoạt\s*động|lịch(?:\s+trình)?|kết\s*thúc|ở\s+ngoài|đi\s+chợ\s+đêm|chợ\s+đêm|đi\s+đêm|về\s+muộn|về\s+khuya|thức\s+khuya|stay\s+out|finish|open|activities)\s*"
    r"(?:muộn|khuya)?\s*(?:đến|tới|tận|qua|sau|lúc|until|till|past|after)|"
    r"\b(?:đến|tới|tận|sau|qua|until|till)\b"
    r")\s*(\d{1,2})\s*(?:h|:|giờ)\s*(\d{2})?",
    re.IGNORECASE,
)

# Explicit early-rest keywords (never triggered by negation like "không nghỉ sớm").
_EARLY_FINISH_KEYWORDS_RE = re.compile(
    r"\b(?:về\s+sớm|ve\s+som|nghỉ\s+sớm|nghi\s+som|ngủ\s+sớm|ngu\s+som|finish\s+early|early\s+finish|early\s+rest)\b",
    re.IGNORECASE,
)

# Explicit negation of late activities ("không về muộn", "không chơi khuya", "không đi sau 22h")
_NO_LATE_NIGHT_RE = re.compile(
    r"(?:không|khong|tránh|tranh|đừng|dung|no|not|don['’]t|avoid|never)\s+"
    r"(?:muốn\s+|thích\s+)?(?:đi\s+|chơi\s+|hoạt\s*động\s+)?(?:về\s+muộn|ve\s+muon|khuya|đi\s+đêm|di\s+dem|muộn|muon|sau\s*22|quá\s*22|late\s*night|stay\s+out\s+late)",
    re.IGNORECASE,
)

# Explicit late-finish authorization phrases ONLY (bare "chợ đêm" or "bar" does NOT authorize > 22:00).
_EXPLICIT_LATE_NIGHT_AUTH_RE = re.compile(
    r"(?:"
    r"\b(?:về\s+muộn|ve\s+muon|về\s+khuya|ve\s+khuya|chơi\s+khuya|choi\s+khuya|đi\s+chơi\s+khuya|di\s+choi\s+khuya|"
    r"hoạt\s*động\s+khuya|hoạt\s*động\s+sau\s*22|đi\s+chơi\s+sau\s*22|xếp\s+lịch\s+sau\s*22|"
    r"sau\s*22\s*(?:h|:00|giờ)|quá\s*22\s*(?:h|:00|giờ)|"
    r"stay\s+out\s+late|late[\s\-]night\s+(?:finish|activities|schedule|itinerary)|after\s*22(?::00)?)\b"
    r")",
    re.IGNORECASE,
)


def _parse_clock_match(hour_str: str, minute_str: str | None) -> int | None:
    try:
        hour = int(hour_str)
        minute = int(minute_str or "0")
    except (TypeError, ValueError):
        return None
    if hour == 24 and minute == 0:
        return 1440
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour * 60 + minute
    return None


def _is_negated_locally(prefix_before: str) -> bool:
    """Check negation only within the immediate sub-phrase after the last conjunction."""
    parts = _CONJUNCTION_SPLIT_RE.split(prefix_before)
    local_prefix = parts[-1] if parts else prefix_before
    return bool(_NEGATION_RE.search(local_prefix[-24:]))


def resolve_daily_scheduling_cutoff(
    user_notes: str | None = None,
    *,
    default_end_mins: int = DEFAULT_DAILY_ACTIVITY_END_MINS,
) -> tuple[int, str]:
    """Resolve authoritative daily activity cutoff in minutes from user notes and default 22:00 policy.

    - Ordinary sightseeing days default to 22:00 (1320 mins).
    - Only explicit end-of-day requests adjust the cutoff (never meal, arrival, check-in, temporary rest, or bare night-market notes).
    - Negations ("không đi bar", "không về muộn") stay locally scoped and early-rest preferences take conservative precedence.
    """
    notes = str(user_notes or "").strip()
    if not notes:
        return default_end_mins, "DEFAULT_22_00"

    explicit_early_clocks: list[int] = []
    explicit_late_clocks: list[int] = []
    has_early_keyword = False
    has_no_late_guard = False
    has_late_auth_keyword = False

    for raw_clause in _CLAUSE_SPLIT_RE.split(notes):
        clause = raw_clause.strip()
        if not clause:
            continue
        lowered = clause.lower()

        if _NO_LATE_NIGHT_RE.search(lowered):
            has_no_late_guard = True

        # 1) Explicit early-finish clocks (00:01..21:59) attached to explicit end-of-day verbs.
        # Respects explicit morning end-of-day times (e.g. "Kết thúc ngày lúc 07:30"); never matches meals/arrivals/check-in/temporary rest.
        for match in _EARLY_FINISH_CLOCK_RE.finditer(lowered):
            mins = _parse_clock_match(match.group(1), match.group(2))
            if mins is None:
                continue
            if 0 < mins < default_end_mins:
                matched_text = match.group(0)
                prefix_before = lowered[:match.start()]
                suffix_after = lowered[match.end():]
                if not matched_text.startswith("không") and _is_negated_locally(prefix_before):
                    continue
                # Temporary daytime break followed by evening activity ("về khách sạn 17:00 rồi ăn tối") is NOT end-of-day.
                if _CONTINUATION_AFTER_REST_RE.search(suffix_after):
                    continue
                explicit_early_clocks.append(mins)

        # 2) Explicit early-finish keyword ("nghỉ sớm", "về sớm", "ngủ sớm") unless locally negated.
        for kw_match in _EARLY_FINISH_KEYWORDS_RE.finditer(lowered):
            prefix_before = lowered[:kw_match.start()]
            if not _is_negated_locally(prefix_before):
                has_early_keyword = True

        # 3) Explicit late-finish clocks (22:01..24:00), excluding transport arrival / check-in / locally negated clauses.
        if not _NON_ACTIVITY_TIME_PREFIX_RE.search(lowered):
            for match in _LATE_FINISH_CLOCK_RE.finditer(lowered):
                prefix_before = lowered[:match.start()]
                if _is_negated_locally(prefix_before):
                    continue
                mins = _parse_clock_match(match.group(1), match.group(2))
                if mins is not None and default_end_mins < mins <= 1440:
                    explicit_late_clocks.append(mins)

        # 4) Explicit late-finish authorization phrases (never negated, never bare "chợ đêm" or "bar").
        for auth_match in _EXPLICIT_LATE_NIGHT_AUTH_RE.finditer(lowered):
            prefix_before = lowered[:auth_match.start()]
            if _is_negated_locally(prefix_before):
                has_no_late_guard = True
            else:
                has_late_auth_keyword = True

    # Deterministic, safety-first precedence:
    # Early-finish explicit clock > early-finish keyword > no-late guard (caps at 22:00) > explicit late clock > explicit late keyword > default 22:00.
    if explicit_early_clocks:
        return min(explicit_early_clocks), "USER_EARLY_FINISH"
    if has_early_keyword:
        return min(default_end_mins, DEFAULT_EARLY_FINISH_END_MINS), "USER_EARLY_FINISH"
    if has_no_late_guard:
        return default_end_mins, "DEFAULT_22_00"
    if explicit_late_clocks:
        return max(explicit_late_clocks), "USER_LATE_NIGHT"
    if has_late_auth_keyword:
        return DEFAULT_LATE_NIGHT_END_MINS, "USER_LATE_NIGHT"
    return default_end_mins, "DEFAULT_22_00"


def apply_daily_scheduling_cutoff(
    windows: Mapping[int, Sequence[tuple[int, int]]],
    *,
    cutoff_mins: int = DEFAULT_DAILY_ACTIVITY_END_MINS,
    preserve_explicit_client_windows: bool = False,
) -> dict[int, list[tuple[int, int]]]:
    """Clip free activity windows to the daily scheduling cutoff on ordinary sightseeing days.

    Preserves explicit client-supplied windows unchanged. NEVER silently restores out-of-cutoff
    intervals when clipping removes all usable intervals on a day.
    """
    if preserve_explicit_client_windows:
        return {day: [(a, b) for a, b in ranges] for day, ranges in windows.items()}
    clipped_all: dict[int, list[tuple[int, int]]] = {}
    for day, ranges in windows.items():
        clipped = [(a, min(b, cutoff_mins)) for a, b in ranges if a < b and a < min(b, cutoff_mins)]
        clipped_all[day] = clipped
    return clipped_all

FIXED_EVENT_TYPES = (
    "MEETING",
    "OUTBOUND_TRANSPORT",
    "RETURN_TRANSPORT",
    "TRANSFER",
    "LUGGAGE_DROP",
    "HOTEL_CHECKIN",
    "HOTEL_CHECKOUT",
    "PERSONAL_BLOCK",
)
FixedEventType = Literal[
    "MEETING",
    "OUTBOUND_TRANSPORT",
    "RETURN_TRANSPORT",
    "TRANSFER",
    "LUGGAGE_DROP",
    "HOTEL_CHECKIN",
    "HOTEL_CHECKOUT",
    "PERSONAL_BLOCK",
]
DayType = Literal["TRANSPORT_ONLY", "MIXED", "SIGHTSEEING"]


def format_clock(minutes: int) -> str:
    """Format start minutes [0, 1439] as HH:MM; never allows 24:00 as a start."""
    if not 0 <= minutes < 1440:
        raise ValueError("Giờ bắt đầu phải nằm trong khoảng 00:00 đến 23:59.")
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def format_end_clock(minutes: int) -> str:
    """Format end minutes [1, 1440] as HH:MM or 24:00."""
    if minutes == 1440:
        return "24:00"
    if not 0 < minutes < 1440:
        raise ValueError("Giờ kết thúc phải nằm trong khoảng 00:01 đến 24:00.")
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _parse_aware_local_dt(value: Any, field_name: str) -> datetime:
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError(f"{field_name} không được để trống.")
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"{field_name} không đúng định dạng ISO-8601.") from exc
    elif isinstance(value, datetime):
        dt = value
    else:
        raise ValueError(f"{field_name} phải là thời gian hợp lệ.")
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{field_name} phải có múi giờ rõ ràng (ví dụ +07:00).")
    return dt.astimezone(LOCAL_TZ)


def _clean_buffer(value: Any, field_name: str) -> int:
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 240:
        raise ValueError(f"{field_name} phải là số nguyên từ 0 đến 240 phút.")
    return value


def _merge_intervals(intervals: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """Merge overlapping or adjacent half-open [start, end) integer intervals."""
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


def _subtract_intervals(
    base: Sequence[tuple[int, int]],
    blocked: Sequence[tuple[int, int]],
) -> list[tuple[int, int]]:
    """Subtract blocked half-open [start, end) intervals from base intervals."""
    merged_blocked = _merge_intervals(blocked)
    if not merged_blocked:
        return [(a, b) for a, b in base if a < b]
    free = [(a, b) for a, b in base if a < b]
    for b_start, b_end in merged_blocked:
        updated: list[tuple[int, int]] = []
        for f_start, f_end in free:
            if b_end <= f_start or b_start >= f_end:
                updated.append((f_start, f_end))
            else:
                if f_start < b_start:
                    updated.append((f_start, b_start))
                if b_end < f_end:
                    updated.append((b_end, f_end))
        free = updated
        if not free:
            break
    return free


@dataclass(frozen=True)
class NormalizedFixedEvent:
    """Validated, timezone-normalized fixed trip event in Asia/Ho_Chi_Minh."""

    event_id: str
    event_type: FixedEventType
    title: str
    start_at: datetime
    end_at: datetime
    location_name: str | None = None
    notes: str = ""
    buffer_before_mins: int = 0
    buffer_after_mins: int = 0
    latitude: float | None = None
    longitude: float | None = None
    start_latitude: float | None = None
    start_longitude: float | None = None
    end_latitude: float | None = None
    end_longitude: float | None = None

    def to_storage_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "event_id": self.event_id,
            "event_type": self.event_type,
            "title": self.title,
            "start_at": self.start_at.astimezone(LOCAL_TZ).isoformat(),
            "end_at": self.end_at.astimezone(LOCAL_TZ).isoformat(),
            "location_name": self.location_name,
            "notes": self.notes,
            "buffer_before_mins": self.buffer_before_mins,
            "buffer_after_mins": self.buffer_after_mins,
        }
        if self.latitude is not None and self.longitude is not None:
            out["latitude"] = self.latitude
            out["longitude"] = self.longitude
        if self.start_latitude is not None and self.start_longitude is not None:
            out["start_latitude"] = self.start_latitude
            out["start_longitude"] = self.start_longitude
        if self.end_latitude is not None and self.end_longitude is not None:
            out["end_latitude"] = self.end_latitude
            out["end_longitude"] = self.end_longitude
        return out


@dataclass(frozen=True)
class ResolvedSchedule:
    """Authoritative Backend schedule computed for a trip date range."""

    start_date: date
    end_date: date
    days_count: int
    origin_city: str | None
    has_constraints: bool
    fixed_events: tuple[NormalizedFixedEvent, ...]
    explicit_transport_only_days: tuple[int, ...]
    transport_only_days: tuple[int, ...]
    windows_by_day: dict[int, list[tuple[int, int]]]
    day_segments: dict[int, list[dict[str, Any]]]
    destination_arrival_at: datetime | None
    return_departure_at: datetime | None
    client_activity_windows: tuple[dict[str, Any], ...] | None

    @property
    def active_days(self) -> tuple[int, ...]:
        transport = set(self.transport_only_days)
        return tuple(day for day in range(1, self.days_count + 1) if day not in transport)

    @property
    def is_all_transport_only(self) -> bool:
        return self.has_constraints and len(self.transport_only_days) == self.days_count

    def day_type(self, day_number: int) -> DayType:
        if day_number in self.transport_only_days:
            return "TRANSPORT_ONLY"
        if self.day_segments.get(day_number):
            return "MIXED"
        return "SIGHTSEEING"

    def day_fixed_events(self, day_number: int) -> list[dict[str, Any]]:
        return [dict(seg) for seg in self.day_segments.get(day_number, ())]

    def day_activity_windows(self, day_number: int) -> list[dict[str, str]]:
        return [
            {"start_time": format_clock(low), "end_time": format_end_clock(high)}
            for low, high in self.windows_by_day.get(day_number, ())
        ]

    def flat_activity_windows(self) -> list[dict[str, Any]] | None:
        """Return Backend activity_windows list compatible with feasibility_checker."""
        if not self.has_constraints:
            return None
        out: list[dict[str, Any]] = []
        for day_number in range(1, self.days_count + 1):
            for low, high in self.windows_by_day.get(day_number, ()):
                out.append({
                    "day_number": day_number,
                    "start_time": format_clock(low),
                    "end_time": format_end_clock(high),
                })
        return out

    def single_day_activity_windows(self, day_number: int) -> list[dict[str, Any]] | None:
        """Map one real trip day's windows to day_number=1 for single-day feasibility checks."""
        if not self.has_constraints:
            return None
        return [
            {
                "day_number": 1,
                "start_time": format_clock(low),
                "end_time": format_end_clock(high),
            }
            for low, high in self.windows_by_day.get(day_number, ())
        ]

    def serialized_fixed_events(self) -> list[dict[str, Any]]:
        return [ev.to_storage_dict() for ev in self.fixed_events]

    def to_storage_meta(self) -> dict[str, Any]:
        return {
            "version": SCHEDULE_META_VERSION,
            "origin_city": self.origin_city,
            "transport_only_days": list(self.transport_only_days),
            "explicit_transport_only_days": list(self.explicit_transport_only_days),
            "fixed_events": self.serialized_fixed_events(),
            "client_activity_windows": (
                [dict(w) for w in self.client_activity_windows]
                if self.client_activity_windows is not None
                else None
            ),
        }

    def fingerprint(self) -> str:
        """Stable content digest used to detect concurrent schedule modifications."""
        canonical = json.dumps(self.to_storage_meta(), sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def normalize_fixed_events(
    raw_events: Sequence[Any] | None,
    start_date: date,
    end_date: date,
) -> tuple[NormalizedFixedEvent, ...]:
    """Validate and normalize fixed events into Asia/Ho_Chi_Minh without fabricating data."""
    if not raw_events:
        return ()
    if not isinstance(raw_events, (list, tuple)):
        raise ValueError("fixed_events phải là danh sách.")
    if len(raw_events) > 100:
        raise ValueError("Số lượng sự kiện cố định vượt quá giới hạn 100.")

    trip_start = datetime.combine(start_date, time.min, tzinfo=LOCAL_TZ)
    trip_end = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=LOCAL_TZ)

    normalized: list[NormalizedFixedEvent] = []
    seen_ids: set[str] = set()
    for raw in raw_events:
        item = raw.model_dump() if hasattr(raw, "model_dump") else raw
        if not isinstance(item, Mapping):
            raise ValueError("Mỗi sự kiện cố định phải là một đối tượng hợp lệ.")
        event_id = str(item.get("event_id") or "").strip()
        if not event_id or len(event_id) > 64:
            raise ValueError("event_id của sự kiện cố định không hợp lệ.")
        if event_id in seen_ids:
            raise ValueError(f"Trùng event_id '{event_id}' trong danh sách sự kiện cố định.")
        seen_ids.add(event_id)

        event_type = item.get("event_type")
        if event_type not in FIXED_EVENT_TYPES:
            raise ValueError(f"Loại sự kiện cố định không được hỗ trợ: {event_type}.")

        title = str(item.get("title") or "").strip()
        if not title or len(title) > 255:
            raise ValueError(f"Tiêu đề của sự kiện '{event_id}' không hợp lệ.")

        start_at = _parse_aware_local_dt(item.get("start_at"), f"start_at ({event_id})")
        end_at = _parse_aware_local_dt(item.get("end_at"), f"end_at ({event_id})")
        if start_at >= end_at:
            raise ValueError(f"Sự kiện '{event_id}' phải có start_at nhỏ hơn end_at.")
        if start_at < trip_start or end_at > trip_end:
            raise ValueError(
                f"Sự kiện '{event_id}' nằm ngoài khoảng thời gian chuyến đi "
                f"({start_date.isoformat()} đến {end_date.isoformat()} theo giờ Việt Nam)."
            )

        loc_raw = item.get("location_name")
        location_name = str(loc_raw).strip() if loc_raw is not None and str(loc_raw).strip() else None
        notes = str(item.get("notes") or "").strip()
        buf_before = _clean_buffer(item.get("buffer_before_mins", 0), f"buffer_before_mins ({event_id})")
        buf_after = _clean_buffer(item.get("buffer_after_mins", 0), f"buffer_after_mins ({event_id})")

        def _valid_pair(la_raw: Any, lo_raw: Any) -> tuple[float | None, float | None]:
            if la_raw is None or lo_raw is None or isinstance(la_raw, bool) or isinstance(lo_raw, bool):
                return None, None
            try:
                la, lo = float(la_raw), float(lo_raw)
            except (TypeError, ValueError):
                return None, None
            if not (math.isfinite(la) and math.isfinite(lo) and -90.0 <= la <= 90.0 and -180.0 <= lo <= 180.0):
                return None, None
            if la == 0.0 and lo == 0.0:
                return None, None
            return la, lo

        ev_lat, ev_lng = _valid_pair(item.get("latitude"), item.get("longitude"))
        s_lat, s_lng = _valid_pair(item.get("start_latitude"), item.get("start_longitude"))
        e_lat, e_lng = _valid_pair(item.get("end_latitude"), item.get("end_longitude"))

        normalized.append(
            NormalizedFixedEvent(
                event_id=event_id,
                event_type=event_type,
                title=title,
                start_at=start_at,
                end_at=end_at,
                location_name=location_name,
                notes=notes,
                buffer_before_mins=buf_before,
                buffer_after_mins=buf_after,
                latitude=ev_lat,
                longitude=ev_lng,
                start_latitude=s_lat,
                start_longitude=s_lng,
                end_latitude=e_lat,
                end_longitude=e_lng,
            )
        )

    normalized.sort(key=lambda e: (e.start_at, e.end_at, e.event_id))
    # Reject overlapping occupied intervals using half-open [start, end) semantics.
    for prev, curr in zip(normalized, normalized[1:]):
        if prev.end_at > curr.start_at:
            prev_label = prev.title if prev.event_id.startswith("logi:") else prev.event_id
            curr_label = curr.title if curr.event_id.startswith("logi:") else curr.event_id
            raise ValueError(
                f"Lịch trình bị chồng lấn thời gian giữa '{prev_label}' và '{curr_label}'. "
                "Vui lòng điều chỉnh giờ di chuyển hoặc giờ nhận/trả phòng."
            )
    return tuple(normalized)


def split_event_by_day(
    event: NormalizedFixedEvent,
    start_date: date,
    days_count: int,
) -> list[dict[str, Any]]:
    """Split a fixed event (including overnight spans) into [start, end) daily segments."""
    segments: list[dict[str, Any]] = []
    start_local = event.start_at.astimezone(LOCAL_TZ)
    end_local = event.end_at.astimezone(LOCAL_TZ)
    last_instant = end_local - timedelta(microseconds=1)
    spans_overnight = start_local.date() != last_instant.date()

    for day_number in range(1, days_count + 1):
        day_date = start_date + timedelta(days=day_number - 1)
        day_start = datetime.combine(day_date, time.min, tzinfo=LOCAL_TZ)
        day_end = day_start + timedelta(days=1)
        seg_start = max(start_local, day_start)
        seg_end = min(end_local, day_end)
        if seg_start >= seg_end:
            continue
        start_mins = int((seg_start - day_start).total_seconds() // 60)
        end_mins = min(1440, math.ceil((seg_end - day_start).total_seconds() / 60))
        if start_mins >= end_mins:
            continue
        segments.append({
            "event_id": event.event_id,
            "event_type": event.event_type,
            "title": event.title,
            "day_number": day_number,
            "date": day_date.isoformat(),
            "start_time": format_clock(start_mins),
            "end_time": format_end_clock(end_mins),
            "start_at": start_local.isoformat(),
            "end_at": end_local.isoformat(),
            "spans_overnight": spans_overnight,
            "is_continuation": seg_start > start_local,
            "continues_next_day": seg_end < end_local,
            "location_name": event.location_name,
            "notes": event.notes,
        })
    return segments


def _normalize_transport_only_days(
    raw: Sequence[Any] | None,
    days_count: int,
) -> tuple[int, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple, set)):
        raise ValueError("transport_only_days phải là danh sách số ngày.")
    out: list[int] = []
    seen: set[int] = set()
    for value in raw:
        if type(value) is not int or not 1 <= value <= days_count:
            raise ValueError(f"Ngày chỉ di chuyển không hợp lệ: {value}. Phải nằm từ 1 đến {days_count}.")
        if value in seen:
            raise ValueError(f"Ngày chỉ di chuyển bị trùng: {value}.")
        seen.add(value)
        out.append(value)
    return tuple(sorted(out))


def _dt_to_day_blocks(
    interval_start: datetime,
    interval_end: datetime,
    start_date: date,
    days_count: int,
) -> dict[int, list[tuple[int, int]]]:
    """Project an aware [start, end) datetime interval into per-day minute ranges."""
    blocks: dict[int, list[tuple[int, int]]] = {}
    if interval_start >= interval_end:
        return blocks
    for day_number in range(1, days_count + 1):
        day_date = start_date + timedelta(days=day_number - 1)
        day_start = datetime.combine(day_date, time.min, tzinfo=LOCAL_TZ)
        day_end = day_start + timedelta(days=1)
        seg_start = max(interval_start, day_start)
        seg_end = min(interval_end, day_end)
        if seg_start >= seg_end:
            continue
        low = int((seg_start - day_start).total_seconds() // 60)
        high = min(1440, math.ceil((seg_end - day_start).total_seconds() / 60))
        if low < high:
            blocks.setdefault(day_number, []).append((low, high))
    return blocks


def resolve_trip_schedule(
    *,
    start_date: date,
    end_date: date,
    origin_city: str | None = None,
    fixed_events: Sequence[Any] | None = None,
    transport_only_days: Sequence[Any] | None = None,
    client_activity_windows: Sequence[Any] | None = None,
) -> ResolvedSchedule:
    """Compute authoritative Backend activity windows and transport-only days."""
    days_count = (end_date - start_date).days + 1
    if not 1 <= days_count <= 30:
        raise ValueError("Chuyến đi phải từ 1 đến 30 ngày.")

    clean_origin = str(origin_city).strip() if origin_city is not None and str(origin_city).strip() else None
    normalized_events = normalize_fixed_events(fixed_events, start_date, end_date)
    explicit_transport = _normalize_transport_only_days(transport_only_days, days_count)

    # Validate outbound arrival <= return departure (if both present).
    trip_start = datetime.combine(start_date, time.min, tzinfo=LOCAL_TZ)
    trip_end = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=LOCAL_TZ)

    outbound = [e for e in normalized_events if e.event_type == "OUTBOUND_TRANSPORT"]
    returning = [e for e in normalized_events if e.event_type == "RETURN_TRANSPORT"]

    destination_arrival_at: datetime | None = None
    if outbound:
        destination_arrival_at = max(
            min(trip_end, e.end_at + timedelta(minutes=e.buffer_after_mins)) for e in outbound
        )
    return_departure_at: datetime | None = None
    if returning:
        return_departure_at = min(
            max(trip_start, e.start_at - timedelta(minutes=e.buffer_before_mins)) for e in returning
        )
    if (
        destination_arrival_at is not None
        and return_departure_at is not None
        and destination_arrival_at > return_departure_at
    ):
        raise ValueError("Chuyến trở về không thể bắt đầu trước khi kết thúc chặng đi.")

    # Project fixed events into daily display segments.
    day_segments: dict[int, list[dict[str, Any]]] = {d: [] for d in range(1, days_count + 1)}
    for ev in normalized_events:
        for seg in split_event_by_day(ev, start_date, days_count):
            day_segments[seg["day_number"]].append(seg)

    has_constraints = bool(
        normalized_events or explicit_transport or client_activity_windows is not None
    )

    if not has_constraints:
        return ResolvedSchedule(
            start_date=start_date,
            end_date=end_date,
            days_count=days_count,
            origin_city=clean_origin,
            has_constraints=False,
            fixed_events=(),
            explicit_transport_only_days=(),
            transport_only_days=(),
            windows_by_day={d: [(0, 1440)] for d in range(1, days_count + 1)},
            day_segments=day_segments,
            destination_arrival_at=None,
            return_departure_at=None,
            client_activity_windows=None,
        )

    # Build authoritative blocked intervals per day in [0, 1440).
    blocked_by_day: dict[int, list[tuple[int, int]]] = {d: [] for d in range(1, days_count + 1)}

    # 1. Explicit transport-only days block the whole day.
    for day_num in explicit_transport:
        blocked_by_day[day_num].append((0, 1440))

    # 2. Cannot sightsee at destination before outbound transport finishes.
    if destination_arrival_at is not None:
        for day_num, ranges in _dt_to_day_blocks(trip_start, destination_arrival_at, start_date, days_count).items():
            blocked_by_day[day_num].extend(ranges)

    # 3. Cannot sightsee after return transport starts.
    if return_departure_at is not None:
        for day_num, ranges in _dt_to_day_blocks(return_departure_at, trip_end, start_date, days_count).items():
            blocked_by_day[day_num].extend(ranges)

    # 4. Every fixed event (with its explicit configured buffer applied once) blocks sightseeing.
    for ev in normalized_events:
        occ_start = max(trip_start, ev.start_at - timedelta(minutes=ev.buffer_before_mins))
        occ_end = min(trip_end, ev.end_at + timedelta(minutes=ev.buffer_after_mins))
        for day_num, ranges in _dt_to_day_blocks(occ_start, occ_end, start_date, days_count).items():
            blocked_by_day[day_num].extend(ranges)

    backend_windows: dict[int, list[tuple[int, int]]] = {}
    for day_num in range(1, days_count + 1):
        backend_windows[day_num] = _subtract_intervals([(0, 1440)], blocked_by_day[day_num])

    # Days with zero free time due to fixed events or explicit transport_only_days.
    derived_transport_only = tuple(
        day_num for day_num in range(1, days_count + 1) if not backend_windows[day_num]
    )
    derived_transport_set = set(derived_transport_only)

    # Validate optional client-supplied activity_windows against Backend limits.
    normalized_client_windows: tuple[dict[str, Any], ...] | None = None
    final_windows = backend_windows
    if client_activity_windows is not None:
        raw_list = [
            w.model_dump() if hasattr(w, "model_dump") else dict(w) if isinstance(w, Mapping) else w
            for w in client_activity_windows
        ]
        try:
            parsed_client = parse_ai_activity_windows(raw_list, days_count)
        except ValueError as exc:
            raise ValueError(f"Khung giờ hoạt động không hợp lệ: {exc}") from exc
        assert parsed_client is not None

        # Client must NOT specify windows on a transport-only day.
        for day_num in parsed_client:
            if day_num in derived_transport_set:
                raise ValueError(
                    f"Ngày {day_num} là ngày chỉ di chuyển, không thể cấu hình khung giờ tham quan."
                )

        # Client must NOT omit windows for an active sightseeing day (never infer transport-only from missing input).
        active_days = set(range(1, days_count + 1)) - derived_transport_set
        missing_days = sorted(active_days - set(parsed_client.keys()))
        if missing_days:
            raise ValueError(
                f"Thiếu khung giờ hoạt động cho ngày tham quan: {', '.join(str(d) for d in missing_days)}."
            )

        # Client must NOT expand windows beyond Backend's fixed-event free windows.
        checked_windows: dict[int, list[tuple[int, int]]] = {d: [] for d in range(1, days_count + 1)}
        canonical_client: list[dict[str, Any]] = []
        for day_num in sorted(active_days):
            allowed_ranges = backend_windows[day_num]
            for c_start, c_end in parsed_client[day_num]:
                if not any(low <= c_start < c_end <= high for low, high in allowed_ranges):
                    raise ValueError(
                        f"Ngày {day_num}: khung giờ {format_clock(c_start)}-{format_end_clock(c_end)} "
                        "vượt quá giới hạn lịch cố định của chuyến đi."
                    )
                checked_windows[day_num].append((c_start, c_end))
                canonical_client.append({
                    "day_number": day_num,
                    "start_time": format_clock(c_start),
                    "end_time": format_end_clock(c_end),
                })
        final_windows = checked_windows
        normalized_client_windows = tuple(canonical_client)

    return ResolvedSchedule(
        start_date=start_date,
        end_date=end_date,
        days_count=days_count,
        origin_city=clean_origin,
        has_constraints=True,
        fixed_events=normalized_events,
        explicit_transport_only_days=explicit_transport,
        transport_only_days=derived_transport_only,
        windows_by_day=final_windows,
        day_segments=day_segments,
        destination_arrival_at=destination_arrival_at,
        return_departure_at=return_departure_at,
        client_activity_windows=normalized_client_windows,
    )


def resolve_schedule_from_meta(
    meta: Mapping[str, Any] | None,
    *,
    start_date: date,
    end_date: date,
) -> ResolvedSchedule:
    """Reconstruct authoritative schedule from persisted trip metadata (backwards-compatible)."""
    raw = (meta or {}).get(SCHEDULE_META_KEY)
    if not isinstance(raw, Mapping):
        return resolve_trip_schedule(start_date=start_date, end_date=end_date)
    explicit = raw.get("explicit_transport_only_days")
    if explicit is None:
        explicit = raw.get("transport_only_days")
    return resolve_trip_schedule(
        start_date=start_date,
        end_date=end_date,
        origin_city=raw.get("origin_city"),
        fixed_events=raw.get("fixed_events"),
        transport_only_days=explicit if explicit else None,
        client_activity_windows=raw.get("client_activity_windows"),
    )


def validate_stop_within_schedule(
    schedule: ResolvedSchedule,
    day_number: int,
    start_time: str,
    end_time: str,
    *,
    place_label: str = "Hoạt động",
    user_notes: str | None = None,
    enforce_daily_cutoff: bool = False,
) -> str | None:
    """Return a Vietnamese conflict description if a stop violates the trip schedule, else None."""
    if not schedule.has_constraints and not enforce_daily_cutoff:
        return None
    if not 1 <= day_number <= schedule.days_count:
        return f"Ngày {day_number} nằm ngoài phạm vi chuyến đi."
    day_date = schedule.start_date + timedelta(days=day_number - 1)
    prefix = f"Ngày {day_date:%d/%m/%Y}"
    if day_number in schedule.transport_only_days:
        return f"{prefix}: là ngày chỉ di chuyển, không thể xếp {place_label}."
    try:
        start_m = _minutes(start_time)
        end_m = _minutes(end_time)
    except ValueError:
        return f"{prefix}: giờ của {place_label} không hợp lệ."
    if start_m >= end_m:
        return f"{prefix}: giờ kết thúc của {place_label} phải sau giờ bắt đầu."
    raw_windows = schedule.windows_by_day.get(day_number, ()) if schedule.has_constraints else ((0, 1440),)
    if enforce_daily_cutoff and schedule.client_activity_windows is None:
        cutoff_mins, _ = resolve_daily_scheduling_cutoff(user_notes)
        windows = tuple(
            apply_daily_scheduling_cutoff(
                {day_number: raw_windows},
                cutoff_mins=cutoff_mins,
                preserve_explicit_client_windows=False,
            ).get(day_number, ())
        )
    else:
        cutoff_mins = None
        windows = raw_windows
    if window_contains(windows, start_time, end_time):
        return None

    # Provide specific diagnostic reason based on fixed events / arrival / return / daily cutoff.
    if cutoff_mins is not None and end_m > cutoff_mins:
        return f"{prefix}: {place_label} vượt quá giờ kết thúc hoạt động trong ngày ({format_end_clock(cutoff_mins)})."
    day_start = datetime.combine(day_date, time.min, tzinfo=LOCAL_TZ)
    stop_start_dt = day_start + timedelta(minutes=start_m)
    stop_end_dt = day_start + timedelta(minutes=end_m)
    if schedule.destination_arrival_at is not None and stop_start_dt < schedule.destination_arrival_at:
        return f"{prefix}: {place_label} diễn ra trước khi đến điểm du lịch."
    if schedule.return_departure_at is not None and stop_end_dt > schedule.return_departure_at:
        return f"{prefix}: {place_label} vượt quá giờ bắt đầu chặng trở về."
    for seg in schedule.day_segments.get(day_number, ()):
        seg_s = _minutes(seg["start_time"])
        seg_e = _boundary(seg["end_time"])
        if start_m < seg_e and end_m > seg_s:
            return f"{prefix}: {place_label} trùng với lịch cố định '{seg['title']}'."
    return f"{prefix}: {place_label} nằm ngoài hoặc bắc qua nhiều khung giờ hoạt động cho phép."


def validate_plan_against_schedule(
    days: Sequence[Sequence[Mapping[str, Any]]],
    schedule: ResolvedSchedule,
    *,
    user_notes: str | None = None,
    enforce_daily_cutoff: bool = False,
) -> list[str]:
    """Validate an itinerary day-by-day against Backend schedule constraints."""
    if not schedule.has_constraints and not enforce_daily_cutoff:
        return []
    issues: list[str] = []
    if len(days) != schedule.days_count:
        issues.append(f"Số ngày lịch trình ({len(days)}) không khớp chuyến đi ({schedule.days_count} ngày).")
        return issues

    transport = set(schedule.transport_only_days)
    cutoff_empty_days: set[int] = set()
    if enforce_daily_cutoff and schedule.client_activity_windows is None:
        cutoff_mins, _ = resolve_daily_scheduling_cutoff(user_notes)
        clipped_map = apply_daily_scheduling_cutoff(
            schedule.windows_by_day if schedule.has_constraints else {d: [(0, 1440)] for d in range(1, schedule.days_count + 1)},
            cutoff_mins=cutoff_mins,
            preserve_explicit_client_windows=False,
        )
        cutoff_empty_days = {d for d, r in clipped_map.items() if not r and d not in transport}

    for day_number, stops in enumerate(days, 1):
        day_date = schedule.start_date + timedelta(days=day_number - 1)
        prefix = f"Ngày {day_date:%d/%m/%Y}"
        if day_number in transport:
            if stops:
                issues.append(f"{prefix}: là ngày chỉ di chuyển, không được xếp điểm tham quan.")
            continue
        if day_number in cutoff_empty_days:
            if stops:
                for stop in stops:
                    err = validate_stop_within_schedule(
                        schedule,
                        day_number,
                        str(stop.get("start_time") or ""),
                        str(stop.get("end_time") or ""),
                        place_label=str(stop.get("place_id") or "Hoạt động"),
                        user_notes=user_notes,
                        enforce_daily_cutoff=enforce_daily_cutoff,
                    )
                    if err:
                        issues.append(err)
            continue
        if not stops and schedule.has_constraints:
            issues.append(f"{prefix}: ngày tham quan cần ít nhất một hoạt động.")
            continue
        for stop in stops:
            err = validate_stop_within_schedule(
                schedule,
                day_number,
                str(stop.get("start_time") or ""),
                str(stop.get("end_time") or ""),
                place_label=str(stop.get("place_id") or "Hoạt động"),
                user_notes=user_notes,
                enforce_daily_cutoff=enforce_daily_cutoff,
            )
            if err:
                issues.append(err)
    return list(dict.fromkeys(issues))


def is_day_transport_only(schedule: ResolvedSchedule, day_number: int) -> bool:
    return day_number in schedule.transport_only_days


def schedule_context_for_ai(schedule: ResolvedSchedule) -> dict[str, Any]:
    """Return the trusted Backend schedule fields to include in the AI planning context."""
    if not schedule.has_constraints:
        return {}
    return {
        "origin_city": schedule.origin_city,
        "transport_only_days": list(schedule.transport_only_days),
        "activity_windows": schedule.flat_activity_windows(),
        "fixed_events": schedule.serialized_fixed_events(),
        "has_explicit_client_activity_windows": schedule.client_activity_windows is not None,
    }


def check_schedule_change_conflicts(
    existing_rows: Sequence[Any],
    protected_ids: Collection[str],
    new_schedule: ResolvedSchedule,
) -> list[str]:
    """Ensure a schedule update does not invalidate already checked-in or expense-linked stops."""
    if not new_schedule.has_constraints:
        return []
    protected = set(protected_ids)
    conflicts: list[str] = []
    for row in existing_rows:
        rid = getattr(row, "id", None)
        if rid not in protected:
            continue
        err = validate_stop_within_schedule(
            new_schedule,
            int(getattr(row, "day_number", 0)),
            str(getattr(row, "start_time", "") or ""),
            str(getattr(row, "end_time", "") or ""),
            place_label=f"điểm đã bảo vệ ({getattr(row, 'place_id', rid)})",
        )
        if err:
            conflicts.append(err)
    return list(dict.fromkeys(conflicts))
