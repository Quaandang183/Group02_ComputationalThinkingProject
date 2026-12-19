"""Semantic place cost engine using exact Decimal arithmetic (BE05.2 / BE05.2-R).

Reads ``price_metadata`` normalized by ``backend/app/database/seed.py`` and
falls back cleanly to legacy ``ticket_price`` ONLY when ``price_metadata`` is
absent. Never silently treats unknown-unit ranges or per-glass / per-item prices
as per-person attraction tickets.

Supported pricing models:
- ``ticket`` (exact/range per-person attraction ticket)
- ``estimated_per_person`` (food/cafe/activity estimated per person)
- ``per_room_per_night`` (ceil(party_size / room_capacity) * nights * rate, or explicit room_count)
- ``per_whole_unit_per_night`` (unit_count * nights * rate; NEVER multiplied by party_size)
- ``per_glass`` (per drink/glass/cocktail; multiplied ONLY when explicit quantity is given)
- ``per_item`` (per dish/portion/serving/item; multiplied ONLY when explicit quantity is given)
- ``lower_bound`` (preserves '>' or '>=' operator and min_total with max_total=None)
- ``free`` (exact Decimal('0'))
- ``unknown_unit`` (has reference price/range in catalog but unit is unknown; NEVER multiplied by party_size)
- ``unknown`` (no price info; never silently turned into 0)
"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Literal
from zoneinfo import ZoneInfo

from app.modules.planning.budget_planner import CENT

LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

PricingModel = Literal[
    "ticket",
    "estimated_per_person",
    "per_room_per_night",
    "per_whole_unit_per_night",
    "per_glass",
    "per_item",
    "lower_bound",
    "free",
    "unknown_unit",
    "unknown",
    "manual_override",
    "confirmed_booking",
]

PriceOperator = Literal["=", "range", ">", ">="]

_UNIT_ALIASES: dict[str, str] = {
    "ticket": "ticket",
    "per_ticket": "ticket",
    "per_person": "per_person",
    "person": "per_person",
    "per_guest": "per_person",
    "per_room_per_night": "per_room_per_night",
    "per_room_night": "per_room_per_night",
    "room_night": "per_room_per_night",
    "per_whole_unit_per_night": "per_whole_unit_per_night",
    "per_unit_night": "per_whole_unit_per_night",
    "whole_unit_night": "per_whole_unit_per_night",
    "per_glass": "per_glass",
    "glass": "per_glass",
    "per_drink": "per_glass",
    "per_cup": "per_glass",
    "per_item": "per_item",
    "item": "per_item",
    "per_dish": "per_item",
    "per_serving": "per_item",
    "per_portion": "per_item",
    "unknown": "unknown",
}

_GLASS_RE = re.compile(r"(?:/\s*|mỗi\s+)(?:ly|cốc|cocktail|tách|chai|lon)\b", re.IGNORECASE)
_ITEM_RE = re.compile(r"(?:/\s*|mỗi\s+)(?:món|suất|phần|tô|bát|đĩa|nồi|lẩu|combo|sản\s*phẩm|item|mục)\b", re.IGNORECASE)
_PERSON_RE = re.compile(r"(?:/\s*|mỗi\s+)(?:người|khách|pax|person|người\s*lớn)\b", re.IGNORECASE)
_TICKET_RE = re.compile(r"(?:/\s*vé\b|\bvé\s+(?:vào\s+cổng|tham\s+quan)\b)", re.IGNORECASE)
_WHOLE_UNIT_RE = re.compile(r"(?:nguyên\s+căn|/\s*căn|/\s*villa|/\s*bungalow)", re.IGNORECASE)
_ROOM_NIGHT_RE = re.compile(r"(?:/\s*phòng|/\s*đêm\b)", re.IGNORECASE)


def _read(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def to_decimal_money(value: Any) -> Decimal | None:
    """Convert numeric input to non-negative Decimal quantized to CENT; returns None if invalid/missing."""
    if value is None or isinstance(value, bool):
        return None
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not dec.is_finite() or dec < 0:
        return None
    return dec.quantize(CENT, rounding=ROUND_HALF_UP)


def format_vnd(amount: Decimal) -> str:
    """Format Decimal VND amount with dot thousands separators, e.g. ``3.500.000đ``."""
    rounded = int(amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return f"{rounded:,}đ".replace(",", ".")


def _coerce_local_date(value: date | datetime | str | None) -> date | None:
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


def compute_nights(
    checkin_at: date | datetime | str | None,
    checkout_at: date | datetime | str | None,
) -> int | None:
    """Calculate lodging nights strictly from actual check-in/check-out Vietnam calendar dates.

    Never assumes nights == trip days (correctly handles overnight outbound buses).
    """
    ci = _coerce_local_date(checkin_at)
    co = _coerce_local_date(checkout_at)
    if ci is None or co is None:
        return None
    diff = (co - ci).days
    return diff if diff >= 1 else None


def _normalize_unit(raw_unit: Any) -> str:
    if not isinstance(raw_unit, str):
        return "unknown"
    key = raw_unit.strip().lower()
    return _UNIT_ALIASES.get(key, key if key else "unknown")


def infer_unit_from_raw_text(raw_text: Any) -> str | None:
    """Infer an explicit price unit from raw_text ONLY when clear unit markers exist.

    Returns ``None`` when the text only states an amount/range with no unit marker.
    """
    if not isinstance(raw_text, str):
        return None
    text = raw_text.strip()
    if not text:
        return None
    if _WHOLE_UNIT_RE.search(text):
        return "per_whole_unit_per_night"
    if _ROOM_NIGHT_RE.search(text):
        return "per_room_per_night"
    if _GLASS_RE.search(text):
        return "per_glass"
    if _ITEM_RE.search(text):
        return "per_item"
    if _PERSON_RE.search(text):
        return "per_person"
    if _TICKET_RE.search(text):
        return "ticket"
    return None


@dataclass(frozen=True)
class PlaceCostEstimate:
    """Structured Decimal cost estimate for a place or stay."""

    pricing_model: PricingModel
    unit: str
    operator: PriceOperator | None
    known_exact: Decimal | None
    min_total: Decimal | None
    max_total: Decimal | None
    unit_price_min: Decimal | None
    unit_price_max: Decimal | None
    party_size: int
    rooms_needed: int | None = None
    units_needed: int | None = None
    nights: int | None = None
    quantity: int | None = None
    is_estimated: bool = False
    is_unknown: bool = False
    is_free: bool = False
    is_range: bool = False
    is_lower_bound: bool = False
    is_lodging_rate: bool = False
    insufficient_data_reason: str | None = None
    reference_text: str | None = None
    warnings: tuple[str, ...] = ()
    summary_vi: str = "Chưa có thông tin giá"

    def as_public_dict(self) -> dict[str, Any]:
        """Serialize into a JSON-safe optional metadata object for API responses."""
        return {
            "pricing_model": self.pricing_model,
            "unit": self.unit,
            "operator": self.operator,
            "known_exact": float(self.known_exact) if self.known_exact is not None else None,
            "min_total": float(self.min_total) if self.min_total is not None else None,
            "max_total": float(self.max_total) if self.max_total is not None else None,
            "unit_price_min": float(self.unit_price_min) if self.unit_price_min is not None else None,
            "unit_price_max": float(self.unit_price_max) if self.unit_price_max is not None else None,
            "rooms_needed": self.rooms_needed,
            "units_needed": self.units_needed,
            "nights": self.nights,
            "quantity": self.quantity,
            "is_estimated": self.is_estimated,
            "is_unknown": self.is_unknown,
            "is_free": self.is_free,
            "is_range": self.is_range,
            "is_lower_bound": self.is_lower_bound,
            "is_lodging_rate": self.is_lodging_rate,
            "insufficient_data_reason": self.insufficient_data_reason,
            "reference_text": self.reference_text,
            "warnings": list(self.warnings),
            "summary": self.summary_vi,
        }


def _positive_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 1:
        return value
    return None


def _extract_price_fields(place: Any) -> tuple[str, str, PriceOperator | None, Decimal | None, Decimal | None, str | None]:
    """Read normalized (price_type, unit, operator, price_min, price_max, raw_text) from place."""
    raw_meta = _read(place, "price_metadata")
    legacy_ticket = to_decimal_money(_read(place, "ticket_price"))

    if isinstance(raw_meta, Mapping) and raw_meta:
        price_type = str(raw_meta.get("price_type") or "unknown").strip().lower()
        unit = _normalize_unit(raw_meta.get("unit"))
        op_raw = raw_meta.get("operator")
        operator: PriceOperator | None = (
            op_raw.strip()  # type: ignore[assignment]
            if isinstance(op_raw, str) and op_raw.strip() in ("=", "range", ">", ">=")
            else None
        )
        p_min = to_decimal_money(raw_meta.get("price_min"))
        p_max = to_decimal_money(raw_meta.get("price_max"))
        raw_text = raw_meta.get("raw_text")
        raw_text_str = raw_text.strip() if isinstance(raw_text, str) and raw_text.strip() else None

        # Normalize inverted range safely if malformed in legacy/corrupted data.
        if p_min is not None and p_max is not None and p_max < p_min:
            p_min, p_max = p_max, p_min

        # Prioritize structured unit; only infer from raw_text when structured unit is unknown.
        if unit == "unknown" and raw_text_str:
            inferred = infer_unit_from_raw_text(raw_text_str)
            if inferred is not None:
                unit = inferred

        # Legacy test fixture compatibility: explicit unknown empty metadata with valid legacy ticket_price.
        if (
            p_min is None
            and p_max is None
            and price_type == "unknown"
            and unit == "unknown"
            and raw_text_str is None
            and legacy_ticket is not None
        ):
            return ("ticket", "ticket", "=", legacy_ticket, legacy_ticket, None)

        return (price_type, unit, operator, p_min, p_max, raw_text_str)

    if legacy_ticket is not None:
        return ("ticket", "ticket", "=", legacy_ticket, legacy_ticket, None)

    return ("unknown", "unknown", None, None, None, None)


def is_lodging_price_metadata(place: Any) -> bool:
    """Return True if a place's price_metadata represents a room or whole-unit nightly rate."""
    price_type, unit, _, _, _, _ = _extract_price_fields(place)
    return price_type in ("room_rate", "whole_unit_rate") or unit in ("per_room_per_night", "per_whole_unit_per_night")


