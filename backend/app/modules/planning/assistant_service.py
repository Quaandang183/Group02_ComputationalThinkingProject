"""Read a fresh, authorized trip snapshot and answer without modifying the trip."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Awaitable, Callable, Mapping
from datetime import date, datetime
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
    "lodging": ("phong", "khach san", "luu tru", "hotel", "lodging", "room", "accommodation"),
}
_BOOKING_NAMES = {"flight": "vé máy bay", "bus": "vé xe", "train": "vé tàu", "lodging": "phòng lưu trú"}


def _booking_kind(text: str) -> str | None:
    """Resolve a booking category from a normalized question or catalog label."""
    for kind, aliases in _BOOKING_ALIASES.items():
        if _has(text, *aliases):
            return kind
    return None


def _intent(question: str) -> tuple[str, str | None]:
    """Separate status questions from inquiries about weather, prices and timetables."""
    text = _normalize(question)
    accented = unicodedata.normalize("NFC", question.casefold())
    kind = _booking_kind(text)
    if _has(text, "tu dong", "hay dat", "hay mua", "hay doi", "hay sua", "thanh toan giup", "check in giup"):
        return "write_request", None
    if _has(text, "gia ve", "gia phong", "bao nhieu tien", "con cho", "phong trong",
            "lich xe", "gio xe", "gio bay", "gio tau", "may gio", "khi nao khoi hanh"):
        return "external_info", kind
    booking_object = kind is not None or _has(text, "ve", "booking", "dat cho")
    if booking_object and (
        _has(text, "dat", "mua", "booking", "xac nhan", "huy")
        or _has(text, "ve chua", "phong chua", "chua") and kind is not None
    ):
        return "booking", kind
    if _has(text, "check in", "checkin"):
        return "checkin", None
    if _has(text, "can thieu", "con thieu", "checklist", "chuan bi"):
        return "checklist", None
    if _has(text, "thoi tiet", "co mua", "mua khong", "mua khong nhi") or re.search(r"\bmưa\b", accented):
        return "weather", None
    if _has(text, "ket xe", "tre", "canh bao", "thong bao", "doi lich", "de xuat"):
        return "notice", None
    if _has(text, "hom nay", "di dau", "lich trinh"):
        return "itinerary", None
    return "unknown", None


def _booking_answer(snapshot: Snapshot, trip_id: str, kind: str | None) -> str:
    """Return only matching booking data; ambiguous requests need clarification."""
    statuses = {"confirmed": "đã xác nhận", "pending": "đang chờ xác nhận",
                "cancelled": "đã hủy", "canceled": "đã hủy", "not_booked": "chưa đặt"}
    matches = []
    for row in _rows(snapshot, "bookings", trip_id):
        label = _label(row, "label", "name")
        declared = row.get("kind") or row.get("type") or row.get("booking_type")
        category = _booking_kind(_normalize(str(declared))) if declared else None
        category = category or _booking_kind(_normalize(label))
        if (kind and category == kind) or (kind is None and category != "lodging"):
            matches.append((row, label))
    if not matches:
        subject = _BOOKING_NAMES.get(kind, "vé")
        return f"TripWise chưa có dữ liệu đặt {subject} cho chuyến này."
    if len(matches) > 1:
        labels = ", ".join(dict.fromkeys(label for _, label in matches))
        return f"Bạn muốn xem đặt chỗ nào: {labels}?"
    row, label = matches[0]
    status = statuses.get(str(row.get("status")).lower(), "chưa xác minh")
    return f"{label}: {status}."


def _today_items(snapshot: Snapshot, trip_id: str, today: date) -> list[Snapshot]:
    """Select the local date from Backend's calendar or existing day numbering."""
    raw = snapshot.get("start_date")
    try:
        start = date.fromisoformat(str(raw)[:10])
    except ValueError:
        start = None
    items = []
    for day in _rows(snapshot, "days", trip_id):
        number = day.get("day_number")
        if day.get("date") is not None:
            matches = str(day["date"]) == today.isoformat()
        else:
            matches = start is not None and type(number) is int and number == (today - start).days + 1
        if matches:
            items.extend(_rows(day, "items", trip_id))
    return sorted(items, key=lambda item: str(item.get("start_time") or ""))


def _notice_answer(snapshot: Snapshot, trip_id: str, *, weather_only: bool = False) -> AssistantAnswer:
    """Explain current notices and expose only existing confirmed evidence for proposals."""
    ongoing = []
    proposals = []
    item_ids = {
        item.get("item_id") for day in _rows(snapshot, "days", trip_id)
        for item in _rows(day, "items", trip_id)
    } - {None}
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
        if isinstance(message, str) and message.strip():
            ongoing.append(message.strip())
        item_id = action.get("item_id")
        replacement = action.get("suggested_place_id")
        notice_id = row.get("notification_id", row.get("id"))
        if (action.get("verified") is True and isinstance(item_id, str) and item_id in item_ids
                and isinstance(replacement, str) and replacement and notice_id is not None):
            proposals.append(AssistantProposal(
                trip_id=trip_id, notice_id=str(notice_id), item_id=item_id, replacement_place_id=replacement,
            ))
    unavailable = ("Chưa có dữ liệu cảnh báo thời tiết cho chuyến này." if weather_only
                   else "Chưa có cảnh báo đang mở trong dữ liệu chuyến này.")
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
    intent, kind = _intent(question)
    day_items = _today_items(snapshot, trip_id, today or datetime.now(_LOCAL_TZ).date())
    reminders: list[str] = []

    if intent == "write_request":
        answer = "TripWise chỉ đọc thông tin chuyến đi. Bạn cần tự xác nhận trong màn hình tương ứng."
    elif intent == "external_info":
        answer = ("TripWise chưa có lịch, giá hoặc tình trạng chỗ đã xác minh cho yêu cầu này. "
                  "Bạn có thể kiểm tra trên trang chính thức của hãng vận chuyển hoặc nơi lưu trú.")
    elif intent == "booking":
        answer = _booking_answer(snapshot, trip_id, kind)
    elif intent == "checkin":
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
        return _notice_answer(snapshot, trip_id, weather_only=intent == "weather")
    elif intent == "itinerary":
        summary = [f"{item.get('start_time') or 'Chưa có giờ'} – {_label(item, 'place_name', 'name')}"
                   for item in day_items]
        answer = "; ".join(summary) + "." if summary else "Chưa có hoạt động nào được lưu cho hôm nay."
    else:
        answer = "Bạn có thể hỏi lịch hôm nay, checklist, đặt vé/phòng, check-in hoặc cảnh báo của chuyến này."

    return AssistantAnswer(answer=answer, proposals=[], reminders=reminders)
