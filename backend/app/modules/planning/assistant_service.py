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


def _notice_answer(snapshot: Snapshot, trip_id: str) -> AssistantAnswer:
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
    answer = " ".join(ongoing[:4]) if ongoing else "Chưa có cảnh báo đang mở trong dữ liệu chuyến này."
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
    day_items = _today_items(snapshot, trip_id, today or datetime.now(_LOCAL_TZ).date())
    reminders: list[str] = []

    if any(key in text for key in ("gia phong", "lich xe", "gio xe", "chuyen bay", "gia ve", "phong trong", "nha xe")):
        answer = ("Anh chưa có lịch xe, giá hoặc tình trạng chỗ đã xác minh cho yêu cầu này. "
                  "Hãy tra giờ và giá trên trang chính thức của hãng vận chuyển hoặc nơi lưu trú.")
    elif "check in" in text or "checkin" in text:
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
    elif any(key in text for key in ("can thieu", "con thieu", "checklist", "chuan bi")):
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
    elif any(key in text for key in ("dat ve", "dat phong", "booking")):
        statuses = {"confirmed": "đã xác nhận", "pending": "đang chờ xác nhận",
                    "cancelled": "đã hủy", "canceled": "đã hủy", "not_booked": "chưa đặt"}
        bookings = _rows(snapshot, "bookings", trip_id)
        labels = [f"{_label(row, 'label', 'name')}: {statuses.get(str(row.get('status')).lower(), 'chưa xác minh')}"
                  for row in bookings]
        answer = "; ".join(labels) + "." if labels else "Chưa có dữ liệu đặt vé hoặc đặt phòng cho chuyến này."
    elif any(key in text for key in ("thoi tiet", "mua", "tre", "ket xe", "canh bao", "doi lich", "de xuat")):
        return _notice_answer(snapshot, trip_id)
    elif any(key in text for key in ("hom nay", "di dau", "lich trinh")):
        summary = [f"{item.get('start_time') or 'Chưa có giờ'} – {_label(item, 'place_name', 'name')}"
                   for item in day_items]
        answer = "; ".join(summary) + "." if summary else "Chưa có hoạt động nào được lưu cho hôm nay."
    else:
        answer = "Em có thể hỏi lịch hôm nay, checklist, đặt vé/phòng, check-in hoặc cảnh báo của chuyến này."

    return AssistantAnswer(answer=answer, proposals=[], reminders=reminders)