def _format_ref_price(base_min: Decimal, base_max: Decimal | None, is_range: bool) -> str:
    if is_range and base_max is not None:
        return f"{format_vnd(base_min)}–{format_vnd(base_max)}"
    return format_vnd(base_min)


def estimate_place_cost(
    place: Any,
    *,
    party_size: int = 1,
    nights: int | None = None,
    room_count: int | None = None,
    room_capacity: int | None = None,
    unit_count: int | None = None,
    unit_capacity: int | None = None,
    quantity: int | None = None,
    manual_override_total: Decimal | int | float | None = None,
    confirmed_booking_total: Decimal | int | float | None = None,
) -> PlaceCostEstimate:
    """Calculate a semantically accurate Decimal cost estimate for ``place``."""
    party = max(1, int(party_size)) if not isinstance(party_size, bool) else 1

    # 1. Confirmed booking price takes highest precedence (never overwritten by catalog estimate).
    confirmed_dec = to_decimal_money(confirmed_booking_total)
    if confirmed_dec is not None:
        return PlaceCostEstimate(
            pricing_model="confirmed_booking",
            unit="booking_total",
            operator="=",
            known_exact=confirmed_dec,
            min_total=confirmed_dec,
            max_total=confirmed_dec,
            unit_price_min=confirmed_dec,
            unit_price_max=confirmed_dec,
            party_size=party,
            nights=_positive_int(nights),
            rooms_needed=_positive_int(room_count),
            is_estimated=False,
            is_unknown=False,
            is_free=(confirmed_dec == 0),
            summary_vi=f"{format_vnd(confirmed_dec)} (giá booking đã xác nhận)",
        )

    # 2. Manual user override takes precedence over catalog auto-calculation.
    manual_dec = to_decimal_money(manual_override_total)
    if manual_dec is not None:
        return PlaceCostEstimate(
            pricing_model="manual_override",
            unit="manual_total",
            operator="=",
            known_exact=manual_dec,
            min_total=manual_dec,
            max_total=manual_dec,
            unit_price_min=manual_dec,
            unit_price_max=manual_dec,
            party_size=party,
            nights=_positive_int(nights),
            rooms_needed=_positive_int(room_count),
            is_estimated=False,
            is_unknown=False,
            is_free=(manual_dec == 0),
            summary_vi=f"{format_vnd(manual_dec)} (giá người dùng nhập)",
        )

    price_type, unit, operator, p_min, p_max, raw_text = _extract_price_fields(place)
    valid_nights = _positive_int(nights)
    valid_rooms = _positive_int(room_count)
    valid_room_cap = _positive_int(room_capacity)
    valid_units = _positive_int(unit_count)
    valid_unit_cap = _positive_int(unit_capacity)
    valid_qty = _positive_int(quantity)

    # 3. Unknown / missing price.
    if p_min is None and p_max is None:
        return PlaceCostEstimate(
            pricing_model="unknown",
            unit=unit or "unknown",
            operator=None,
            known_exact=None,
            min_total=None,
            max_total=None,
            unit_price_min=None,
            unit_price_max=None,
            party_size=party,
            is_estimated=False,
            is_unknown=True,
            reference_text=raw_text,
            summary_vi="Chưa có thông tin giá",
        )

    base_min = p_min if p_min is not None else p_max
    assert base_min is not None
    base_max = p_max

    is_lower = operator in (">", ">=") or price_type == "lower_bound"
    eff_lower_op: PriceOperator = ">=" if operator == ">=" else ">"

    # 4. Exact Free (0 VND) — preserve 0 distinctly from None/unknown.
    if (
        base_min == 0
        and (base_max is None or base_max == 0)
        and not is_lower
    ):
        zero = Decimal("0.00")
        return PlaceCostEstimate(
            pricing_model="free",
            unit=unit if unit != "unknown" else "ticket",
            operator="=",
            known_exact=zero,
            min_total=zero,
            max_total=zero,
            unit_price_min=zero,
            unit_price_max=zero,
            party_size=party,
            is_estimated=False,
            is_unknown=False,
            is_free=True,
            reference_text=raw_text,
            summary_vi="Miễn phí (0đ)",
        )

    is_room = unit == "per_room_per_night" or price_type == "room_rate"
    is_whole_unit = unit == "per_whole_unit_per_night" or price_type == "whole_unit_rate"
    is_range = (not is_lower) and (
        operator == "range" or (base_max is not None and base_max > base_min)
    )

    # 5. Per-room-per-night lodging rate (NEVER multiply by party_size!).
    if is_room:
        rooms_needed: int | None = valid_rooms
        warnings: list[str] = []
        if rooms_needed is not None and valid_room_cap is not None and rooms_needed * valid_room_cap < party:
            warnings.append(
                f"Số phòng đã chọn ({rooms_needed} phòng × {valid_room_cap} khách = {rooms_needed * valid_room_cap} khách) "
                f"không đủ cho {party} khách."
            )
        if rooms_needed is None and valid_room_cap is not None:
            rooms_needed = math.ceil(party / valid_room_cap)

        missing_parts: list[str] = []
        if valid_nights is None:
            missing_parts.append("số đêm lưu trú")
        if rooms_needed is None:
            missing_parts.append("số phòng hoặc sức chứa mỗi phòng")

        if missing_parts:
            if valid_nights is None and rooms_needed is None:
                reason_code = "missing_nights_and_capacity"
            elif valid_nights is None:
                reason_code = "missing_nights"
            else:
                reason_code = "missing_room_capacity"
            warn_msg = f"Chưa đủ dữ liệu để tính chi phí phòng (thiếu {', '.join(missing_parts)})."
            warnings.append(warn_msg)
            return PlaceCostEstimate(
                pricing_model="per_room_per_night",
                unit="per_room_per_night",
                operator=eff_lower_op if is_lower else ("range" if is_range else "="),
                known_exact=None,
                min_total=None,
                max_total=None,
                unit_price_min=base_min,
                unit_price_max=None if is_lower else (base_max if base_max is not None else base_min),
                party_size=party,
                rooms_needed=rooms_needed,
                nights=valid_nights,
                is_estimated=True,
                is_unknown=True,
                is_range=is_range,
                is_lower_bound=is_lower,
                is_lodging_rate=True,
                insufficient_data_reason=reason_code,
                reference_text=raw_text,
                warnings=tuple(warnings),
                summary_vi=warn_msg,
            )

        assert valid_nights is not None and rooms_needed is not None
        factor = Decimal(rooms_needed) * Decimal(valid_nights)
        min_tot = (base_min * factor).quantize(CENT, rounding=ROUND_HALF_UP)

        if is_lower:
            return PlaceCostEstimate(
                pricing_model="per_room_per_night",
                unit="per_room_per_night",
                operator=eff_lower_op,
                known_exact=None,
                min_total=min_tot,
                max_total=None,
                unit_price_min=base_min,
                unit_price_max=None,
                party_size=party,
                rooms_needed=rooms_needed,
                nights=valid_nights,
                is_estimated=True,
                is_unknown=False,
                is_lower_bound=True,
                is_lodging_rate=True,
                reference_text=raw_text,
                warnings=tuple(warnings),
                summary_vi=f"{eff_lower_op} {format_vnd(min_tot)} ({rooms_needed} phòng × {valid_nights} đêm, giá cận dưới)",
            )

        if is_range and base_max is not None:
            max_tot = (base_max * factor).quantize(CENT, rounding=ROUND_HALF_UP)
            return PlaceCostEstimate(
                pricing_model="per_room_per_night",
                unit="per_room_per_night",
                operator="range",
                known_exact=None,
                min_total=min_tot,
                max_total=max_tot,
                unit_price_min=base_min,
                unit_price_max=base_max,
                party_size=party,
                rooms_needed=rooms_needed,
                nights=valid_nights,
                is_estimated=True,
                is_unknown=False,
                is_range=True,
                is_lodging_rate=True,
                reference_text=raw_text,
                warnings=tuple(warnings),
                summary_vi=f"{format_vnd(min_tot)}–{format_vnd(max_tot)} ({rooms_needed} phòng × {valid_nights} đêm)",
            )

        return PlaceCostEstimate(
            pricing_model="per_room_per_night",
            unit="per_room_per_night",
            operator="=",
            known_exact=min_tot,
            min_total=min_tot,
            max_total=min_tot,
            unit_price_min=base_min,
            unit_price_max=base_min,
            party_size=party,
            rooms_needed=rooms_needed,
            nights=valid_nights,
            is_estimated=True,
            is_unknown=False,
            is_lodging_rate=True,
            reference_text=raw_text,
            warnings=tuple(warnings),
            summary_vi=f"{format_vnd(min_tot)} ({rooms_needed} phòng × {valid_nights} đêm)",
        )

    # 6. Whole-unit-per-night rate (villa/bungalow/whole homestay; NEVER multiply by party_size!).
    if is_whole_unit:
        units_needed = valid_units if valid_units is not None else 1
        warnings = []
        if valid_unit_cap is not None and party > valid_unit_cap * units_needed:
            warnings.append(
                f"Số khách ({party}) vượt sức chứa {valid_unit_cap * units_needed} người của {units_needed} căn."
            )

        if valid_nights is None:
            warn_msg = "Chưa đủ dữ liệu để tính chi phí thuê nguyên căn (thiếu số đêm lưu trú)."
            warnings.append(warn_msg)
            return PlaceCostEstimate(
                pricing_model="per_whole_unit_per_night",
                unit="per_whole_unit_per_night",
                operator=eff_lower_op if is_lower else ("range" if is_range else "="),
                known_exact=None,
                min_total=None,
                max_total=None,
                unit_price_min=base_min,
                unit_price_max=None if is_lower else (base_max if base_max is not None else base_min),
                party_size=party,
                units_needed=units_needed,
                nights=None,
                is_estimated=True,
                is_unknown=True,
                is_range=is_range,
                is_lower_bound=is_lower,
                is_lodging_rate=True,
                insufficient_data_reason="missing_nights",
                reference_text=raw_text,
                warnings=tuple(warnings),
                summary_vi=warn_msg,
            )

        factor = Decimal(units_needed) * Decimal(valid_nights)
        min_tot = (base_min * factor).quantize(CENT, rounding=ROUND_HALF_UP)

        if is_lower:
            return PlaceCostEstimate(
                pricing_model="per_whole_unit_per_night",
                unit="per_whole_unit_per_night",
                operator=eff_lower_op,
                known_exact=None,
                min_total=min_tot,
                max_total=None,
                unit_price_min=base_min,
                unit_price_max=None,
                party_size=party,
                units_needed=units_needed,
                nights=valid_nights,
                is_estimated=True,
                is_unknown=False,
                is_lower_bound=True,
                is_lodging_rate=True,
                reference_text=raw_text,
                warnings=tuple(warnings),
                summary_vi=f"{eff_lower_op} {format_vnd(min_tot)} ({units_needed} căn × {valid_nights} đêm, giá cận dưới)",
            )

        if is_range and base_max is not None:
            max_tot = (base_max * factor).quantize(CENT, rounding=ROUND_HALF_UP)
            return PlaceCostEstimate(
                pricing_model="per_whole_unit_per_night",
                unit="per_whole_unit_per_night",
                operator="range",
                known_exact=None,
                min_total=min_tot,
                max_total=max_tot,
                unit_price_min=base_min,
                unit_price_max=base_max,
                party_size=party,
                units_needed=units_needed,
                nights=valid_nights,
                is_estimated=True,
                is_unknown=False,
                is_range=True,
                is_lodging_rate=True,
                reference_text=raw_text,
                warnings=tuple(warnings),
                summary_vi=f"{format_vnd(min_tot)}–{format_vnd(max_tot)} ({units_needed} căn × {valid_nights} đêm)",
            )

        return PlaceCostEstimate(
            pricing_model="per_whole_unit_per_night",
            unit="per_whole_unit_per_night",
            operator="=",
            known_exact=min_tot,
            min_total=min_tot,
            max_total=min_tot,
            unit_price_min=base_min,
            unit_price_max=base_min,
            party_size=party,
            units_needed=units_needed,
            nights=valid_nights,
            is_estimated=True,
            is_unknown=False,
            is_lodging_rate=True,
            reference_text=raw_text,
            warnings=tuple(warnings),
            summary_vi=f"{format_vnd(min_tot)} ({units_needed} căn × {valid_nights} đêm)",
        )

    # 7. Per-glass / per-item (R02): NEVER auto-multiply by party_size; only compute total when explicit quantity is given.
    if unit in ("per_glass", "per_item"):
        unit_label = "ly" if unit == "per_glass" else "món/suất"
        model_u: PricingModel = "per_glass" if unit == "per_glass" else "per_item"
        if valid_qty is None:
            ref = _format_ref_price(base_min, base_max, is_range)
            warn_msg = f"Giá tham khảo {ref}/{unit_label}; chưa rõ số lượng nên chưa thể tính tổng tiền cả nhóm."
            return PlaceCostEstimate(
                pricing_model=model_u,
                unit=unit,
                operator=eff_lower_op if is_lower else ("range" if is_range else "="),
                known_exact=None,
                min_total=None,
                max_total=None,
                unit_price_min=base_min,
                unit_price_max=None if is_lower else (base_max if base_max is not None else base_min),
                party_size=party,
                quantity=None,
                is_estimated=True,
                is_unknown=True,
                is_range=is_range,
                is_lower_bound=is_lower,
                insufficient_data_reason="missing_quantity",
                reference_text=raw_text,
                warnings=(warn_msg,),
                summary_vi=f"{ref}/{unit_label} (giá tham khảo, chưa rõ số lượng)",
            )

        min_tot = (base_min * Decimal(valid_qty)).quantize(CENT, rounding=ROUND_HALF_UP)
        if is_lower:
            return PlaceCostEstimate(
                pricing_model=model_u,
                unit=unit,
                operator=eff_lower_op,
                known_exact=None,
                min_total=min_tot,
                max_total=None,
                unit_price_min=base_min,
                unit_price_max=None,
                party_size=party,
                quantity=valid_qty,
                is_estimated=True,
                is_unknown=False,
                is_lower_bound=True,
                reference_text=raw_text,
                summary_vi=f"{eff_lower_op} {format_vnd(min_tot)} ({valid_qty} {unit_label}, giá cận dưới)",
            )
        if is_range and base_max is not None:
            max_tot = (base_max * Decimal(valid_qty)).quantize(CENT, rounding=ROUND_HALF_UP)
            return PlaceCostEstimate(
                pricing_model=model_u,
                unit=unit,
                operator="range",
                known_exact=None,
                min_total=min_tot,
                max_total=max_tot,
                unit_price_min=base_min,
                unit_price_max=base_max,
                party_size=party,
                quantity=valid_qty,
                is_estimated=True,
                is_unknown=False,
                is_range=True,
                reference_text=raw_text,
                summary_vi=f"{format_vnd(min_tot)}–{format_vnd(max_tot)} ({valid_qty} {unit_label})",
            )
        return PlaceCostEstimate(
            pricing_model=model_u,
            unit=unit,
            operator="=",
            known_exact=min_tot,
            min_total=min_tot,
            max_total=min_tot,
            unit_price_min=base_min,
            unit_price_max=base_min,
            party_size=party,
            quantity=valid_qty,
            is_estimated=True,
            is_unknown=False,
            reference_text=raw_text,
            summary_vi=f"{format_vnd(min_tot)} ({valid_qty} {unit_label})",
        )

    # 8. Lower-bound price (e.g. "> 1.000.000đ" or ">= 300.000đ") — NEVER collapse into exact price or fabricate max!
    if is_lower:
        multiplier = Decimal(party) if unit in ("ticket", "per_person") else Decimal(1)
        min_tot = (base_min * multiplier).quantize(CENT, rounding=ROUND_HALF_UP)
        suffix = f" ({party} người, giá cận dưới)" if unit in ("ticket", "per_person") else " (giá cận dưới, chưa có mức trần)"
        return PlaceCostEstimate(
            pricing_model="lower_bound",
            unit=unit or "unknown",
            operator=eff_lower_op,
            known_exact=None,
            min_total=min_tot,
            max_total=None,
            unit_price_min=base_min,
            unit_price_max=None,
            party_size=party,
            is_estimated=True,
            is_unknown=False,
            is_lower_bound=True,
            reference_text=raw_text,
            summary_vi=f"{eff_lower_op} {format_vnd(min_tot)}{suffix}",
        )

    # 9. Explicit ticket or estimated_per_person (sightseeing, food, cafe with per-person unit).
    is_explicit_ticket = unit == "ticket" or price_type == "ticket"
    is_explicit_per_person = unit == "per_person" or price_type == "estimated_per_person"
    if is_explicit_ticket or is_explicit_per_person:
        is_est_person = is_explicit_per_person and not is_explicit_ticket
        model: PricingModel = "estimated_per_person" if is_est_person else "ticket"
        eff_unit = "per_person" if is_est_person else "ticket"
        min_tot = (base_min * Decimal(party)).quantize(CENT, rounding=ROUND_HALF_UP)

        if is_range and base_max is not None:
            max_tot = (base_max * Decimal(party)).quantize(CENT, rounding=ROUND_HALF_UP)
            label = "ước tính" if is_est_person else "vé"
            return PlaceCostEstimate(
                pricing_model=model,
                unit=eff_unit,
                operator="range",
                known_exact=None,
                min_total=min_tot,
                max_total=max_tot,
                unit_price_min=base_min,
                unit_price_max=base_max,
                party_size=party,
                is_estimated=True,
                is_unknown=False,
                is_range=True,
                reference_text=raw_text,
                summary_vi=f"{format_vnd(min_tot)}–{format_vnd(max_tot)} ({label}, {party} người)",
            )

        label = "ước tính" if is_est_person else "vé"
        return PlaceCostEstimate(
            pricing_model=model,
            unit=eff_unit,
            operator="=",
            known_exact=min_tot,
            min_total=min_tot,
            max_total=min_tot,
            unit_price_min=base_min,
            unit_price_max=base_min,
            party_size=party,
            is_estimated=is_est_person,
            is_unknown=False,
            reference_text=raw_text,
            summary_vi=f"{format_vnd(min_tot)} ({label}, {party} người)",
        )

    # 10. Reference price with unknown unit (R02): NEVER assume ticket or multiply by party_size!
    ref = _format_ref_price(base_min, base_max, is_range)
    warn_msg = f"Giá tham khảo {ref} nhưng chưa rõ đơn vị tính; không tự nhân theo số người."
    return PlaceCostEstimate(
        pricing_model="unknown_unit",
        unit="unknown",
        operator="range" if is_range else "=",
        known_exact=None,
        min_total=None,
        max_total=None,
        unit_price_min=base_min,
        unit_price_max=base_max if base_max is not None else base_min,
        party_size=party,
        is_estimated=True,
        is_unknown=True,
        is_range=is_range,
        insufficient_data_reason="unknown_price_unit",
        reference_text=raw_text,
        warnings=(warn_msg,),
        summary_vi=f"{ref} (giá tham khảo, chưa rõ đơn vị)",
    )


