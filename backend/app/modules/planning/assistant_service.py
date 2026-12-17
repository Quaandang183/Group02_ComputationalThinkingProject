"""Read a fresh, authorized trip snapshot and answer without modifying the trip."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Awaitable, Callable, Mapping
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel

Snapshot = Mapping[str, Any]
LoadSnapshot = Callable[[str, str], Awaitable[Snapshot | None]]
_LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


class AssistantProposal(BaseModel):
    """Opaque reference to an existing verified Smart Notice."""

    trip_id: str
    notice_id: str
    item_id: str
    replacement_place_id: str
    requires_confirmation: bool = True


class AssistantAnswer(BaseModel):
    """Internal response for the Backend adapter, without changing the public API."""

    answer: str
    proposals: list[AssistantProposal]
    reminders: list[str]


def _rows(snapshot: Snapshot, key: str, trip_id: str) -> list[Snapshot]:
    """Read only records belonging to the already-authorized trip snapshot."""
    rows = snapshot.get(key)
    return [
        row for row in rows if isinstance(row, Mapping) and row.get("trip_id", trip_id) == trip_id
    ] if isinstance(rows, (list, tuple)) else []


def _normalize(question: str) -> str:
    """Match Vietnamese intents even when the question is typed without accents."""
    return re.sub(r"[^a-z0-9]+", " ", "".join(
        letter for letter in unicodedata.normalize("NFD", question.lower().replace("đ", "d"))
        if not unicodedata.combining(letter)
    )).strip()


def _label(row: Snapshot, *keys: str) -> str:
    """Read a display label without fabricating a missing value."""
    return next((str(row[key]) for key in keys if row.get(key)), "Chưa có tên")


def _has(text: str, *phrases: str) -> bool:
    """Match whole words or phrases in an already normalized question."""
    return any(f" {phrase} " in f" {text} " for phrase in phrases)


_BOOKING_ALIASES = {
    "flight": ("may bay", "chuyen bay", "flight", "air"),
    "bus": ("ve xe", "xe khach", "xe giuong nam", "nha xe", "bus", "coach"),
    "train": ("ve tau", "tau hoa", "train", "rail"),
    "lodging": ("phong", "khach san", "luu tru", "hotel", "lodging", "room", "accommodation",
                "homestay", "resort", "villa", "hostel", "bungalow", "cho o"),
    "private_car": ("private car", "xe rieng", "o to", "xe hoi"),
    "motorbike": ("motorbike", "xe may"),
    "other": ("other", "phuong tien khac"),
    "undecided": ("undecided", "chua chon phuong tien"),
}
_BOOKING_NAMES = {"flight": "vé máy bay", "bus": "vé xe", "train": "vé tàu", "lodging": "phòng lưu trú",
                  "private_car": "xe riêng", "motorbike": "xe máy", "other": "phương tiện khác",
                  "undecided": "phương tiện chưa chọn"}
_BOOKING_STATUSES = {
    "confirmed": "đã xác nhận", "pending": "đang chờ xác nhận",
    "cancelled": "đã hủy", "canceled": "đã hủy", "not_booked": "chưa đặt",
    "not_required": "không cần đặt", "unknown": "chưa có thông tin",
}
_WRITE = (
    "tu dong", "hay dat", "hay mua", "hay doi", "hay sua", "dat ve giup", "dat phong giup",
    "huy phong di", "xoa chuyen di", "doi lich ngay", "danh dau tat ca checklist",
    "thanh toan giup", "check in giup",
)


def _booking_kinds(text: str) -> tuple[str, ...]:
    """Return all explicit booking categories mentioned in the question."""
    kinds = tuple(kind for kind, aliases in _BOOKING_ALIASES.items() if _has(text, *aliases))
    if any(kind in kinds for kind in ("train", "flight", "private_car", "motorbike")):
        bus_aliases = tuple(alias for alias in _BOOKING_ALIASES["bus"] if alias != "ve xe")
        if not _has(text, *bus_aliases) and not _has(text, "ve xe va", "va ve xe"):
            return tuple(kind for kind in kinds if kind != "bus")
    return kinds


def _intent(question: str, kinds: tuple[str, ...]) -> str:
    """Separate booking status, stored logistics, and requests that need outside data."""
    text = _normalize(question)
    accented = unicodedata.normalize("NFC", question.casefold())
    if _has(text, *_WRITE):
        return "write_request"
    booking_object = bool(kinds) or _has(text, "ve", "booking", "dat cho")
    if (re.search(r"\bmưa\b", accented) or _has(text, "thoi tiet")
            or (_has(text, "mua khong") and not booking_object)
            or (_has(text, "co mua") and not _has(text, "mua ve", "mua phong", "mua cho"))):
        return "weather"
    if _has(text, "con bao nhieu tien", "con lai bao nhieu", "ngan sach", "da tieu", "chi thuc te"):
        return "budget"
    if _has(text, "gia ve", "gia phong", "bao nhieu tien", "con cho", "phong trong"):
        return "external_info"
    if _has(text, "tap trung", "diem hen", "hen o dau"):
        return "meeting"
    if _has(text, "gio xe", "lich xe", "gio bay", "gio tau", "xe chay", "tau chay", "khoi hanh",
            "cat canh", "ha canh", "gio den", "den noi", "den may gio", "lich chuyen bay"):
        return "transport"
    if booking_object and (
            _has(text, "dat", "mua", "booking", "xac nhan", "huy")
            or kinds and _has(text, "chua")):
        return "booking"
    if "lodging" in kinds and _has(text, "o", "dia chi", "nhan phong", "tra phong", "check in", "check out"):
        return "accommodation"
    if _has(text, "check in", "checkin"):
        return "checkin"
    if _has(text, "can thieu", "con thieu", "checklist", "chuan bi"):
        return "checklist"
    if _has(text, "ket xe", "tre", "canh bao", "thong bao", "doi lich", "de xuat"):
        return "notice"
    if _has(text, "hom nay", "di dau", "lich trinh"):
        return "itinerary"
    if _has(text, "may gio"):
        return "external_info"
    return "unknown"


def _booking_status(value: Any) -> str:
    """Keep never booked, not required, and unknown distinct."""
    return _BOOKING_STATUSES.get(str(value).strip().lower(), "chưa có thông tin")


def _booking_answer(snapshot: Snapshot, trip_id: str, kinds: tuple[str, ...]) -> str:
    """Summarize each requested booking category and clarify a vague ticket query."""
    groups: dict[str | None, list[str]] = {}
    for row in _rows(snapshot, "bookings", trip_id):
        label = _label(row, "label", "name")
        declared = row.get("kind") or row.get("type") or row.get("booking_type")
        categories = _booking_kinds(_normalize(str(declared or label)))
        category = categories[0] if len(categories) == 1 else None
        if (kinds and category in kinds) or (not kinds and category != "lodging"):
            groups.setdefault(category, []).append(f"{label}: {_booking_status(row.get('status'))}")
    if not kinds:
        matches = [value for group in groups.values() for value in group]
        if not matches:
            return "TripWise chưa có dữ liệu đặt vé cho chuyến này."
        if len(matches) > 1:
            return "Bạn muốn xem vé nào: " + ", ".join(value.rsplit(": ", 1)[0] for value in matches) + "?"
        return matches[0] + "."
    return "; ".join(
        "; ".join(groups[kind]) if kind in groups else f"{_BOOKING_NAMES[kind]}: chưa có dữ liệu đặt chỗ"
        for kind in kinds
    ) + "."


def _today_days(snapshot: Snapshot, trip_id: str, today: date) -> list[Snapshot]:
    """Select the local date from the snapshot without assigning dates to other trips."""
    try:
        start = date.fromisoformat(str(snapshot.get("start_date"))[:10])
    except ValueError:
        start = None
    result = []
    for day in _rows(snapshot, "days", trip_id):
        number = day.get("day_number")
        if day.get("date") is not None:
            matches = str(day["date"]) == today.isoformat()
        else:
            matches = start is not None and type(number) is int and number == (today - start).days + 1
        if matches:
            result.append(day)
    return result


def _today_items(snapshot: Snapshot, trip_id: str, today: date) -> list[Snapshot]:
    """Return real itinerary items for check-in; fixed events do not count."""
    return sorted((item for day in _today_days(snapshot, trip_id, today) for item in _rows(day, "items", trip_id)),
                  key=lambda item: str(item.get("start_time") or ""))


def _recorded_time(value: Any) -> str | None:
    """Format a saved timestamp in the trip time zone without supplying missing times."""
    if not isinstance(value, str) or len(value) < 16 or value[10] not in "T ":
        return None
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    if timestamp.tzinfo is not None:
        timestamp = timestamp.astimezone(_LOCAL_TZ)
    return timestamp.strftime("%H:%M ngày %d/%m/%Y")


def _verification_label(value: Any) -> str:
    """Describe the source of saved logistics, without treating user confirmation as verification."""
    return {"VERIFIED": "đã xác minh", "USER_CONFIRMED": "người dùng tự xác nhận"}.get(
        str(value).upper(), "chưa xác minh"
    )


def _direction(text: str) -> str | None:
    """Read an explicit outbound or return direction from a question."""
    if _has(text, "chieu ve", "luot ve", "ve lai"):
        return "RETURN"
    if _has(text, "chieu di", "luot di"):
        return "OUTBOUND"
    return None


def _transport_answer(snapshot: Snapshot, trip_id: str, text: str, kinds: tuple[str, ...], *, meeting: bool) -> str:
    """Report saved transport details or fall back to a saved meeting event."""
    direction = _direction(text)
    modes = {kind.upper() for kind in kinds if kind != "lodging"}
    if not modes and _has(text, "xe chay", "gio xe", "lich xe"):
        modes = {"BUS", "PRIVATE_CAR", "MOTORBIKE"}
    rows = []
    for row in _rows(snapshot, "transportation", trip_id):
        if direction and row.get("direction") != direction or modes and row.get("transport_mode") not in modes:
            continue
        direction_label = {"OUTBOUND": "Chiều đi", "RETURN": "Chiều về"}.get(row.get("direction"), "Chặng đã lưu")
        label = row.get("provider_name")
        heading = f"{direction_label} ({label})" if label else direction_label
        fields = [("Tập trung", "meeting_at", "meeting_location")] if meeting else [
            ("Khởi hành", "departure_at", "departure_location"), ("Đến", "arrival_at", "arrival_location"),
        ]
        parts = []
        for name, time_key, location_key in fields:
            saved_time, location = _recorded_time(row.get(time_key)), row.get(location_key)
            if saved_time or location:
                parts.append(f"{name}: {saved_time or 'chưa có giờ'}; {location or 'chưa có địa điểm'}")
        if parts:
            status = _verification_label(row.get("verification_status"))
            rows.append(f"{heading}: {', '.join(parts)} ({status})")
    if not rows and meeting and not (direction or modes):
        seen: set[str] = set()
        for day in _rows(snapshot, "days", trip_id):
            for event in _rows(day, "fixed_events", trip_id):
                if event.get("event_type") != "MEETING" or event.get("is_continuation"):
                    continue
                event_id = event.get("event_id")
                if event_id in seen:
                    continue
                if isinstance(event_id, str):
                    seen.add(event_id)
                saved_time = _recorded_time(event.get("start_at"))
                if not saved_time and event.get("start_time"):
                    saved_time = f"{event['start_time']} ngày {event.get('date') or day.get('date') or 'chưa có ngày'}"
                location = event.get("location_name")
                if saved_time or location:
                    rows.append(f"Tập trung: {saved_time or 'chưa có giờ'}; {location or 'chưa có địa điểm'} (theo lịch đã lưu, chưa xác minh)")
    if not rows:
        subject = "giờ hoặc địa điểm tập trung" if meeting else "giờ hoặc địa điểm di chuyển"
        return f"TripWise chưa có dữ liệu {subject} cho yêu cầu này."
    return ". ".join(rows) + "."


def _accommodation_answer(snapshot: Snapshot, trip_id: str) -> str:
    """Read the saved lodging and mark the verification and booking status separately."""
    rows = []
    for row in _rows(snapshot, "accommodations", trip_id):
        name, address = row.get("name"), row.get("address")
        if not (name or address or row.get("checkin_at") or row.get("checkout_at")):
            continue
        parts = [str(name or "Chưa có tên nơi lưu trú")]
        if address:
            parts.append(str(address))
        for label, key in (("Nhận phòng", "checkin_at"), ("Trả phòng", "checkout_at")):
            time = _recorded_time(row.get(key))
            if time:
                parts.append(f"{label}: {time}")
        parts.append(f"Đặt phòng: {_booking_status(row.get('booking_status'))}")
        parts.append(_verification_label(row.get("verification_status")))
        rows.append(" – ".join(parts))
    return ". ".join(rows) + "." if rows else "TripWise chưa có thông tin nơi lưu trú cho chuyến này."


def _budget_answer(snapshot: Snapshot) -> str:
    """Report saved VND totals without recomputing or inventing cost fields."""
    budget = snapshot.get("budget_summary")
    if not isinstance(budget, Mapping):
        return "TripWise chưa có dữ liệu ngân sách cho chuyến này."
    parts = []
    for label, key in (("Ngân sách", "total_budget"), ("Đã chi thực tế", "actual_expenses_total"),
                       ("Còn lại theo dự toán", "remaining_budget")):
        try:
            value = Decimal(str(budget.get(key)))
        except (InvalidOperation, ValueError):
            continue
        if value.is_finite():
            whole, sep, fraction = format(value, ",f").partition(".")
            fraction = fraction.rstrip("0")
            money = whole.replace(",", ".") + ("," + fraction if sep and fraction else "") + " ₫"
            parts.append(f"{label}: {money}.")
    if not parts:
        parts.append("TripWise chưa có số liệu ngân sách cho chuyến này.")
    if budget.get("has_unknown_costs") is True:
        parts.append("Còn khoản chưa có chi phí; số tiền còn lại chỉ là dự toán.")
    return " ".join(parts)


def _itinerary_answer(snapshot: Snapshot, trip_id: str, today: date) -> str:
    """Show fixed events and visits together in local time, including travel-only days."""
    timeline = []
    for day in _today_days(snapshot, trip_id, today):
        for event in _rows(day, "fixed_events", trip_id):
            start, end = event.get("start_time"), event.get("end_time")
            label = _label(event, "title")
            if event.get("is_continuation"):
                label += " (tiếp nối từ hôm trước)"
            if event.get("continues_next_day"):
                label += " (tiếp tục sang hôm sau)"
            location = event.get("location_name")
            if location and _normalize(str(location)) not in _normalize(label):
                label += f" – {location}"
            span = f"{start or 'Chưa có giờ'}–{end}" if end else start or "Chưa có giờ"
            timeline.append((str(start or "~"), f"{span} – {label}"))
        for item in _rows(day, "items", trip_id):
            label = _label(item, "place_name", "name")
            start = item.get("start_time")
            timeline.append((str(start or "~"), f"{start or 'Chưa có giờ'} – {label}"))
    timeline.sort(key=lambda row: row[0])
    return "; ".join(label for _, label in timeline) + "." if timeline else "Chưa có hoạt động nào được lưu cho hôm nay."


def _notice_answer(
    snapshot: Snapshot, trip_id: str, *, weather_only: bool = False, lodging_only: bool = False,
) -> AssistantAnswer:
    """Explain current notices and expose only existing confirmed evidence for proposals."""
    ongoing = []
    proposals = []
    items = {
        item["item_id"]: item for day in _rows(snapshot, "days", trip_id) for item in _rows(day, "items", trip_id)
        if isinstance(item.get("item_id"), str)
    }
    lodging_names = {
        _normalize(row["name"]) for row in _rows(snapshot, "accommodations", trip_id)
        if isinstance(row.get("name"), str) and row["name"].strip()
    }
    for row in _rows(snapshot, "notices", trip_id):
        action = row.get("action_payload")
        if not isinstance(action, Mapping):
            action = {}
        if (action.get("trip_id", trip_id) != trip_id or action.get("resolved")
                or action.get("dismissed") or row.get("resolved") or row.get("dismissed")):
            continue
        message = row.get("message")
        if weather_only:
            kind = _normalize(str(row.get("type") or action.get("trigger") or ""))
            if kind:
                is_weather = _has(kind, "weather", "rain", "thoi tiet", "mua")
            else:
                copy = unicodedata.normalize("NFC", f"{row.get('title', '')} {message or ''}".casefold())
                is_weather = bool(re.search(r"\b(?:mưa|thời tiết)\b", copy))
            if not is_weather:
                continue
            if lodging_only:
                item = items.get(action.get("item_id"), {})
                location = row.get("location_name") or item.get("place_name") or item.get("name")
                if not location or _normalize(str(location)) not in lodging_names:
                    continue
        if isinstance(message, str) and message.strip():
            ongoing.append(message.strip())
        item_id = action.get("item_id")
        replacement = action.get("suggested_place_id")
        notice_id = row.get("notification_id", row.get("id"))
        if (action.get("verified") is True and isinstance(item_id, str) and item_id in items
                and isinstance(replacement, str) and replacement and notice_id is not None):
            proposals.append(AssistantProposal(
                trip_id=trip_id, notice_id=str(notice_id), item_id=item_id, replacement_place_id=replacement,
            ))
    unavailable = ("Chưa có dữ liệu cảnh báo thời tiết tại nơi lưu trú đã lưu." if lodging_only else
                   "Chưa có dữ liệu cảnh báo thời tiết cho chuyến này." if weather_only else
                   "Chưa có cảnh báo đang mở trong dữ liệu chuyến này.")
    answer = " ".join(ongoing[:4]) if ongoing else unavailable
    if proposals:
        answer += " Người có quyền cần xác nhận trước khi lịch thay đổi."
    return AssistantAnswer(answer=answer, proposals=proposals, reminders=ongoing[:4])


async def answer_trip_question(
    trip_id: str, user_id: str, question: str, load_snapshot: LoadSnapshot, *, today: date | None = None,
) -> AssistantAnswer:
    """Reload the trip for each question via a Backend loader that authorizes the caller.

    Snapshot collections use the Backend trip's days/items, checklist/checked,
    members/user_id, checkins/item_id/user_id, bookings/status and notices/action_payload.
    A missing collection means unknown. This service sends no notifications and performs
    no writes, bookings, payments or check-ins.
    """
    if not trip_id or not user_id or not question.strip() or len(question) > 1000:
        raise ValueError("Invalid trip, user or question")
    snapshot = await load_snapshot(trip_id, user_id)
    if snapshot is None or snapshot.get("trip_id") != trip_id:
        raise LookupError("Trip not found or inaccessible")
    text = _normalize(question)
    kinds = _booking_kinds(text)
    intent = _intent(question, kinds)
    local_today = today or datetime.now(_LOCAL_TZ).date()
    reminders: list[str] = []

    if intent == "write_request":
        answer = "TripWise chỉ đọc thông tin chuyến đi. Bạn cần tự xác nhận trong màn hình tương ứng."
    elif intent == "external_info":
        answer = ("TripWise chưa có lịch, giá hoặc tình trạng chỗ đã xác minh cho yêu cầu này. "
                  "Bạn có thể kiểm tra trên trang chính thức của hãng vận chuyển hoặc nơi lưu trú.")
    elif intent == "booking":
        answer = _booking_answer(snapshot, trip_id, kinds)
    elif intent == "budget":
        answer = _budget_answer(snapshot)
    elif intent in {"meeting", "transport"}:
        answer = _transport_answer(snapshot, trip_id, text, kinds, meeting=intent == "meeting")
    elif intent == "accommodation":
        answer = _accommodation_answer(snapshot, trip_id)
    elif intent == "checkin":
        day_items = _today_items(snapshot, trip_id, local_today)
        members = {member["user_id"]: member for member in _rows(snapshot, "members", trip_id)
                   if isinstance(member.get("user_id"), str)}
        requested = snapshot.get("current_item_id")
        current = next((item for item in day_items if item.get("item_id") == requested), None) if requested else None
        if current is None and len(day_items) == 1 and requested is None:
            current = day_items[0]
        item_id = current.get("item_id") if current else None
        if not item_id or not members or not isinstance(snapshot.get("checkins"), (list, tuple)):
            answer = "Chưa đủ dữ liệu để xác định ai chưa check-in. Hãy chọn điểm cần xem trong lịch hôm nay."
        else:
            checked = {row.get("user_id") for row in _rows(snapshot, "checkins", trip_id)
                       if row.get("item_id") == item_id and isinstance(row.get("user_id"), str)} & members.keys()
            missing = [_label(member, "full_name", "name", "display_name")
                       for uid, member in members.items() if uid not in checked]
            answer = f"{len(checked)}/{len(members)} thành viên đã check-in."
            if missing:
                answer += f" Còn {len(missing)} người chưa check-in: {', '.join(missing)}."
    elif intent == "checklist":
        pending = [_label(row, "label") for row in _rows(snapshot, "checklist", trip_id)
                   if row.get("checked") is False]
        if pending:
            answer = f"Còn {len(pending)} việc chưa xong: {', '.join(pending)}."
            reminders = pending
        elif not isinstance(snapshot.get("checklist"), (list, tuple)) or any(
            not isinstance(row.get("checked"), bool) for row in _rows(snapshot, "checklist", trip_id)
        ):
            answer = "Chưa đủ thông tin về checklist của chuyến đi."
        else:
            answer = "Checklist không còn việc chưa xong."
    elif intent in {"notice", "weather"}:
        return _notice_answer(snapshot, trip_id, weather_only=intent == "weather",
                              lodging_only=intent == "weather" and "lodging" in kinds)
    elif intent == "itinerary":
        answer = _itinerary_answer(snapshot, trip_id, local_today)
    else:
        answer = "Bạn có thể hỏi lịch hôm nay, giờ tập trung, đặt vé/phòng, ngân sách, checklist, check-in hoặc cảnh báo."

    return AssistantAnswer(answer=answer, proposals=[], reminders=reminders)
