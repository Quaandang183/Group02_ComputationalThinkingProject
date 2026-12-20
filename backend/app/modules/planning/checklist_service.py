"""BE04.5-01 — Shared Trip Checklist Management Service.

Normalizes legacy list[str] checklists, protects SYSTEM and LOGISTICS tasks from
unauthorized deletion or spoofing, preserves concurrent group additions when legacy
clients omit expected_revision, and never alters booking status when ticking items.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from app.modules.planning.logistics_service import LOGISTICS_CHECKLIST_PREFIX

_SYSTEM_ID_RE = re.compile(r"^chk_\d+$")
_PROTECTED_SOURCES = frozenset({"SYSTEM", "LOGISTICS"})
MAX_CHECKLIST_ITEMS = 200


class ChecklistError(ValueError):
    """Domain error with explicit HTTP status code and error code."""

    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _infer_existing_source(item: Mapping[str, Any], cid: str) -> str:
    raw_source = str(item.get("source") or "").strip().upper()
    if raw_source in ("SYSTEM", "LOGISTICS", "USER"):
        return raw_source
    if cid.startswith(LOGISTICS_CHECKLIST_PREFIX):
        return "LOGISTICS"
    if item.get("is_custom") is True or cid.startswith("chk_custom_"):
        return "USER"
    if _SYSTEM_ID_RE.match(cid):
        return "SYSTEM"
    return "USER"


def normalize_stored_checklist(raw_items: Sequence[Any] | None) -> list[dict[str, Any]]:
    """Normalize persisted Trip.checklist_items (supports legacy list[str] and structured dicts)."""
    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, entry in enumerate(raw_items or ()):
        if isinstance(entry, Mapping):
            cid = str(entry.get("checklist_id") or f"chk_{idx + 1}").strip()
            if not cid or cid in seen_ids:
                continue
            label = str(entry.get("label") or "").strip()
            if not label:
                continue
            source = _infer_existing_source(entry, cid)
            item: dict[str, Any] = {
                "checklist_id": cid,
                "label": label,
                "category": str(entry.get("category") or "Chuẩn bị").strip() or "Chuẩn bị",
                "checked": bool(entry.get("checked", False)),
                "source": source,
                "is_custom": source == "USER",
            }
            if entry.get("reason"):
                item["reason"] = str(entry["reason"]).strip()
            if entry.get("created_by"):
                item["created_by"] = str(entry["created_by"]).strip()
            normalized.append(item)
            seen_ids.add(cid)
        elif isinstance(entry, str) and entry.strip():
            cid = f"chk_{idx + 1}"
            if cid in seen_ids:
                continue
            normalized.append({
                "checklist_id": cid,
                "label": entry.strip(),
                "category": "Chuẩn bị",
                "checked": False,
                "source": "SYSTEM",
                "is_custom": False,
            })
            seen_ids.add(cid)
    return normalized


def format_checklist_public(items: Sequence[Any] | None) -> list[dict[str, Any]]:
    """Return public API representation without leaking internal metadata fields."""
    public: list[dict[str, Any]] = []
    for item in normalize_stored_checklist(items):
        row: dict[str, Any] = {
            "checklist_id": item["checklist_id"],
            "label": item["label"],
            "category": item["category"],
            "checked": bool(item["checked"]),
            "source": item["source"],
            "is_custom": item["source"] == "USER",
        }
        if item.get("reason"):
            row["reason"] = item["reason"]
        public.append(row)
    return public


def _canonical_comparable(items: Sequence[Mapping[str, Any]]) -> list[tuple[Any, ...]]:
    return [
        (
            i["checklist_id"],
            i["label"],
            i["category"],
            bool(i["checked"]),
            i["source"],
            i.get("reason"),
        )
        for i in items
    ]


def apply_checklist_update(
    existing_raw: Sequence[Any] | None,
    incoming_items: Sequence[Mapping[str, Any]],
    *,
    actor_user_id: str,
    current_revision: int,
    expected_revision: int | None,
) -> tuple[list[dict[str, Any]], bool]:
    """Validate and merge a checklist update request.

    Returns ``(new_stored_items, changed)``.
    Raises ``ChecklistError`` on OCC mismatch, duplicate IDs, protected deletion,
    or spoofing of system/logistics IDs or sources.
    """
    if expected_revision is not None and expected_revision != current_revision:
        raise ChecklistError(
            409,
            "CONCURRENT_MODIFICATION",
            "Checklist của chuyến đi đã thay đổi. Vui lòng tải lại phiên bản mới nhất trước khi lưu.",
        )

    if len(incoming_items) > MAX_CHECKLIST_ITEMS:
        raise ChecklistError(
            422,
            "VALIDATION_ERROR",
            f"Danh sách checklist không được vượt quá {MAX_CHECKLIST_ITEMS} mục.",
        )

    existing_list = normalize_stored_checklist(existing_raw)
    existing_by_id = {item["checklist_id"]: item for item in existing_list}

    seen_ids: set[str] = set()
    incoming_by_id: dict[str, Mapping[str, Any]] = {}
    ordered_incoming: list[Mapping[str, Any]] = []

    for raw in incoming_items:
        cid = str(raw.get("checklist_id") or "").strip()
        if not cid:
            raise ChecklistError(422, "VALIDATION_ERROR", "checklist_id không được để trống.")
        if cid in seen_ids:
            raise ChecklistError(422, "DUPLICATE_CHECKLIST_ID", f"Trùng checklist_id '{cid}' trong danh sách.")
        seen_ids.add(cid)
        incoming_by_id[cid] = raw
        ordered_incoming.append(raw)

    # 1. Verify no SYSTEM or LOGISTICS item is deleted.
    for cid, existing in existing_by_id.items():
        if existing["source"] in _PROTECTED_SOURCES and cid not in incoming_by_id:
            raise ChecklistError(
                422,
                "PROTECTED_CHECKLIST_ITEM",
                f"Không được xóa mục checklist hệ thống/hậu cần '{existing['label']}'.",
            )

    # 2. Validate each incoming item and prevent source / ID spoofing.
    next_items: list[dict[str, Any]] = []
    for raw in ordered_incoming:
        cid = str(raw["checklist_id"]).strip()
        checked = raw.get("checked")
        if not isinstance(checked, bool):
            raise ChecklistError(422, "VALIDATION_ERROR", f"Trạng thái checked của '{cid}' phải là kiểu boolean.")

        raw_source = raw.get("source")
        incoming_source = str(raw_source).strip().upper() if raw_source is not None else None

        existing = existing_by_id.get(cid)
        if existing is not None and existing["source"] in _PROTECTED_SOURCES:
            # Protected SYSTEM / LOGISTICS item: never allow changing source, label, or category.
            if incoming_source is not None and incoming_source != existing["source"]:
                raise ChecklistError(
                    422,
                    "FORBIDDEN_SOURCE_SPOOFING",
                    f"Không được thay đổi nguồn (source) của mục '{cid}'.",
                )
            if raw.get("is_custom") is True:
                raise ChecklistError(
                    422,
                    "FORBIDDEN_SOURCE_SPOOFING",
                    f"Không được chuyển mục hệ thống/hậu cần '{cid}' thành mục tự thêm.",
                )
            preserved = dict(existing)
            preserved["checked"] = checked
            next_items.append(preserved)
            continue

        if existing is not None:
            # Existing custom USER item: allow toggling checked, editing label/category.
            if incoming_source is not None and incoming_source != "USER":
                raise ChecklistError(
                    422,
                    "FORBIDDEN_SOURCE_SPOOFING",
                    f"Không được gán source '{incoming_source}' cho mục người dùng '{cid}'.",
                )
            label = str(raw.get("label") or "").strip()
            category = str(raw.get("category") or existing["category"]).strip() or "Tự thêm"
            if not label:
                raise ChecklistError(422, "VALIDATION_ERROR", "Nội dung mục checklist không được để trống.")
            updated_custom: dict[str, Any] = {
                "checklist_id": cid,
                "label": label,
                "category": category,
                "checked": checked,
                "source": "USER",
                "is_custom": True,
            }
            if raw.get("reason") is not None:
                reason_str = str(raw["reason"]).strip()
                if reason_str:
                    updated_custom["reason"] = reason_str
            elif existing.get("reason"):
                updated_custom["reason"] = existing["reason"]
            if existing.get("created_by"):
                updated_custom["created_by"] = existing["created_by"]
            next_items.append(updated_custom)
            continue

        # Brand-new custom USER item: reject spoofed system/logistics prefixes or sources!
        if cid.startswith(LOGISTICS_CHECKLIST_PREFIX) or _SYSTEM_ID_RE.match(cid):
            raise ChecklistError(
                422,
                "FORBIDDEN_SYSTEM_CHECKLIST_ID",
                f"Không được tự tạo checklist_id thuộc không gian hệ thống/hậu cần ('{cid}').",
            )
        if incoming_source is not None and incoming_source != "USER":
            raise ChecklistError(
                422,
                "FORBIDDEN_SOURCE_SPOOFING",
                f"Mục tự thêm không được phép khai báo source='{incoming_source}'.",
            )
        label = str(raw.get("label") or "").strip()
        if not label:
            raise ChecklistError(422, "VALIDATION_ERROR", "Nội dung mục checklist không được để trống.")
        category = str(raw.get("category") or "Tự thêm").strip() or "Tự thêm"
        new_custom: dict[str, Any] = {
            "checklist_id": cid,
            "label": label,
            "category": category,
            "checked": checked,
            "source": "USER",
            "is_custom": True,
            "created_by": actor_user_id,
        }
        if raw.get("reason") is not None:
            reason_str = str(raw["reason"]).strip()
            if reason_str:
                new_custom["reason"] = reason_str
        next_items.append(new_custom)

    # 3. Legacy client safety (expected_revision omitted):
    #    Do NOT silently delete custom items created by OTHER group members if the caller
    #    did not provide expected_revision to confirm they saw the latest group state.
    if expected_revision is None:
        next_ids = {item["checklist_id"] for item in next_items}
        for existing in existing_list:
            cid = existing["checklist_id"]
            if (
                existing["source"] == "USER"
                and cid not in next_ids
                and existing.get("created_by")
                and existing["created_by"] != actor_user_id
            ):
                next_items.append(dict(existing))
                next_ids.add(cid)

    if len(next_items) > MAX_CHECKLIST_ITEMS:
        raise ChecklistError(
            422,
            "VALIDATION_ERROR",
            f"Danh sách checklist sau khi gộp vượt quá giới hạn {MAX_CHECKLIST_ITEMS} mục.",
        )

    changed = _canonical_comparable(existing_list) != _canonical_comparable(next_items)
    return next_items, changed