def estimate_itinerary_stop_cost(
    place: Any,
    *,
    party_size: int = 1,
    stored_cost: Decimal | int | float | None = None,
    previous_party_size: int | None = None,
) -> tuple[Decimal | None, PlaceCostEstimate]:
    """Compute the DB-persisted ``estimated_cost`` (Decimal | None) and semantic metadata for an itinerary stop.

    Rules:
    - Exact ``ticket``, exact ``estimated_per_person``, and ``free`` (0) return a concrete Decimal.
    - ``range``, ``lower_bound``, ``per_room_per_night``, ``per_whole_unit_per_night``,
      ``per_glass`` / ``per_item`` (without quantity), ``unknown_unit``, and ``unknown``
      return ``None`` for exact ``estimated_cost`` (preserving BE01R ``estimated_cost=None`` semantics)
      unless a manual user override exists.
    - If ``stored_cost`` was manually set by the user (does not match auto-calculated value for
      ``previous_party_size``), preserves the manual override!
    """
    est = estimate_place_cost(place, party_size=party_size)
    stored_dec = to_decimal_money(stored_cost)

    if stored_dec is not None:
        prev_party = previous_party_size if (previous_party_size and previous_party_size >= 1) else party_size
        prev_auto = estimate_place_cost(place, party_size=prev_party).known_exact
        # If stored_cost differs from previous automatic catalog calculation, treat as manual override.
        if prev_auto is None or stored_dec != prev_auto:
            manual_est = estimate_place_cost(place, party_size=party_size, manual_override_total=stored_dec)
            return stored_dec, manual_est

    if est.is_lodging_rate:
        return None, est
    return est.known_exact, est


