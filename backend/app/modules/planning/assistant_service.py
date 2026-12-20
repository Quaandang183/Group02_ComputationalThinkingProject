"""Read a fresh, authorized trip snapshot and answer without modifying the trip.

BE06.1 & BE06.1-R Selective AI Assistant Integration:
- Integrates multi-booking, lodging, direction, fixed-event, meeting, check-in/out,
  checklist, Smart Notice, and Vietnamese diacritic-insensitive improvements from origin/ai (8c00bfa).
- BE061-R01..R05: Natural transport/arrival/return/meeting intents, exact/range/lower-bound/
  unknown projected vs actual budget, booking list & group coverage checks, TRANSPORT_ONLY
  fixed events, verified proposals only, strict read-only authorized snapshot & privacy boundaries.
- BE061-R (R01–R04):
  * R01: Time-aware next activity using server timezone-aware Asia/Ho_Chi_Minh clock (ongoing,
    upcoming today, upcoming future days, pre-trip, post-trip, overnight deduplication).
  * R02: Full 3-dimensional cost scope analysis (category x direction x group/per-person/per-room/
    per-night), using structured leg prices & leg passenger_count without dividing by 0.
  * R03: Natural Vietnamese intents, safe token-level abbreviations (hnay, may h, ko, bnh),
    and context-aware distinction between 'vé' (ticket) and 'về' (return).
  * R04: Strict distinction between missing data, unknown price, genuinely free (0 VND),
    not required, cancelled, exact, range, and lower bound.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Literal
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


_TOKEN_ABBREVS: dict[str, str] = {
    "hnay": "hom nay",
    "ko": "khong",
    "k": "khong",
    "dc": "duoc",
    "dk": "duoc",
    "bnh": "bao nhieu",
    "bnhieu": "bao nhieu",
    "nhiu": "nhieu",
}


def _normalize(question: str) -> str:
    """Normalize Vietnamese text (diacritic-insensitive) with safe token-level abbreviations."""
    base = re.sub(r"[^a-z0-9]+", " ", "".join(
        letter for letter in unicodedata.normalize("NFD", question.lower().replace("đ", "d"))
        if not unicodedata.combining(letter)
    )).strip()
    if not base:
        return ""
    tokens = base.split()
    out: list[str] = []
    for idx, tok in enumerate(tokens):
        if tok == "h" and idx > 0 and (tokens[idx - 1] in ("may", "nhieu") or tokens[idx - 1].isdigit()):
            out.append("gio")
        elif tok in _TOKEN_ABBREVS:
            out.extend(_TOKEN_ABBREVS[tok].split())
        else:
            out.append(tok)
    return " ".join(out)


_CHECKLIST_GROUP_ORDER = (
    "Đặt chỗ & Di chuyển",
    "Giấy tờ & Thanh toán",
    "Trang phục & Thời tiết",
    "Vật dụng & Sức khỏe",
    "Chuẩn bị khác",
)


def _classify_checklist_group(label: str, raw_category: str | None) -> str:
    combined = _normalize(f"{raw_category or ''} {label}")
    if any(tok in combined for tok in ("dat ve", "dat phong", "ve xe", "ve may bay", "ve tau", "luu tru", "homestay", "khach san", "di chuyen", "xac nhan phong", "xac nhan ve")):
        return "Đặt chỗ & Di chuyển"
    if any(tok in combined for tok in ("cccd", "cmnd", "giay to", "ho chieu", "bang lai", "gplx", "tien mat", "the ngan hang", "thanh toan", "tai chinh")):
        return "Giấy tờ & Thanh toán"
    if any(tok in combined for tok in ("ao am", "ao khoac", "ao lanh", "ao mua", "o du", "du che", "giay", "trang phuc", "thoi tiet", "quan ao", "mu non")):
        return "Trang phục & Thời tiết"
    if any(tok in combined for tok in ("sac", "pin", "thuoc", "y te", "kem chong nang", "may anh", "vat dung", "ca nhan", "nuoc")):
        return "Vật dụng & Sức khỏe"
    return "Chuẩn bị khác"


def _format_checklist_answer(pending_rows: list[Snapshot]) -> str:
    """Format pending checklist items concisely under meaningful Vietnamese headings."""
    total = len(pending_rows)
    if total == 1:
        item_label = _label(pending_rows[0], "label")
        return f"Còn 1 việc chưa xong:\n- {item_label}"

    grouped: dict[str, list[str]] = {}
    for row in pending_rows:
        lbl = _label(row, "label")
        cat = str(row.get("category") or "")
        grp = _classify_checklist_group(lbl, cat)
        grouped.setdefault(grp, []).append(lbl)

    lines: list[str] = [f"Hiện còn {total} việc chưa xong trong checklist:"]
    for grp in _CHECKLIST_GROUP_ORDER:
        items = grouped.get(grp)
        if not items:
            continue
        lines.append("")
        lines.append(f"**{grp} ({len(items)})**")
        for item in items:
            lines.append(f"- {item}")
    return "\n".join(lines)


def _label(row: Snapshot, *keys: str) -> str:
    """Read a display label without fabricating a missing value."""
    return next((str(row[key]) for key in keys if row.get(key)), "Chưa có tên")


def _has(text: str, *phrases: str) -> bool:
    """Match whole words or phrases in an already normalized question."""
    padded = f" {text} "
    return any(f" {phrase} " in padded for phrase in phrases)


def _has_vietnamese_accents(raw: str) -> bool:
    return any(unicodedata.combining(ch) for ch in unicodedata.normalize("NFD", raw)) or ("đ" in raw.lower())


_BOOKING_ALIASES = {
    "flight": ("may bay", "chuyen bay", "flight", "air"),
    "bus": ("ve xe", "xe khach", "xe giuong nam", "nha xe", "bus", "coach"),
    "train": ("ve tau", "tau hoa", "train", "rail"),
    "lodging": (
        "phong", "khach san", "luu tru", "hotel", "lodging", "room", "accommodation",
        "homestay", "resort", "villa", "hostel", "bungalow", "cho o", "noi o",
    ),
    "private_car": ("private car", "xe rieng", "o to", "xe hoi"),
    "motorbike": ("motorbike", "xe may"),
    "other": ("other", "phuong tien khac"),
    "undecided": ("undecided", "chua chon phuong tien"),
}
_BOOKING_NAMES = {
    "flight": "vé máy bay",
    "bus": "vé xe",
    "train": "vé tàu",
    "lodging": "phòng lưu trú",
    "private_car": "xe riêng",
    "motorbike": "xe máy",
    "other": "phương tiện khác",
    "undecided": "phương tiện chưa chọn",
}
_MODE_NAMES_VI = {
    "BUS": "Xe khách",
    "FLIGHT": "Máy bay",
    "TRAIN": "Tàu hỏa",
    "PRIVATE_CAR": "Ô tô cá nhân",
    "MOTORBIKE": "Xe máy",
    "OTHER": "Phương tiện khác",
    "UNDECIDED": "Chưa chọn phương tiện",
}
_BOOKING_STATUSES = {
    "confirmed": "đã xác nhận",
    "pending": "đang chờ xác nhận",
    "cancelled": "đã hủy",
    "canceled": "đã hủy",
    "not_booked": "chưa đặt",
    "not_required": "không cần đặt",
    "unknown": "chưa có thông tin",
}
_WRITE = (
    "tu dong", "hay dat", "hay mua", "hay doi", "hay sua", "dat ve giup", "dat phong giup",
    "tu dat ve", "tu dat phong", "dat giup", "book giup", "book cho toi",
    "huy phong di", "huy ve di", "xoa chuyen di", "doi lich ngay", "tu doi lich",
    "doi lich giup", "hay thay doi lich", "danh dau tat ca checklist",
    "thanh toan giup", "check in giup", "cap nhat giup",
)
_BUDGET_PHRASES = (
    "ngan sach", "du toan", "tong chi phi", "chi phi", "het bao nhieu", "ton bao nhieu",
    "du kien het", "con bao nhieu tien", "con lai bao nhieu", "con du bao nhieu", "con du khong",
    "con du tien", "du tien khong", "vuot ngan sach", "da chi", "da tieu", "chi thuc te", "thuc chi",
    "moi nguoi", "moi dua", "binh quan", "dau nguoi", "can tra bao nhieu",
    "tien xe", "tien phong", "tien homestay", "tien khach san", "tien luu tru", "tien ve",
    "bao nhieu tien",
    "du tru", "quy an uong", "du phong", "phan bo", "hoat dong con lai",
)
_MEETING_PHRASES = (
    "tap trung", "diem hen", "hen o dau", "co mat o ben", "co mat luc",
    "khi nao phai co mat", "phai co mat", "tap trung o ben", "tap trung cho nao",
    "len xe o dau", "xe don",
)
_TRANSPORT_PHRASES = (
    "di xe gi", "minh di xe gi", "xe gi", "phuong tien nao", "phuong tien gi", "di bang gi",
    "di bang phuong tien", "di chuyen bang", "xe khach hay may bay", "may bay hay xe",
    "nha xe nao", "nha xe gi", "hang xe", "hang bay",
    "may gio di", "may gio toi", "may gio den", "bao gio toi", "bao gio den",
    "khi nao toi", "khi nao den", "gio den", "den noi", "den may gio", "toi noi",
    "chuyen ve", "ve luc nao", "ve luc may gio", "may gio ve", "gio ve", "xe ve", "xe di",
    "xuat phat o dau", "xuat phat luc", "xuat phat may gio", "khoi hanh",
    "gio xe", "lich xe", "gio bay", "gio tau", "xe chay", "tau chay",
    "cat canh", "ha canh", "lich chuyen bay", "ben xe nao",
)
_BOOKING_LIST_PHRASES = (
    "con ve nao chua dat", "ve nao chua dat", "dat het ve chua", "da dat het ve chua",
    "dat het chua", "con phai dat gi", "chua dat gi", "nhung gi chua dat", "can dat gi",
    "con gi chua dat", "tat ca ve", "danh sach dat cho", "trang thai dat cho", "con dat cho nao",
)
_COVERAGE_PHRASES = (
    "du cho", "du ve", "thieu ve", "thieu bao nhieu ve", "du phong", "thieu phong",
    "co du cho", "du cho ca nhom", "du cho cho ca nhom",
)
_PER_PERSON_PHRASES = (
    "moi nguoi", "moi dua", "binh quan", "dau nguoi", "moi ve", "1 ve", "mot ve",
    "1 nguoi", "mot nguoi", "moi khach", "tung nguoi",
)


def _booking_kinds(text: str) -> tuple[str, ...]:
    """Return all explicit booking categories mentioned in the question."""
    kinds = tuple(kind for kind, aliases in _BOOKING_ALIASES.items() if _has(text, *aliases))
    if any(kind in kinds for kind in ("train", "flight", "private_car", "motorbike")):
        bus_aliases = tuple(alias for alias in _BOOKING_ALIASES["bus"] if alias != "ve xe")
        if not _has(text, *bus_aliases) and not _has(text, "ve xe va", "va ve xe"):
            return tuple(kind for kind in kinds if kind != "bus")
    return kinds


def _has_ticket_word(question: str, text: str) -> bool:
    """Distinguish 'vé' (ticket) from 'về' (return) using accents when available."""
    accented = unicodedata.normalize("NFC", question.casefold())
    if _has_vietnamese_accents(question):
        return bool(re.search(r"\bvé\b", accented))
    return _has(
        text, "ve xe", "ve tau", "ve may bay", "dat ve", "mua ve", "gia ve", "tien ve",
        "thieu ve", "du ve", "het ve", "con ve", "ve chua", "tat ca ve", "moi ve", "1 ve", "mot ve",
    )


def _parse_dec(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return dec if dec.is_finite() else None


def _fmt_vnd(value: Decimal) -> str:
    q = (
        value.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        if value == value.to_integral_value()
        else value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    )
    whole, sep, fraction = format(q, ",f").partition(".")
    fraction = fraction.rstrip("0")
    return whole.replace(",", ".") + ("," + fraction if sep and fraction else "") + " ₫"


def _fmt_range(lo: Decimal | None, hi: Decimal | None) -> str | None:
    if lo is None:
        return None
    if hi is not None:
        if lo == hi:
            return _fmt_vnd(lo)
        return f"{_fmt_vnd(lo)}–{_fmt_vnd(hi)}"
    return f"từ {_fmt_vnd(lo)} trở lên"


def _party_size_opt(snapshot: Snapshot, trip_id: str) -> int | None:
    """Return known party size or None if completely unknown (never fabricates 1 for division)."""
    raw = snapshot.get("party_size")
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 1:
        return raw
    members = _rows(snapshot, "members", trip_id)
    if members:
        return len(members)
    return None


def _party_size(snapshot: Snapshot, trip_id: str) -> int:
    return _party_size_opt(snapshot, trip_id) or 1


def _is_tomorrow_query(text: str) -> bool:
    if _has(text, "ngay mai"):
        return True
    return _has(text, "mai di dau", "mai minh di dau", "mai co lich gi", "mai lam gi", "mai di choi", "mai o dau") or bool(
        re.match(r"^mai\b", text) and _has(text, "di dau", "lich", "hoat dong", "lam gi", "di choi")
    )


def _intent(question: str, kinds: tuple[str, ...], snapshot: Snapshot) -> str:
    """Classify user question into a single deterministic read-only intent."""
    text = _normalize(question)
    accented = unicodedata.normalize("NFC", question.casefold())

    if _has(text, *_WRITE):
        return "write_request"

    has_ticket = _has_ticket_word(question, text)
    booking_object = bool(kinds) or has_ticket or _has(text, "booking", "dat cho")

    # Weather (guard carefully against Vietnamese 'mua vé' = buy ticket without accents)
    if (
        re.search(r"\bmưa\b", accented)
        or _has(text, "thoi tiet", "du bao thoi tiet")
        or (_has(text, "mua khong") and not booking_object)
        or (_has(text, "co mua") and not _has(text, "mua ve", "mua phong", "mua cho"))
    ):
        return "weather"

    # Explicit live external availability inquiries
    if _has(text, "con cho trong", "phong trong", "con ghe trong", "con cho khong", "con cho"):
        return "external_info"

    # Budget / cost intent (BE061-R02 & BE06.1-R R02/R03/R04)
    if _has(text, *_BUDGET_PHRASES):
        return "budget"

    # Price queries ("giá vé xe chiều đi bao nhiêu?", "giá phòng bao nhiêu?") -> route to budget if trip has structured data
    if _has(text, "gia ve", "gia phong"):
        if (
            isinstance(snapshot.get("budget_summary"), Mapping)
            or bool(snapshot.get("transportation"))
            or bool(snapshot.get("accommodations"))
        ):
            return "budget"
        return "external_info"

    # Coverage / booking-list / booking-status checks (BE061-R03)
    if _has(text, *_BOOKING_LIST_PHRASES) or _has(text, *_COVERAGE_PHRASES):
        return "booking"

    # Meeting time/location (BE061-R01 & R03)
    if _has(text, *_MEETING_PHRASES):
        return "meeting"

    # Booking status with explicit action words ("đã đặt chưa", "xác nhận chưa", "hủy chưa")
    if booking_object and (
        _has(text, "dat", "mua", "booking", "xac nhan", "huy")
        or (bool(kinds) and _has(text, "chua") and not _has(text, "may gio", "luc nao", "bao gio"))
    ):
        return "booking"

    # Transport mode, provider, arrival, departure, return questions (BE061-R01 & R03)
    if _has(text, *_TRANSPORT_PHRASES):
        return "transport"

    # Accommodation details ("Ở đâu tối nay?", "Ở homestay nào?", check-in/out, rooms, nights)
    if _has(text, "o dau toi nay", "toi nay o dau", "ngu o dau") or (
        "lodging" in kinds
        and _has(
            text, "o", "o dau", "nao", "dia chi", "nhan phong", "tra phong",
            "check in", "check out", "may dem", "bao nhieu dem", "bao nhieu phong", "may phong", "suc chua",
        )
    ):
        return "accommodation"

    # Member check-in tracking
    if _has(text, "check in", "checkin"):
        return "checkin"

    # Checklist
    if _has(text, "can thieu", "con thieu", "checklist", "chuan bi", "vat dung", "chua danh dau", "hoan thanh chua"):
        return "checklist"

    # Smart Notice / alerts / schedule changes
    if _has(text, "ket xe", "tre", "canh bao", "thong bao", "thay doi lich", "doi lich", "de xuat", "su co"):
        return "notice"

    # Itinerary: today, tomorrow ("mai đi đâu?"), next activity, current trip day, remaining schedule, or specific day N
    if (
        _is_tomorrow_query(text)
        or _has(
            text, "hom nay", "di dau", "lich trinh", "co lich gi", "hoat dong", "tiep theo", "sap toi",
            "ngay thu may", "dang o ngay", "ngay may", "con lai hom nay", "lich trinh con lai",
        )
        or bool(re.search(r"\bngay\s+\d+\b", text))
    ):
        return "itinerary"

    if _has(text, "may gio"):
        return "external_info"
    return "unknown"


def _booking_status(value: Any) -> str:
    """Keep never booked, not required, and unknown strictly distinct."""
    return _BOOKING_STATUSES.get(str(value).strip().lower(), "chưa có thông tin")


def _direction(text: str, snapshot: Snapshot | None = None, *, question: str = "") -> str | None:
    """Read an explicit outbound or return direction from a question without hardcoding city names."""
    if _has(
        text, "chieu ve", "luot ve", "ve lai", "chuyen ve", "xe ve", "ve ve",
        "may gio ve", "ve luc nao", "ve luc may gio", "gio ve", "khi nao ve",
    ):
        return "RETURN"
    if _has(
        text, "chieu di", "luot di", "chuyen xe di", "chuyen bay di", "xe di", "ve di", "di toi",
        "may gio di", "may gio toi", "may gio den", "bao gio toi", "bao gio den",
        "khi nao toi", "khi nao den", "gio den", "den noi", "toi noi", "xe don",
    ):
        return "OUTBOUND"
    if snapshot is not None:
        origin_norm = _normalize(str(snapshot.get("origin_city") or ""))
        dest_norm = _normalize(str(snapshot.get("destination") or ""))
        if origin_norm and f"ve {origin_norm}" in text:
            return "RETURN"
        if dest_norm and (f"toi {dest_norm}" in text or f"den {dest_norm}" in text):
            return "OUTBOUND"
    if question and _has_vietnamese_accents(question):
        accented = unicodedata.normalize("NFC", question.casefold())
        if re.search(r"\bvề\b", accented) and not re.search(r"\bđi\b", accented):
            return "RETURN"
    if re.search(r"\b(?:may gio|luc nao|bao gio|khi nao)\s+ve\b", text):
        return "RETURN"
    return None


def _booking_coverage_summary(snapshot: Snapshot, trip_id: str) -> str:
    """Check whether saved transport tickets and accommodation capacity cover the entire group."""
    party = _party_size(snapshot, trip_id)
    transports = _rows(snapshot, "transportation", trip_id)
    stays = _rows(snapshot, "accommodations", trip_id)

    issues: list[str] = []
    ok_items: list[str] = []

    for leg in transports:
        if str(leg.get("booking_status") or "").upper() == "CANCELLED":
            continue
        dir_vi = "Chiều đi" if leg.get("direction") == "OUTBOUND" else ("Chiều về" if leg.get("direction") == "RETURN" else "Phương tiện")
        mode = str(leg.get("transport_mode") or "").upper()
        if mode in ("PRIVATE_CAR", "MOTORBIKE"):
            ok_items.append(f"{dir_vi} ({_MODE_NAMES_VI.get(mode, mode)}): không cần đặt vé")
            continue
        pax = leg.get("passenger_count")
        status_vi = _booking_status(leg.get("booking_status"))
        if isinstance(pax, int) and not isinstance(pax, bool):
            if pax < party:
                issues.append(f"{dir_vi} ({status_vi}): mới có {pax}/{party} vé (còn thiếu {party - pax} vé)")
            elif str(leg.get("booking_status") or "").upper() == "CONFIRMED":
                ok_items.append(f"{dir_vi}: đã xác nhận đủ {pax}/{party} vé")
            else:
                issues.append(f"{dir_vi}: dự kiến {pax}/{party} vé nhưng {status_vi}")
        else:
            issues.append(f"{dir_vi}: chưa rõ số lượng vé cho nhóm {party} người ({status_vi})")

    for stay in stays:
        if str(stay.get("booking_status") or "").upper() == "CANCELLED":
            continue
        name = _label(stay, "name")
        status_vi = _booking_status(stay.get("booking_status"))
        cap = stay.get("room_capacity")
        units = stay.get("unit_count") if stay.get("pricing_mode") == "PER_WHOLE_UNIT_PER_NIGHT" else stay.get("room_count")
        cap_limit = (
            int(units) * int(cap)
            if (isinstance(units, int) and not isinstance(units, bool) and units >= 1
                and isinstance(cap, int) and not isinstance(cap, bool) and cap >= 1)
            else None
        )
        booked_g = stay.get("guest_count")
        booked_limit = int(booked_g) if (isinstance(booked_g, int) and not isinstance(booked_g, bool) and booked_g >= 1) else None
        covered = (
            min(cap_limit, booked_limit)
            if (cap_limit is not None and booked_limit is not None)
            else (cap_limit if cap_limit is not None else booked_limit)
        )
        if covered is not None:
            if covered < party:
                issues.append(f"Lưu trú {name} ({status_vi}): mới đáp ứng {covered}/{party} khách (còn thiếu chỗ cho {party - covered} khách)")
            elif str(stay.get("booking_status") or "").upper() == "CONFIRMED":
                ok_items.append(f"Lưu trú {name}: đã xác nhận đủ cho {party} khách")
            else:
                issues.append(f"Lưu trú {name}: dự kiến đủ cho {party} khách nhưng {status_vi}")
        else:
            issues.append(f"Lưu trú {name}: chưa đủ thông tin sức chứa cho nhóm {party} người ({status_vi})")

    if not issues and not ok_items:
        return f"TripWise chưa có dữ liệu vé hoặc lưu trú để kiểm tra sức chứa cho nhóm {party} người."
    if issues:
        prefix = f"Chưa đủ cho cả nhóm {party} người: " + "; ".join(issues) + "."
        if ok_items:
            prefix += " Đã đáp ứng: " + "; ".join(ok_items) + "."
        return prefix
    return f"Đã đủ cho cả nhóm {party} người: " + "; ".join(ok_items) + "."


def _booking_answer(snapshot: Snapshot, trip_id: str, question: str, text: str, kinds: tuple[str, ...]) -> str:
    """Summarize requested bookings, list all unbooked items, or report group coverage."""
    if _has(text, *_COVERAGE_PHRASES):
        return _booking_coverage_summary(snapshot, trip_id)

    all_bookings = _rows(snapshot, "bookings", trip_id)
    want_list = _has(text, *_BOOKING_LIST_PHRASES)
    direction = _direction(text, snapshot, question=question)

    if want_list:
        if not all_bookings:
            return "TripWise chưa có dữ liệu đặt chỗ nào cho chuyến này."
        only_unbooked = _has(text, "chua dat", "can dat", "con phai dat", "con ve nao", "ve nao chua dat", "con gi chua dat")
        only_tickets = _has(text, "het ve", "con ve nao", "ve nao chua dat", "tat ca ve")
        selected: list[str] = []
        for row in all_bookings:
            label = _label(row, "label", "name")
            declared = row.get("kind") or row.get("type") or row.get("booking_type")
            cats = _booking_kinds(_normalize(str(declared or label)))
            if only_tickets and "lodging" in cats:
                continue
            raw_status = str(row.get("status") or "").strip().lower()
            if only_unbooked and raw_status in ("confirmed", "not_required"):
                continue
            selected.append(f"{label}: {_booking_status(raw_status)}")
        if not selected:
            if only_tickets:
                return "Tất cả vé phương tiện trong chuyến đi đều đã xác nhận hoặc không cần đặt."
            return "Tất cả mục đặt vé và lưu trú trong chuyến đi đều đã xác nhận hoặc không cần đặt."
        if _has(text, "dat het ve chua", "da dat het ve chua", "dat het chua"):
            unconfirmed = [s for s in selected if not s.endswith("đã xác nhận") and not s.endswith("không cần đặt")]
            if not unconfirmed:
                return "Đã đặt và xác nhận tất cả vé: " + "; ".join(selected) + "."
            return "Chưa đặt hết vé. Tình trạng các vé: " + "; ".join(selected) + "."
        header = "Các mục chưa hoàn tất đặt chỗ: " if only_unbooked else "Danh sách đặt chỗ hiện có: "
        return header + "; ".join(selected) + "."

    groups: dict[str | None, list[str]] = {}
    for row in all_bookings:
        label = _label(row, "label", "name")
        declared = row.get("kind") or row.get("type") or row.get("booking_type")
        categories = _booking_kinds(_normalize(str(declared or label)))
        category = categories[0] if len(categories) == 1 else None
        if direction:
            label_norm = _normalize(label)
            if direction == "RETURN" and not _has(label_norm, "chieu ve", "luot ve", "return"):
                continue
            if direction == "OUTBOUND" and not _has(label_norm, "chieu di", "luot di", "outbound"):
                continue
        if (kinds and category in kinds) or (not kinds and category != "lodging"):
            groups.setdefault(category, []).append(f"{label}: {_booking_status(row.get('status'))}")

    if not kinds:
        matches = [value for group in groups.values() for value in group]
        if not matches:
            subject = "vé chiều về" if direction == "RETURN" else ("vé chiều đi" if direction == "OUTBOUND" else "vé")
            return f"TripWise chưa có dữ liệu đặt {subject} cho chuyến này."
        if len(matches) > 1 and not direction:
            return "Bạn muốn xem vé nào: " + ", ".join(value.rsplit(": ", 1)[0] for value in matches) + "?"
        return "; ".join(matches) + "."

    return "; ".join(
        "; ".join(groups[kind]) if kind in groups else f"{_BOOKING_NAMES[kind]}: chưa có dữ liệu đặt chỗ"
        for kind in kinds
    ) + "."


def _parse_local_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.astimezone(_LOCAL_TZ) if value.tzinfo is not None else value.replace(tzinfo=_LOCAL_TZ)
    if not isinstance(value, str) or len(value) < 16 or value[10] not in "T ":
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt.astimezone(_LOCAL_TZ) if dt.tzinfo is not None else dt.replace(tzinfo=_LOCAL_TZ)


def _recorded_time(value: Any) -> str | None:
    """Format a saved timestamp in the trip time zone without supplying missing times."""
    dt = _parse_local_dt(value)
    return dt.strftime("%H:%M ngày %d/%m/%Y") if dt is not None else None


def _verification_label(value: Any) -> str:
    """Describe the source of saved logistics, without treating user confirmation as provider verification."""
    return {
        "VERIFIED": "đã xác minh",
        "PROVIDER_VERIFIED": "đã xác minh từ nhà cung cấp",
        "USER_CONFIRMED": "người dùng tự xác nhận",
    }.get(str(value).upper(), "chưa xác minh")


def _transport_answer(snapshot: Snapshot, trip_id: str, question: str, text: str, kinds: tuple[str, ...], *, meeting: bool) -> str:
    """Report saved transport mode, provider, arrival, departure, return, or meeting details."""
    direction = _direction(text, snapshot, question=question)
    ask_mode_or_provider = _has(
        text, "di xe gi", "minh di xe gi", "xe gi", "phuong tien nao", "phuong tien gi",
        "di bang gi", "di bang phuong tien", "di chuyen bang",
        "xe khach hay may bay", "may bay hay xe", "nha xe nao", "nha xe gi", "hang xe", "hang bay",
    )
    ask_arrival = _has(
        text, "may gio toi", "may gio den", "bao gio toi", "bao gio den",
        "khi nao toi", "khi nao den", "gio den", "den noi", "den may gio", "toi noi", "ha canh",
    )
    ask_departure = _has(
        text, "may gio di", "xuat phat", "khoi hanh", "cat canh", "xe chay", "tau chay",
        "chuyen ve", "ve luc nao", "ve luc may gio", "may gio ve", "gio ve", "xe ve",
        "gio xe", "lich xe", "gio bay", "gio tau",
    )

    modes = {kind.upper() for kind in kinds if kind != "lodging"}
    if ask_mode_or_provider:
        modes = set()
    elif not modes and _has(text, "xe chay", "gio xe", "lich xe"):
        modes = {"BUS", "PRIVATE_CAR", "MOTORBIKE"}

    all_legs = _rows(snapshot, "transportation", trip_id)
    rows: list[str] = []
    for row in all_legs:
        if str(row.get("booking_status") or "").upper() == "CANCELLED":
            continue
        if direction and row.get("direction") != direction:
            continue
        if modes and row.get("transport_mode") not in modes:
            continue

        dir_label = {"OUTBOUND": "Chiều đi", "RETURN": "Chiều về"}.get(row.get("direction"), "Chặng đã lưu")
        mode_vi = _MODE_NAMES_VI.get(str(row.get("transport_mode") or "").upper(), "Phương tiện")
        provider = row.get("provider_name")
        service = row.get("service_name")
        provider_text = f"{provider} ({service})" if (provider and service) else (str(provider) if provider else None)
        heading = f"{dir_label} – {mode_vi} ({provider_text})" if provider_text else f"{dir_label} – {mode_vi}"

        parts: list[str] = []
        if meeting:
            m_time = _recorded_time(row.get("meeting_at"))
            m_loc = row.get("meeting_location") or row.get("departure_location")
            if m_time or m_loc:
                m_src = " (giờ hệ thống đề xuất)" if str(row.get("meeting_time_source") or "").upper() == "SYSTEM_SUGGESTED" else ""
                parts.append(f"Tập trung{m_src}: {m_time or 'chưa có giờ'}; {m_loc or 'chưa có địa điểm'}")
            if _has(text, "xe don"):
                d_time = _recorded_time(row.get("departure_at"))
                if d_time:
                    parts.append(f"Khởi hành: {d_time}")
        elif ask_arrival and not ask_departure:
            a_time = _recorded_time(row.get("arrival_at"))
            a_loc = row.get("arrival_location")
            if a_time or a_loc:
                parts.append(f"Đến: {a_time or 'chưa có giờ'}; {a_loc or 'chưa có địa điểm'}")
            d_time = _recorded_time(row.get("departure_at"))
            if d_time:
                parts.append(f"Khởi hành: {d_time}")
        else:
            d_time, d_loc = _recorded_time(row.get("departure_at")), row.get("departure_location")
            a_time, a_loc = _recorded_time(row.get("arrival_at")), row.get("arrival_location")
            if d_time or d_loc:
                parts.append(f"Khởi hành: {d_time or 'chưa có giờ'}; {d_loc or 'chưa có địa điểm'}")
            if a_time or a_loc:
                parts.append(f"Đến: {a_time or 'chưa có giờ'}; {a_loc or 'chưa có địa điểm'}")
            if ask_mode_or_provider:
                pax = row.get("passenger_count")
                if isinstance(pax, int) and not isinstance(pax, bool):
                    parts.append(f"Số khách: {pax}")
                parts.append(f"Trạng thái vé: {_booking_status(row.get('booking_status'))}")

        if parts or ask_mode_or_provider:
            status = _verification_label(row.get("verification_status"))
            detail = ", ".join(parts) if parts else f"Trạng thái vé: {_booking_status(row.get('booking_status'))}"
            rows.append(f"{heading}: {detail} ({status})")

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
                    rows.append(
                        f"Tập trung: {saved_time or 'chưa có giờ'}; {location or 'chưa có địa điểm'} "
                        "(theo lịch đã lưu, chưa xác minh)"
                    )

    if not rows:
        subject = "giờ hoặc địa điểm tập trung" if meeting else "giờ hoặc thông tin di chuyển"
        return f"TripWise chưa có dữ liệu {subject} cho yêu cầu này."
    return ". ".join(rows) + "."


def _accommodation_answer(snapshot: Snapshot, trip_id: str) -> str:
    """Read saved lodging with check-in/out, rooms/nights, capacity, booking & verification status."""
    if snapshot.get("accommodation_required") is False:
        return "Chuyến đi này không cần lưu trú."
    party = _party_size(snapshot, trip_id)
    rows = []
    for row in _rows(snapshot, "accommodations", trip_id):
        if str(row.get("booking_status") or "").upper() == "CANCELLED":
            continue
        name, address = row.get("name"), row.get("address")
        if not (name or address or row.get("checkin_at") or row.get("checkout_at")):
            continue
        parts = [str(name or "Chưa có tên nơi lưu trú")]
        if address:
            parts.append(str(address))
        for label, key in (("Nhận phòng", "checkin_at"), ("Trả phòng", "checkout_at")):
            t_str = _recorded_time(row.get(key))
            if t_str:
                parts.append(f"{label}: {t_str}")
        nights = row.get("nights")
        if isinstance(nights, int) and not isinstance(nights, bool) and nights >= 1:
            parts.append(f"Số đêm: {nights}")
        if row.get("pricing_mode") == "PER_WHOLE_UNIT_PER_NIGHT":
            uc = row.get("unit_count")
            if isinstance(uc, int) and uc >= 1:
                parts.append(f"Số căn: {uc}")
        else:
            rc = row.get("room_count")
            if isinstance(rc, int) and rc >= 1:
                parts.append(f"Số phòng: {rc}")
        cap = row.get("room_capacity")
        units = row.get("unit_count") if row.get("pricing_mode") == "PER_WHOLE_UNIT_PER_NIGHT" else row.get("room_count")
        if isinstance(units, int) and isinstance(cap, int) and units * cap < party:
            parts.append(f"Cảnh báo sức chứa: tối đa {units * cap}/{party} khách")
        parts.append(f"Đặt phòng: {_booking_status(row.get('booking_status'))}")
        parts.append(_verification_label(row.get("verification_status")))
        rows.append(" – ".join(parts))
    return ". ".join(rows) + "." if rows else "TripWise chưa có thông tin nơi lưu trú cho chuyến này."


# ==============================================================================
# BE06.1-R R02 & R04 — 3-DIMENSIONAL COST SCOPE & MISSING-DATA DISTINCTION
# ==============================================================================

def _leg_group_cost(leg: Snapshot) -> tuple[Decimal | None, Decimal | None, str]:
    """Return (min_dec, max_dec, kind) where kind in {'EXACT','RANGE','LOWER_BOUND','NOT_REQUIRED','UNKNOWN'}."""
    status = str(leg.get("booking_status") or "").upper()
    tc = _parse_dec(leg.get("total_cost"))
    t_min = _parse_dec(leg.get("total_cost_min"))
    t_max = _parse_dec(leg.get("total_cost_max"))
    c_status = str(leg.get("cost_status") or "").upper()

    if tc is not None:
        return tc, tc, "EXACT"
    if t_min is not None and t_max is not None:
        return t_min, t_max, ("EXACT" if t_min == t_max else "RANGE")
    if t_min is not None and t_max is None and c_status == "LOWER_BOUND":
        return t_min, None, "LOWER_BOUND"
    if status == "NOT_REQUIRED":
        return None, None, "NOT_REQUIRED"
    return None, None, "UNKNOWN"


def _leg_per_person_cost(leg: Snapshot) -> tuple[Decimal | None, Decimal | None, str, int | None]:
    """Return (min_pp, max_pp, kind, leg_pax) strictly from leg's unit price or leg's OWN passenger_count."""
    pax_raw = leg.get("passenger_count")
    leg_pax = int(pax_raw) if (isinstance(pax_raw, int) and not isinstance(pax_raw, bool) and pax_raw >= 1) else None

    p_exact = _parse_dec(leg.get("price_per_person"))
    if p_exact is not None:
        return p_exact, p_exact, "EXACT", leg_pax

    p_min = _parse_dec(leg.get("price_min_per_person"))
    p_max = _parse_dec(leg.get("price_max_per_person"))
    if p_min is not None and p_max is not None:
        return p_min, p_max, ("EXACT" if p_min == p_max else "RANGE"), leg_pax

    g_min, g_max, g_kind = _leg_group_cost(leg)
    if g_kind in ("EXACT", "RANGE", "LOWER_BOUND") and g_min is not None and leg_pax is not None:
        div = Decimal(leg_pax)
        lo = (g_min / div).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        hi = (g_max / div).quantize(Decimal("1"), rounding=ROUND_HALF_UP) if g_max is not None else None
        return lo, hi, g_kind, leg_pax

    if g_kind == "NOT_REQUIRED":
        return None, None, "NOT_REQUIRED", leg_pax
    return None, None, "UNKNOWN", leg_pax


def _transport_cost_answer(snapshot: Snapshot, trip_id: str, direction: str | None, unit_scope: str, *, show_both: bool = False) -> str:
    """Compute transport cost strictly respecting direction, group vs per-person, cancelled & missing data (R02 & R04)."""
    all_legs = _rows(snapshot, "transportation", trip_id)
    if direction:
        matching_all = [l for l in all_legs if l.get("direction") == direction]
    else:
        matching_all = list(all_legs)

    active = [l for l in matching_all if str(l.get("booking_status") or "").upper() != "CANCELLED"]
    cancelled = [l for l in matching_all if str(l.get("booking_status") or "").upper() == "CANCELLED"]

    dir_label = "chiều đi" if direction == "OUTBOUND" else ("chiều về" if direction == "RETURN" else "hai chiều")

    if not active:
        if cancelled:
            return f"Các chặng di chuyển {dir_label} đã bị hủy; hiện chưa có chi phí di chuyển đang áp dụng."
        return f"Chưa có thông tin phương tiện hoặc giá vé để tính chi phí di chuyển ({dir_label})."

    party = _party_size_opt(snapshot, trip_id)
    notes: list[str] = []

    # R05: Only label as "hai chiều" when BOTH OUTBOUND and RETURN are active.
    if direction is None:
        dirs_present = {str(l.get("direction") or "").upper() for l in active}
        cancelled_dirs = {str(l.get("direction") or "").upper() for l in cancelled}
        if dirs_present == {"OUTBOUND"}:
            dir_label = "chiều đi"
            if "RETURN" in cancelled_dirs:
                notes.append("Chặng chiều về đã bị hủy và không được cộng vào chi phí.")
            else:
                notes.append("Chuyến đi hiện mới có dữ liệu chiều đi (chưa có dữ liệu chiều về).")
        elif dirs_present == {"RETURN"}:
            dir_label = "chiều về"
            if "OUTBOUND" in cancelled_dirs:
                notes.append("Chặng chiều đi đã bị hủy và không được cộng vào chi phí.")
            else:
                notes.append("Chuyến đi hiện mới có dữ liệu chiều về (chưa có dữ liệu chiều đi).")

    # Coverage note when leg passenger_count < party_size (B11)
    for leg in active:
        pax = leg.get("passenger_count")
        if party is not None and isinstance(pax, int) and not isinstance(pax, bool) and pax < party:
            d_vi = "chiều đi" if leg.get("direction") == "OUTBOUND" else "chiều về"
            notes.append(f"Lưu ý: {d_vi} hiện chỉ tính theo {pax} vé trên nhóm {party} người (còn thiếu {party - pax} vé).")

    # Aggregate per-person costs
    pp_lo = Decimal(0)
    pp_hi: Decimal | None = Decimal(0)
    pp_known_any = False
    pp_has_unknown = False
    pp_not_required_only = True
    for leg in active:
        lo, hi, kind, _ = _leg_per_person_cost(leg)
        if kind != "NOT_REQUIRED":
            pp_not_required_only = False
        if lo is not None:
            pp_known_any = True
            pp_lo += lo
            if hi is None or pp_hi is None:
                pp_hi = None
            else:
                pp_hi += hi
        elif kind == "UNKNOWN":
            pp_has_unknown = True
            pp_hi = None

    # Aggregate group costs
    grp_lo = Decimal(0)
    grp_hi: Decimal | None = Decimal(0)
    grp_known_any = False
    grp_has_unknown = False
    grp_not_required_only = True
    for leg in active:
        lo, hi, kind = _leg_group_cost(leg)
        if kind != "NOT_REQUIRED":
            grp_not_required_only = False
        if lo is not None:
            grp_known_any = True
            grp_lo += lo
            if hi is None or grp_hi is None:
                grp_hi = None
            else:
                grp_hi += hi
        elif kind == "UNKNOWN":
            grp_has_unknown = True
            grp_hi = None

    if pp_not_required_only and grp_not_required_only:
        return f"Phương tiện {dir_label} là phương tiện cá nhân (không cần đặt vé) và chưa có chi phí nhiên liệu được nhập."

    if unit_scope == "per_person":
        if not pp_known_any:
            return f"Đã có thông tin phương tiện {dir_label} nhưng chưa đủ dữ liệu giá vé hoặc số lượng vé để tính chi phí mỗi người."
        rng = _fmt_range(pp_lo, pp_hi)
        ans = f"Giá vé di chuyển {dir_label} mỗi người: {rng}."
        if pp_has_unknown or pp_hi is None:
            ans += " Còn chặng chưa xác định giới hạn trên."
        if notes:
            ans += " " + " ".join(notes)
        return ans

    # Group scope (or show_both for "Giá vé xe chiều đi bao nhiêu?")
    if not grp_known_any and not pp_known_any:
        return f"Đã có thông tin phương tiện {dir_label} nhưng chưa có dữ liệu giá vé."

    parts: list[str] = []
    if show_both and pp_known_any:
        parts.append(f"Giá vé {dir_label} mỗi người: {_fmt_range(pp_lo, pp_hi)}.")
    if grp_known_any:
        parts.append(f"Chi phí di chuyển {dir_label} cả nhóm: {_fmt_range(grp_lo, grp_hi)}.")
    if grp_has_unknown or grp_hi is None:
        parts.append("Còn chặng chưa xác định đủ giá tối đa.")
    if notes:
        parts.extend(notes)
    return " ".join(parts)


def _accommodation_cost_answer(snapshot: Snapshot, trip_id: str, unit_scope: str) -> str:
    """Compute accommodation cost strictly respecting group/per-person/per-room/per-night & missing data (R02 & R04)."""
    if snapshot.get("accommodation_required") is False:
        return "Chuyến đi này không cần lưu trú nên không phát sinh chi phí phòng."

    all_stays = _rows(snapshot, "accommodations", trip_id)
    active = [s for s in all_stays if str(s.get("booking_status") or "").upper() != "CANCELLED"]
    cancelled = [s for s in all_stays if str(s.get("booking_status") or "").upper() == "CANCELLED"]

    if not active:
        if cancelled:
            return "Tất cả mục lưu trú đều đã hủy; hiện chưa có chi phí lưu trú đang áp dụng."
        return "Chuyến đi chưa có thông tin lưu trú để tính chi phí."

    grp_lo = Decimal(0)
    grp_hi: Decimal | None = Decimal(0)
    known_any = False
    has_unknown = False
    has_lower = False
    total_rooms = 0
    total_nights = 0
    for stay in active:
        tc = _parse_dec(stay.get("total_cost"))
        t_min = _parse_dec(stay.get("total_cost_min"))
        t_max = _parse_dec(stay.get("total_cost_max"))
        c_status = str(stay.get("cost_status") or "").upper()
        rc = stay.get("unit_count") if stay.get("pricing_mode") == "PER_WHOLE_UNIT_PER_NIGHT" else stay.get("room_count")
        if isinstance(rc, int) and not isinstance(rc, bool) and rc >= 1:
            total_rooms += rc
        ng = stay.get("nights")
        if isinstance(ng, int) and not isinstance(ng, bool) and ng >= 1:
            total_nights += ng

        if tc is not None:
            known_any = True
            grp_lo += tc
            if grp_hi is not None:
                grp_hi += tc
        elif t_min is not None and t_max is not None:
            known_any = True
            grp_lo += t_min
            if grp_hi is not None:
                grp_hi += t_max
        elif t_min is not None and t_max is None and c_status == "LOWER_BOUND":
            known_any = True
            has_lower = True
            grp_lo += t_min
            grp_hi = None
        else:
            has_unknown = True
            grp_hi = None

    if not known_any:
        return "Đã có thông tin lưu trú nhưng chưa đủ dữ liệu giá phòng hoặc sức chứa để tính chi phí lưu trú."

    if unit_scope == "per_person":
        party = _party_size_opt(snapshot, trip_id)
        if party is None or party <= 0:
            return "Chưa xác định được số lượng khách của nhóm để tính bình quân chi phí phòng mỗi người."
        p_dec = Decimal(party)
        pp_lo = (grp_lo / p_dec).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        pp_hi = (grp_hi / p_dec).quantize(Decimal("1"), rounding=ROUND_HALF_UP) if grp_hi is not None else None
        ans = f"Chi phí lưu trú bình quân dự kiến mỗi người ({party} người): {_fmt_range(pp_lo, pp_hi)} (ước tính chia đều, chưa phải công nợ thực tế)."
        if has_unknown or has_lower or pp_hi is None:
            ans += " Còn khoản lưu trú chưa xác định giới hạn trên."
        return ans

    if unit_scope == "per_room":
        if total_rooms <= 0:
            return "Chưa xác định được số phòng để tính chi phí mỗi phòng."
        r_dec = Decimal(total_rooms)
        pr_lo = (grp_lo / r_dec).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        pr_hi = (grp_hi / r_dec).quantize(Decimal("1"), rounding=ROUND_HALF_UP) if grp_hi is not None else None
        return f"Chi phí lưu trú bình quân mỗi phòng ({total_rooms} phòng): {_fmt_range(pr_lo, pr_hi)}."

    if unit_scope == "per_night":
        if total_nights <= 0:
            return "Chưa xác định được số đêm để tính chi phí mỗi đêm."
        n_dec = Decimal(total_nights)
        pn_lo = (grp_lo / n_dec).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        pn_hi = (grp_hi / n_dec).quantize(Decimal("1"), rounding=ROUND_HALF_UP) if grp_hi is not None else None
        return f"Chi phí lưu trú mỗi đêm ({total_nights} đêm): {_fmt_range(pn_lo, pn_hi)}."

    ans = f"Chi phí lưu trú dự kiến cả nhóm: {_fmt_range(grp_lo, grp_hi)}."
    if has_unknown or has_lower or grp_hi is None:
        ans += " Còn mục lưu trú chưa xác định giới hạn trên hoặc chưa đủ dữ liệu."
    return ans


def _budget_answer(snapshot: Snapshot, trip_id: str, question: str, text: str) -> str:
    """Analyze (cost category x direction x unit target) before answering (BE061-R02 & BE06.1-R R02/R04)."""
    # Determine all 3 dimensions upfront (NO premature returns!)
    direction = _direction(text, snapshot, question=question)

    if _has(text, *_PER_PERSON_PHRASES):
        unit_scope = "per_person"
    elif _has(text, "moi phong", "1 phong", "mot phong"):
        unit_scope = "per_room"
    elif _has(text, "moi dem", "1 dem", "mot dem"):
        unit_scope = "per_night"
    else:
        unit_scope = "group"

    ask_transport = (
        _has(text, "tien xe", "chi phi di chuyen", "di chuyen", "xe hai chieu", "khu hoi", "gia ve", "tien ve", "ve xe", "ve may bay", "ve tau")
        or (direction is not None and _has(text, "xe", "ve", "chuyen", "di chuyen", "tra bao nhieu", "bao nhieu"))
    )
    ask_accommodation = _has(text, "tien phong", "tien homestay", "tien khach san", "tien luu tru", "chi phi luu tru", "gia phong", "homestay", "khach san")
    ask_actual = _has(text, "da chi", "da tieu", "chi thuc te", "thuc chi") and not _has(text, "du kien", "du toan", "tong chi phi")

    # Route focused transport / accommodation cost queries first using full 3D scope!
    if ask_transport and not ask_accommodation:
        show_both = unit_scope == "group" and _has(text, "gia ve")
        return _transport_cost_answer(snapshot, trip_id, direction, unit_scope, show_both=show_both)

    if ask_accommodation and not ask_transport:
        return _accommodation_cost_answer(snapshot, trip_id, unit_scope)

    budget = snapshot.get("budget_summary")
    if not isinstance(budget, Mapping):
        return "TripWise chưa có dữ liệu ngân sách hoặc chi phí cho chuyến này."

    total_budget = _parse_dec(budget.get("total_budget"))
    actual = _parse_dec(budget.get("actual_expenses_total"))
    est_min = _parse_dec(budget.get("estimated_min_total"))
    est_max = _parse_dec(budget.get("estimated_max_total"))
    known_est = _parse_dec(budget.get("known_estimated_total"))
    legacy_rem = _parse_dec(budget.get("remaining_budget"))

    reserves_obj = budget.get("budget_reserves")
    if not isinstance(reserves_obj, Mapping):
        snap_res = snapshot.get("budget_reserves")
        reserves_obj = snap_res if isinstance(snap_res, Mapping) else None
    meal_res = _parse_dec(budget.get("meal_reserve_vnd"))
    local_res = _parse_dec(budget.get("local_transport_reserve_vnd"))
    cont_res = _parse_dec(budget.get("contingency_reserve_vnd"))
    total_res = _parse_dec(budget.get("total_reserves_vnd"))
    exp_min = _parse_dec(budget.get("expected_expenditure_min_total"))
    exp_max = _parse_dec(budget.get("expected_expenditure_max_total"))
    exp_known = _parse_dec(budget.get("expected_expenditure_total"))
    alloc_min = _parse_dec(budget.get("allocated_budget_min_total"))
    alloc_max = _parse_dec(budget.get("allocated_budget_max_total"))
    meal_mode = str(budget.get("meal_accounting_mode") or "").upper() or None
    has_reserves = isinstance(reserves_obj, Mapping) or (total_res is not None and total_res > 0)

    has_unknown = budget.get("has_unknown_costs") is True
    has_lower_bound = budget.get("has_lower_bound_costs") is True
    within_certain = budget.get("within_budget_certain")
    status_msg = budget.get("budget_status_message")

    # R04: Check whether trip actually has ANY active cost-bearing records (legacy empty trip != free!)
    active_transports = [l for l in _rows(snapshot, "transportation", trip_id) if str(l.get("booking_status") or "").upper() != "CANCELLED"]
    active_stays = [s for s in _rows(snapshot, "accommodations", trip_id) if str(s.get("booking_status") or "").upper() != "CANCELLED"]
    has_itinerary = any(bool(_rows(day, "items", trip_id)) for day in _rows(snapshot, "days", trip_id))
    has_legacy_totals = (
        est_min is None
        and (legacy_rem is not None or known_est is not None)
        and (
            (legacy_rem is not None and total_budget is not None and legacy_rem != total_budget)
            or (known_est is not None and known_est > 0)
            or has_unknown
        )
    )
    trip_has_no_cost_data = not (active_transports or active_stays or has_itinerary or has_legacy_totals or has_reserves)

    # Focused actual expenses query
    if ask_actual:
        parts: list[str] = []
        if actual is not None:
            parts.append(f"Đã chi thực tế: {_fmt_vnd(actual)}.")
        if total_budget is not None and actual is not None:
            parts.append(f"Còn lại theo thực chi: {_fmt_vnd(total_budget - actual)} (ngân sách ban đầu: {_fmt_vnd(total_budget)}).")
        return " ".join(parts) if parts else "TripWise chưa có dữ liệu chi tiêu thực tế cho chuyến này."

    # Focused whole-trip per-person query ("Mỗi người bao nhiêu tiền?", "Mỗi đứa bao nhiêu?")
    if unit_scope == "per_person":
        if trip_has_no_cost_data:
            return "Chuyến đi chưa có dữ liệu lịch trình, phương tiện hoặc lưu trú để tính chi phí bình quân mỗi người."
        party = _party_size_opt(snapshot, trip_id)
        if party is None or party <= 0:
            return "Chưa xác định được số lượng thành viên để tính chi phí bình quân mỗi người."
        p_dec = Decimal(party)
        if has_reserves:
            eff_exp_min = exp_min if exp_min is not None else exp_known
            eff_exp_max = None if (has_unknown or has_lower_bound) else exp_max
            eff_alloc_min = alloc_min if alloc_min is not None else est_min
            eff_alloc_max = None if (has_unknown or has_lower_bound) else (alloc_max if alloc_max is not None else est_max)
            exp_pp_auth = _parse_dec(budget.get("expected_per_person"))
            alloc_pp_auth = _parse_dec(budget.get("allocated_per_person"))

            pp_parts: list[str] = []
            if eff_exp_min is not None:
                if eff_exp_max is not None and eff_exp_max == eff_exp_min and exp_pp_auth is not None:
                    exp_pp_lo = exp_pp_auth
                    exp_pp_hi: Decimal | None = exp_pp_auth
                else:
                    exp_pp_lo = (eff_exp_min / p_dec).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                    exp_pp_hi = (
                        (eff_exp_max / p_dec).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                        if eff_exp_max is not None
                        else None
                    )
                pp_parts.append(
                    f"Chi tiêu dự kiến bình quân mỗi người ({party} người, chưa gồm dự phòng): {_fmt_range(exp_pp_lo, exp_pp_hi)}."
                )
            elif exp_pp_auth is not None:
                pp_parts.append(
                    f"Chi tiêu dự kiến bình quân mỗi người ({party} người, chưa gồm dự phòng): {_fmt_vnd(exp_pp_auth)}."
                )

            if eff_alloc_min is not None:
                if eff_alloc_max is not None and eff_alloc_max == eff_alloc_min and alloc_pp_auth is not None:
                    alloc_pp_lo = alloc_pp_auth
                    alloc_pp_hi: Decimal | None = alloc_pp_auth
                else:
                    alloc_pp_lo = (eff_alloc_min / p_dec).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                    alloc_pp_hi = (
                        (eff_alloc_max / p_dec).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                        if eff_alloc_max is not None
                        else None
                    )
                pp_parts.append(
                    f"Phân bổ ngân sách bình quân mỗi người (gồm dự phòng): {_fmt_range(alloc_pp_lo, alloc_pp_hi)}."
                )
            elif alloc_pp_auth is not None:
                pp_parts.append(
                    f"Phân bổ ngân sách bình quân mỗi người (gồm dự phòng): {_fmt_vnd(alloc_pp_auth)}."
                )

            if not pp_parts:
                return "TripWise chưa đủ dữ liệu để tính chi phí mỗi người cho chuyến này."
            if meal_mode == "ENVELOPE_MAX":
                pp_parts.append("Quỹ ăn uống áp dụng chế độ gộp đồ ăn trong lịch (không cộng trùng).")
            elif meal_mode == "ADDITIVE":
                pp_parts.append("Quỹ ăn uống áp dụng chế độ cộng thêm ngoài lịch trình.")
            if within_certain is False:
                pp_parts.append("Tổng phân bổ tối thiểu chắc chắn vượt ngân sách chuyến đi.")
            elif has_unknown or has_lower_bound or eff_alloc_max is None:
                pp_parts.append("Còn khoản chi phí chưa xác định hoặc cận dưới nên đây chưa phải tổng cuối cùng.")
            return " ".join(pp_parts)

        if est_min is not None:
            pp_min = (est_min / p_dec).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            pp_max = (est_max / p_dec).quantize(Decimal("1"), rounding=ROUND_HALF_UP) if (est_max is not None and not has_unknown and not has_lower_bound) else None
            ans = f"Chi phí dự kiến bình quân mỗi người ({party} người): {_fmt_range(pp_min, pp_max)}."
        elif known_est is not None:
            pp = (known_est / p_dec).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            ans = f"Chi phí đã biết bình quân mỗi người ({party} người): {_fmt_vnd(pp)}."
        else:
            return "TripWise chưa đủ dữ liệu để tính chi phí mỗi người cho chuyến này."
        if within_certain is False:
            ans += " Chi phí tối thiểu chắc chắn vượt ngân sách chuyến đi."
        elif has_unknown or has_lower_bound or est_max is None:
            ans += " Còn khoản chi phí chưa xác định nên đây chưa phải tổng cuối cùng."
        return ans

    # R04 D01/D08/D10: Completely empty trip (or all logistics cancelled & no itinerary) -> NEVER report 0 VND projected or guaranteed fit!
    if trip_has_no_cost_data:
        parts = []
        if total_budget is not None:
            parts.append(f"Ngân sách ban đầu: {_fmt_vnd(total_budget)}.")
        if actual is not None:
            parts.append(f"Đã chi thực tế: {_fmt_vnd(actual)}.")
            if total_budget is not None:
                parts.append(f"Còn lại theo thực chi: {_fmt_vnd(total_budget - actual)}.")
        parts.append(
            "Chuyến đi chưa có dữ liệu phương tiện, lưu trú hoặc hoạt động để lập dự toán chi phí, "
            "nên chưa thể khẳng định còn đủ ngân sách theo dự toán."
        )
        return " ".join(parts)

    # General whole-trip budget / remaining / over-budget query (BE061-R02 + Phase D-R3 budget_reserves clarity!)
    parts = []
    if total_budget is not None:
        parts.append(f"Ngân sách ban đầu: {_fmt_vnd(total_budget)}.")

    if has_reserves:
        eff_exp_min = exp_min if exp_min is not None else exp_known
        eff_exp_max = exp_max
        eff_alloc_min = alloc_min if alloc_min is not None else est_min
        eff_alloc_max = alloc_max if alloc_max is not None else est_max
        if eff_exp_min is not None:
            if eff_exp_max is not None and not has_unknown and not has_lower_bound:
                parts.append(f"Chi tiêu dự kiến (chưa gồm dự phòng): {_fmt_range(eff_exp_min, eff_exp_max)}.")
            else:
                parts.append(f"Chi tiêu dự kiến tối thiểu (chưa gồm dự phòng): {_fmt_vnd(eff_exp_min)}.")
        if eff_alloc_min is not None:
            if eff_alloc_max is not None and not has_unknown and not has_lower_bound:
                parts.append(f"Tổng phân bổ ngân sách (gồm dự phòng): {_fmt_range(eff_alloc_min, eff_alloc_max)}.")
            else:
                parts.append(
                    f"Tổng phân bổ ngân sách tối thiểu (gồm dự phòng): {_fmt_vnd(eff_alloc_min)} "
                    "(chưa xác định giới hạn trên do còn khoản chưa rõ giá/cận dưới)."
                )
        res_details: list[str] = []
        if meal_res is not None:
            mode_note = (
                "gộp đồ ăn trong lịch, không cộng trùng"
                if meal_mode == "ENVELOPE_MAX"
                else ("cộng thêm ngoài lịch" if meal_mode == "ADDITIVE" else "")
            )
            res_details.append(f"ăn uống {_fmt_vnd(meal_res)}" + (f" ({mode_note})" if mode_note else ""))
        if local_res is not None:
            res_details.append(f"di chuyển nội thành {_fmt_vnd(local_res)}")
        if cont_res is not None:
            res_details.append(f"dự phòng {_fmt_vnd(cont_res)}")
        if res_details:
            parts.append("Khoản dự trù: " + ", ".join(res_details) + ".")
    elif est_min is not None:
        if est_max is not None and not has_unknown and not has_lower_bound:
            parts.append(f"Chi phí dự kiến: {_fmt_range(est_min, est_max)}.")
        else:
            parts.append(
                f"Chi phí dự kiến tối thiểu: {_fmt_vnd(est_min)} "
                "(chưa xác định giới hạn trên do còn khoản chưa rõ giá/cận dưới)."
            )
    elif known_est is not None:
        parts.append(f"Chi phí dự kiến đã biết: {_fmt_vnd(known_est)}.")

    if actual is not None:
        parts.append(f"Đã chi thực tế: {_fmt_vnd(actual)}.")

    if total_budget is not None:
        rem_label = "Còn lại cho hoạt động theo dự toán" if has_reserves else "Còn lại theo dự toán"
        if est_min is not None and est_max is not None and not has_unknown and not has_lower_bound:
            rem_min = total_budget - est_max
            rem_max = total_budget - est_min
            if rem_min == rem_max:
                if rem_min >= 0:
                    parts.append(f"{rem_label}: {_fmt_vnd(rem_min)}.")
                else:
                    parts.append(f"Vượt ngân sách theo dự toán: {_fmt_vnd(-rem_min)}.")
            elif rem_min >= 0:
                parts.append(f"{rem_label}: {_fmt_vnd(rem_min)}–{_fmt_vnd(rem_max)}.")
            elif rem_max >= 0:
                parts.append(
                    f"{rem_label}: có thể dư tối đa {_fmt_vnd(rem_max)} hoặc vượt ngân sách tới {_fmt_vnd(-rem_min)}."
                )
            else:
                parts.append(
                    f"Vượt ngân sách theo dự toán ít nhất {_fmt_vnd(-rem_max)} (khoảng vượt {_fmt_vnd(-rem_max)}–{_fmt_vnd(-rem_min)})."
                )
        elif est_min is not None and (est_max is None or has_unknown or has_lower_bound):
            if est_min > total_budget:
                parts.append(
                    f"Chi phí tối thiểu đã chắc chắn vượt ngân sách ít nhất {_fmt_vnd(est_min - total_budget)} "
                    "(chưa tính các khoản chưa xác định)."
                )
            elif within_certain is False:
                parts.append(
                    f"Chi phí dự kiến vượt trên {_fmt_vnd(est_min)}, chắc chắn vượt ngân sách {_fmt_vnd(total_budget)}."
                )
            else:
                parts.append(
                    f"{rem_label} tối đa {_fmt_vnd(total_budget - est_min)}; "
                    "chưa thể xác định mức còn lại tối thiểu vì còn khoản chi phí chưa xác định."
                )
        elif legacy_rem is not None:
            parts.append(f"{rem_label}: {_fmt_vnd(legacy_rem)}.")

        if actual is not None:
            parts.append(f"Còn lại theo thực chi: {_fmt_vnd(total_budget - actual)}.")

    if isinstance(status_msg, str) and status_msg.strip():
        parts.append(status_msg.strip())
    elif has_unknown:
        parts.append("Còn khoản chưa có chi phí; số tiền còn lại chỉ là dự toán.")

    if not parts:
        return "TripWise chưa có số liệu ngân sách cho chuyến này."
    return " ".join(parts)


# ==============================================================================
# BE06.1-R R01 — TIME-AWARE TIMELINE & NEXT ACTIVITY
# ==============================================================================

@dataclass
class _TimelineEntry:
    start_dt: datetime
    end_dt: datetime
    title: str
    kind: Literal["fixed_event", "item"]
    status: str
    event_id: str | None = None


def _parse_day_clock(day_d: date, hhmm: Any) -> datetime | None:
    if not isinstance(hhmm, str):
        return None
    val = hhmm.strip()
    if val == "24:00":
        return datetime.combine(day_d + timedelta(days=1), time.min, tzinfo=_LOCAL_TZ)
    m = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", val)
    if not m:
        return None
    return datetime.combine(day_d, time(int(m.group(1)), int(m.group(2))), tzinfo=_LOCAL_TZ)


def _resolve_day_date(day: Snapshot, trip_start: date | None) -> date | None:
    raw = day.get("date")
    if isinstance(raw, str) and len(raw) >= 10:
        try:
            return date.fromisoformat(raw[:10])
        except ValueError:
            pass
    num = day.get("day_number")
    if trip_start is not None and type(num) is int and num >= 1:
        return trip_start + timedelta(days=num - 1)
    return None


def _build_trip_timeline(snapshot: Snapshot, trip_id: str) -> list[_TimelineEntry]:
    """Build deduplicated, timezone-aware chronological timeline across all trip days (merging overnight events)."""
    trip_start: date | None = None
    raw_start = snapshot.get("start_date")
    if isinstance(raw_start, str) and len(raw_start) >= 10:
        try:
            trip_start = date.fromisoformat(raw_start[:10])
        except ValueError:
            trip_start = None

    entries: list[_TimelineEntry] = []
    by_event_id: dict[str, _TimelineEntry] = {}

    for day in _rows(snapshot, "days", trip_id):
        day_d = _resolve_day_date(day, trip_start)
        if day_d is None:
            continue

        for ev in _rows(day, "fixed_events", trip_id):
            ev_id = str(ev["event_id"]) if isinstance(ev.get("event_id"), str) and ev.get("event_id") else None
            title = _label(ev, "title")
            loc = ev.get("location_name")
            if loc and _normalize(str(loc)) not in _normalize(title):
                title = f"{title} – {loc}"

            s_dt = _parse_local_dt(ev.get("start_at"))
            e_dt = _parse_local_dt(ev.get("end_at"))

            if s_dt is not None and e_dt is not None and e_dt >= s_dt:
                if ev_id and ev_id in by_event_id:
                    continue  # Overnight continuation shares same event_id & full [start_at, end_at]
                entry = _TimelineEntry(start_dt=s_dt, end_dt=e_dt, title=title, kind="fixed_event", status="SCHEDULED", event_id=ev_id)
                entries.append(entry)
                if ev_id:
                    by_event_id[ev_id] = entry
                continue

            # Fallback when only start_time / end_time strings exist
            s_clock = _parse_day_clock(day_d, ev.get("start_time"))
            e_clock = _parse_day_clock(day_d, ev.get("end_time"))
            if s_clock is None:
                continue
            if e_clock is None or e_clock < s_clock:
                e_clock = s_clock
            if ev_id and ev_id in by_event_id and ev.get("is_continuation"):
                prev = by_event_id[ev_id]
                if e_clock > prev.end_dt:
                    prev.end_dt = e_clock
                continue
            entry = _TimelineEntry(start_dt=s_clock, end_dt=e_clock, title=title, kind="fixed_event", status="SCHEDULED", event_id=ev_id)
            entries.append(entry)
            if ev_id:
                by_event_id[ev_id] = entry

        for item in _rows(day, "items", trip_id):
            st = str(item.get("status") or "PENDING").upper()
            if st in ("COMPLETED", "SKIPPED", "CANCELLED", "CANCELED"):
                continue
            s_clock = _parse_day_clock(day_d, item.get("start_time"))
            if s_clock is None:
                continue
            e_clock = _parse_day_clock(day_d, item.get("end_time"))
            if e_clock is None or e_clock < s_clock:
                e_clock = s_clock + timedelta(minutes=60)
            title = _label(item, "place_name", "name")
            entries.append(_TimelineEntry(start_dt=s_clock, end_dt=e_clock, title=title, kind="item", status=st))

    entries.sort(key=lambda e: (e.start_dt, e.end_dt, e.title))
    return entries


def _fmt_timeline_entry(entry: _TimelineEntry, ref_date: date) -> str:
    if entry.start_dt.date() != entry.end_dt.date():
        span = f"{entry.start_dt.strftime('%H:%M ngày %d/%m')}–{entry.end_dt.strftime('%H:%M ngày %d/%m/%Y')}"
    elif entry.start_dt.date() != ref_date:
        span = f"{entry.start_dt.strftime('%H:%M')}–{entry.end_dt.strftime('%H:%M')} (ngày {entry.start_dt.strftime('%d/%m/%Y')})"
    else:
        span = f"{entry.start_dt.strftime('%H:%M')}–{entry.end_dt.strftime('%H:%M')}"
    return f"{span} – {entry.title}"


def _next_activity_answer(snapshot: Snapshot, trip_id: str, local_now: datetime) -> str:
    """Answer 'Hoạt động tiếp theo là gì?' using server-side Asia/Ho_Chi_Minh datetime (BE06.1-R R01)."""
    if str(snapshot.get("trip_status") or "").upper() == "COMPLETED":
        return "Chuyến đi đã kết thúc; không còn hoạt động tiếp theo nào trong lịch trình."

    entries = _build_trip_timeline(snapshot, trip_id)

    trip_start: date | None = None
    trip_end: date | None = None
    for attr_key, target in (("start_date", "start"), ("end_date", "end")):
        raw = snapshot.get(attr_key)
        if isinstance(raw, str) and len(raw) >= 10:
            try:
                parsed = date.fromisoformat(raw[:10])
                if target == "start":
                    trip_start = parsed
                else:
                    trip_end = parsed
            except ValueError:
                pass

    # Ongoing: half-open [start_dt, end_dt) (or instantaneous start_dt == end_dt == local_now)
    ongoing = [
        e for e in entries
        if (e.start_dt <= local_now < e.end_dt) or (e.start_dt == e.end_dt == local_now)
    ]
    upcoming = [e for e in entries if e.start_dt > local_now]

    # T09: Trip has ended
    if not ongoing and not upcoming:
        if trip_end is not None and local_now.date() >= trip_end:
            return "Chuyến đi đã kết thúc; không còn hoạt động tiếp theo nào trong lịch trình."
        if entries:
            return "Các hoạt động đã lưu đều đã kết thúc hoặc hoàn thành; không còn hoạt động tiếp theo."
        return "Chưa có hoạt động tiếp theo nào được lưu trong lịch trình."

    # T12: Before trip starts
    if not ongoing and trip_start is not None and local_now.date() < trip_start and upcoming:
        nxt = upcoming[0]
        return (
            f"Chuyến đi chưa bắt đầu (từ ngày {trip_start.strftime('%d/%m/%Y')}). "
            f"Hoạt động đầu tiên sắp tới: {_fmt_timeline_entry(nxt, local_now.date())}."
        )

    # T02, T03, T04, T11: Currently ongoing activity + next upcoming activity
    if ongoing:
        cur = ongoing[0]
        msg = f"Hiện đang diễn ra: {_fmt_timeline_entry(cur, local_now.date())}."
        if upcoming:
            nxt = upcoming[0]
            msg += f" Hoạt động tiếp theo: {_fmt_timeline_entry(nxt, local_now.date())}."
        else:
            msg += " Sau hoạt động này không còn hoạt động nào khác trong lịch trình."
        return msg

    # T01, T05, T06, T07, T08: Nothing ongoing right now, pick earliest upcoming event
    nxt = upcoming[0]
    today_d = local_now.date()
    if nxt.start_dt.date() == today_d:
        return f"Hoạt động tiếp theo hôm nay: {_fmt_timeline_entry(nxt, today_d)}."
    if nxt.start_dt.date() == today_d + timedelta(days=1):
        return (
            f"Hôm nay không còn hoạt động nào. Hoạt động tiếp theo vào ngày mai "
            f"({nxt.start_dt.strftime('%d/%m/%Y')}): {_fmt_timeline_entry(nxt, nxt.start_dt.date())}."
        )
    return (
        f"Hôm nay không còn hoạt động nào. Hoạt động tiếp theo vào ngày "
        f"{nxt.start_dt.strftime('%d/%m/%Y')}: {_fmt_timeline_entry(nxt, nxt.start_dt.date())}."
    )


def _day_for_date(snapshot: Snapshot, trip_id: str, target_date: date) -> list[Snapshot]:
    """Select the local date from the snapshot without assigning dates to other trips."""
    try:
        start = date.fromisoformat(str(snapshot.get("start_date"))[:10])
    except ValueError:
        start = None
    result = []
    for day in _rows(snapshot, "days", trip_id):
        number = day.get("day_number")
        if day.get("date") is not None:
            matches = str(day["date"]) == target_date.isoformat()
        else:
            matches = start is not None and type(number) is int and number == (target_date - start).days + 1
        if matches:
            result.append(day)
    return result


def _day_for_number(snapshot: Snapshot, trip_id: str, day_number: int) -> list[Snapshot]:
    return [day for day in _rows(snapshot, "days", trip_id) if day.get("day_number") == day_number]


def _today_items(snapshot: Snapshot, trip_id: str, today: date) -> list[Snapshot]:
    """Return real itinerary items for check-in; fixed events do not count."""
    return sorted(
        (item for day in _day_for_date(snapshot, trip_id, today) for item in _rows(day, "items", trip_id)),
        key=lambda item: str(item.get("start_time") or ""),
    )


def _format_day_timeline(days: list[Snapshot], trip_id: str) -> list[tuple[str, str]]:
    timeline: list[tuple[str, str]] = []
    for day in days:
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
    return timeline


def _trip_day_status_answer(snapshot: Snapshot, trip_id: str, local_now: datetime) -> str:
    """Answer 'Hôm nay là ngày thứ mấy?' using authoritative local dates and trip status."""
    trip_start: date | None = None
    trip_end: date | None = None
    for attr_key, target in (("start_date", "start"), ("end_date", "end")):
        raw = snapshot.get(attr_key)
        if isinstance(raw, str) and len(raw) >= 10:
            try:
                parsed = date.fromisoformat(raw[:10])
                if target == "start":
                    trip_start = parsed
                else:
                    trip_end = parsed
            except ValueError:
                pass
    today = local_now.date()
    if str(snapshot.get("trip_status") or "").upper() == "COMPLETED":
        return "Chuyến đi đã kết thúc."
    if trip_start is None or trip_end is None or trip_end < trip_start:
        return "Chưa đủ thông tin ngày bắt đầu và kết thúc của chuyến đi."
    total_days = (trip_end - trip_start).days + 1
    if today < trip_start:
        return (
            f"Chuyến đi chưa bắt đầu (khởi hành ngày {trip_start.strftime('%d/%m/%Y')}, "
            f"tổng {total_days} ngày)."
        )
    if today > trip_end:
        return f"Chuyến đi đã kết thúc (từ {trip_start.strftime('%d/%m/%Y')} đến {trip_end.strftime('%d/%m/%Y')})."
    day_num = (today - trip_start).days + 1
    return f"Hôm nay là ngày {day_num}/{total_days} của chuyến đi ({today.strftime('%d/%m/%Y')})."


def _remaining_today_answer(snapshot: Snapshot, trip_id: str, local_now: datetime) -> str:
    """List ongoing (including cross-midnight overnight) and remaining upcoming events intersecting today."""
    if str(snapshot.get("trip_status") or "").upper() == "COMPLETED":
        return "Chuyến đi đã kết thúc; không còn hoạt động nào trong lịch trình."
    today = local_now.date()
    entries = _build_trip_timeline(snapshot, trip_id)
    remaining = [
        e for e in entries
        if (
            (e.start_dt <= local_now < e.end_dt)
            or (e.start_dt == e.end_dt == local_now)
            or (e.start_dt.date() == today and e.start_dt > local_now)
        )
    ]
    if not remaining:
        return "Hôm nay không còn hoạt động nào trong lịch trình còn lại."
    return "Lịch trình còn lại hôm nay: " + "; ".join(_fmt_timeline_entry(e, today) for e in remaining) + "."


def _itinerary_answer(snapshot: Snapshot, trip_id: str, text: str, local_now: datetime) -> str:
    """Show fixed events and visits together in local time, supporting today, tomorrow, day N, current day, remaining today, and next stop."""
    today = local_now.date()
    day_match = re.search(r"\bngay\s+(\d+)\b", text)

    if _has(text, "ngay thu may", "dang o ngay", "ngay may"):
        return _trip_day_status_answer(snapshot, trip_id, local_now)

    if _has(text, "con lai") and _has(text, "lich", "hoat dong", "hom nay"):
        return _remaining_today_answer(snapshot, trip_id, local_now)

    if _is_tomorrow_query(text):
        target = today + timedelta(days=1)
        timeline = _format_day_timeline(_day_for_date(snapshot, trip_id, target), trip_id)
        if timeline:
            return f"Lịch ngày mai ({target.strftime('%d/%m/%Y')}): " + "; ".join(lbl for _, lbl in timeline) + "."
        return f"Chưa có hoạt động nào được lưu cho ngày mai ({target.strftime('%d/%m/%Y')})."

    if day_match:
        d_num = int(day_match.group(1))
        timeline = _format_day_timeline(_day_for_number(snapshot, trip_id, d_num), trip_id)
        if timeline:
            return f"Lịch ngày {d_num}: " + "; ".join(lbl for _, lbl in timeline) + "."
        return f"Chưa có hoạt động nào được lưu cho ngày {d_num}."

    if _has(text, "tiep theo", "sap toi"):
        return _next_activity_answer(snapshot, trip_id, local_now)

    timeline = _format_day_timeline(_day_for_date(snapshot, trip_id, today), trip_id)
    return "; ".join(label for _, label in timeline) + "." if timeline else "Chưa có hoạt động nào được lưu cho hôm nay."


def _notice_answer(
    snapshot: Snapshot, trip_id: str, *, weather_only: bool = False, lodging_only: bool = False,
) -> AssistantAnswer:
    """Explain current notices and expose only existing confirmed evidence for proposals."""
    ongoing: list[str] = []
    proposals: list[AssistantProposal] = []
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
        if (
            action.get("trip_id", trip_id) != trip_id
            or action.get("resolved")
            or action.get("dismissed")
            or row.get("resolved")
            or row.get("dismissed")
        ):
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
        if (
            action.get("verified") is True
            and isinstance(item_id, str)
            and item_id in items
            and isinstance(replacement, str)
            and replacement
            and notice_id is not None
        ):
            proposals.append(AssistantProposal(
                trip_id=trip_id,
                notice_id=str(notice_id),
                item_id=item_id,
                replacement_place_id=replacement,
                requires_confirmation=True,
            ))
    unavailable = (
        "Chưa có dữ liệu cảnh báo thời tiết tại nơi lưu trú đã lưu." if lodging_only else
        "Chưa có dữ liệu cảnh báo thời tiết cho chuyến này." if weather_only else
        "Chưa có cảnh báo đang mở trong dữ liệu chuyến này."
    )
    answer = " ".join(ongoing[:4]) if ongoing else unavailable
    if proposals:
        answer += " Người có quyền cần xác nhận trước khi lịch thay đổi."
    return AssistantAnswer(answer=answer, proposals=proposals, reminders=ongoing[:4])


def _resolve_current_datetime(snapshot: Snapshot, *, today: date | None, now: datetime | None) -> datetime:
    """Resolve authoritative Asia/Ho_Chi_Minh datetime while staying backward-compatible with today-only callers."""
    if now is not None:
        return now.astimezone(_LOCAL_TZ) if now.tzinfo is not None else now.replace(tzinfo=_LOCAL_TZ)
    snap_now = _parse_local_dt(snapshot.get("current_time"))
    if snap_now is not None:
        return snap_now
    if today is not None:
        return datetime.combine(today, time.min, tzinfo=_LOCAL_TZ)
    return datetime.now(_LOCAL_TZ)


async def answer_trip_question(
    trip_id: str,
    user_id: str,
    question: str,
    load_snapshot: LoadSnapshot,
    *,
    today: date | None = None,
    now: datetime | None = None,
) -> AssistantAnswer:
    """Reload the trip for each question via a Backend loader that authorizes the caller.

    Snapshot collections use the Backend trip's days/items/fixed_events, checklist/checked,
    members/user_id, checkins/item_id/user_id, bookings/status, transportation, accommodations,
    budget_summary, and notices/action_payload.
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
    intent = _intent(question, kinds, snapshot)
    local_now = _resolve_current_datetime(snapshot, today=today, now=now)
    local_today = today or local_now.date()
    reminders: list[str] = []

    if intent == "write_request":
        answer = "TripWise chỉ đọc thông tin chuyến đi và không tự đặt vé, đặt phòng hay thay đổi lịch trình. Bạn cần tự xác nhận trong màn hình tương ứng."
    elif intent == "external_info":
        answer = (
            "TripWise chưa có lịch, giá hoặc tình trạng chỗ đã xác minh cho yêu cầu này. "
            "Bạn có thể kiểm tra trên trang chính thức của hãng vận chuyển hoặc nơi lưu trú."
        )
    elif intent == "booking":
        answer = _booking_answer(snapshot, trip_id, question, text, kinds)
    elif intent == "budget":
        answer = _budget_answer(snapshot, trip_id, question, text)
    elif intent in {"meeting", "transport"}:
        answer = _transport_answer(snapshot, trip_id, question, text, kinds, meeting=intent == "meeting")
    elif intent == "accommodation":
        answer = _accommodation_answer(snapshot, trip_id)
    elif intent == "checkin":
        day_items = _today_items(snapshot, trip_id, local_today)
        members = {
            member["user_id"]: member
            for member in _rows(snapshot, "members", trip_id)
            if isinstance(member.get("user_id"), str)
        }
        requested = snapshot.get("current_item_id")
        current = next((item for item in day_items if item.get("item_id") == requested), None) if requested else None
        if current is None and len(day_items) == 1 and requested is None:
            current = day_items[0]
        item_id = current.get("item_id") if current else None
        if not item_id or not members or not isinstance(snapshot.get("checkins"), (list, tuple)):
            answer = "Chưa đủ dữ liệu để xác định ai chưa check-in. Hãy chọn điểm cần xem trong lịch hôm nay."
        else:
            checked = {
                row.get("user_id") for row in _rows(snapshot, "checkins", trip_id)
                if row.get("item_id") == item_id and isinstance(row.get("user_id"), str)
            } & members.keys()
            missing = [
                _label(member, "full_name", "name", "display_name")
                for uid, member in members.items()
                if uid not in checked
            ]
            answer = f"{len(checked)}/{len(members)} thành viên đã check-in."
            if missing:
                answer += f" Còn {len(missing)} người chưa check-in: {', '.join(missing)}."
    elif intent == "checklist":
        checklist_rows = _rows(snapshot, "checklist", trip_id)
        pending_rows = [row for row in checklist_rows if row.get("checked") is False]
        pending = [_label(row, "label") for row in pending_rows]
        if pending:
            answer = _format_checklist_answer(pending_rows)
            reminders = pending
        elif not isinstance(snapshot.get("checklist"), (list, tuple)) or any(
            not isinstance(row.get("checked"), bool) for row in checklist_rows
        ):
            answer = "Chưa đủ thông tin về checklist của chuyến đi."
        else:
            answer = "Checklist không còn việc chưa xong."
    elif intent in {"notice", "weather"}:
        return _notice_answer(
            snapshot,
            trip_id,
            weather_only=intent == "weather",
            lodging_only=intent == "weather" and "lodging" in kinds,
        )
    elif intent == "itinerary":
        answer = _itinerary_answer(snapshot, trip_id, text, local_now)
    else:
        answer = "Bạn có thể hỏi lịch hôm nay, phương tiện, giờ tập trung, nơi lưu trú, đặt vé/phòng, ngân sách, checklist, check-in hoặc cảnh báo."

    return AssistantAnswer(answer=answer, proposals=[], reminders=reminders)