def build_budget_status_message(
    *,
    total_budget: Decimal,
    known_total: Decimal,
    unknown_count: int,
    uncertain_min_extra: Decimal = Decimal(0),
    uncertain_max_extra: Decimal | None = Decimal(0),
    has_lower_bound: bool = False,
    has_strict_lower_bound: bool = False,
) -> tuple[str, bool | None]:
    """Build a truthful Vietnamese budget status message and certainty flag (R03).

    Returns ``(message_vi, within_budget_certain)`` where ``within_budget_certain`` is:
    - ``False`` when minimum cost strictly exceeds ``total_budget`` (or ``min_floor == total_budget``
      with a strict ``>`` lower-bound item).
    - ``True`` when ``total_budget > 0``, ``unknown_count == 0``, ``not has_lower_bound``,
      and ``max_ceiling <= total_budget`` (including bounded ranges fully inside budget).
    - ``None`` when ``min <= budget < max``, or when ``unknown_count > 0``, or when a ``>=``
      lower-bound makes the upper bound uncertain.
    """
    min_floor = (known_total + uncertain_min_extra).quantize(CENT, rounding=ROUND_HALF_UP)
    has_unbounded_upper = unknown_count > 0 or has_lower_bound or uncertain_max_extra is None
    max_ceiling: Decimal | None = (
        None
        if has_unbounded_upper
        else (known_total + uncertain_max_extra).quantize(CENT, rounding=ROUND_HALF_UP)
    )
    has_range_span = max_ceiling is not None and max_ceiling > min_floor
    unknown_suffix = f" Còn {unknown_count} khoản chưa có thông tin giá." if unknown_count > 0 else ""

    strict_over = (
        total_budget > 0
        and (min_floor > total_budget or (has_strict_lower_bound and min_floor >= total_budget))
    )

    if strict_over:
        over_by = (min_floor - total_budget).quantize(CENT, rounding=ROUND_HALF_UP)
        if has_strict_lower_bound and over_by == 0:
            return (
                f"Chi phí dự kiến vượt trên {format_vnd(min_floor)}, chắc chắn vượt ngân sách {format_vnd(total_budget)}."
                + unknown_suffix,
                False,
            )
        if has_range_span and max_ceiling is not None:
            return (
                f"Chi phí dự kiến ước tính từ {format_vnd(min_floor)} đến {format_vnd(max_ceiling)}, "
                f"vượt ngân sách {format_vnd(total_budget)} ít nhất {format_vnd(over_by)}."
                + unknown_suffix,
                False,
            )
        if uncertain_min_extra > 0:
            return (
                f"Chi phí dự kiến tối thiểu là {format_vnd(min_floor)}, "
                f"vượt ngân sách {format_vnd(total_budget)} ít nhất {format_vnd(over_by)}."
                + unknown_suffix,
                False,
            )
        return (
            f"Chi phí dự kiến đã biết là {format_vnd(known_total)}, "
            f"vượt ngân sách {format_vnd(total_budget)} ({format_vnd(over_by)})."
            + unknown_suffix,
            False,
        )

    # Bounded range where min <= budget < max: possibly over budget.
    if total_budget > 0 and max_ceiling is not None and min_floor <= total_budget < max_ceiling:
        return (
            f"Chi phí dự kiến ước tính từ {format_vnd(min_floor)} đến {format_vnd(max_ceiling)}, "
            f"có khả năng vượt ngân sách {format_vnd(total_budget)}.",
            None,
        )

    # Fully bounded (no unknown items, no lower bound) and max <= total_budget.
    if total_budget > 0 and max_ceiling is not None and max_ceiling <= total_budget:
        if has_range_span:
            return (
                f"Chi phí dự kiến ước tính từ {format_vnd(min_floor)} đến {format_vnd(max_ceiling)}, "
                f"nằm trong ngân sách {format_vnd(total_budget)} đối với các khoản đã tính.",
                True,
            )
        remaining = (total_budget - known_total).quantize(CENT, rounding=ROUND_HALF_UP)
        return (
            f"Tổng chi phí dự kiến là {format_vnd(known_total)}, còn dư {format_vnd(remaining)} so với ngân sách {format_vnd(total_budget)}.",
            True,
        )

    # Unknown items present (cannot guarantee within budget).
    if unknown_count > 0:
        if uncertain_min_extra > 0:
            return (
                f"Chi phí dự kiến tối thiểu là {format_vnd(min_floor)}. Còn {unknown_count} khoản chưa có thông tin giá.",
                None,
            )
        return (
            f"Chi phí dự kiến đã biết là {format_vnd(known_total)}. Còn {unknown_count} khoản chưa có thông tin giá.",
            None,
        )

    # Lower-bound present (not strictly over budget; e.g. >= 300k with budget 300k, or > 200k with budget 500k).
    if has_lower_bound:
        if total_budget > 0 and min_floor == total_budget:
            return (
                f"Chi phí dự kiến tối thiểu là {format_vnd(min_floor)}, đúng bằng ngân sách {format_vnd(total_budget)} "
                f"và có khả năng vượt do chưa xác định mức trần.",
                None,
            )
        return (
            f"Chi phí dự kiến tối thiểu là {format_vnd(min_floor)} (có khoản giá cận dưới, chưa xác định mức trần).",
            None,
        )

    # Zero / unset budget fallback.
    if has_range_span and max_ceiling is not None:
        return (f"Chi phí dự kiến ước tính từ {format_vnd(min_floor)} đến {format_vnd(max_ceiling)}.", None)
    return (f"Tổng chi phí dự kiến đã biết là {format_vnd(known_total)}.", None)
