"""Bộ nhớ dài hạn về sở thích du lịch cá nhân và nhóm."""
from __future__ import annotations

from typing import Any, Callable

import httpx
from sqlalchemy.orm import Session

from app.core.config import settings
from app.database.models import Trip, TripMember, UserProfile
from app.database.queries import is_user_in_trip
from app.modules.memory.memory_extractor import (
    PlaceAction,
    ProfilePatch,
    extract_preferences,
)


LIST_FIELDS = ("travel_styles", "food_preferences", "disliked_tags")


def get_personal_profile(db: Session, user_id: str) -> dict[str, Any]:
    """Đọc hồ sơ sở thích dài hạn của một người dùng."""
    profile = (
        db.query(UserProfile)
        .filter(UserProfile.user_id == user_id)
        .first()
    )
    if not profile:
        raise LookupError("Không tìm thấy hồ sơ người dùng")

    return {
        "travel_styles": profile.travel_styles or [],
        "food_preferences": profile.food_preferences or [],
        "disliked_tags": profile.disliked_tags or [],
        "budget_level": profile.budget_level or "Trung bình",
    }


def get_group_profile(
    db: Session,
    *,
    trip_id: str,
    user_id: str,
) -> dict[str, Any]:
    """Gộp sở thích của chủ chuyến đi và các thành viên thành hồ sơ nhóm."""
    if not is_user_in_trip(db, user_id, trip_id):
        raise PermissionError("Người dùng không thuộc chuyến đi này")

    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if not trip:
        raise LookupError("Không tìm thấy chuyến đi")

    # Luôn bao gồm chủ chuyến đi, kể cả khi họ chưa có dòng trong trip_members.
    member_ids = {trip.owner_id}
    member_ids.update(
        user_id_row
        for (user_id_row,) in db.query(TripMember.user_id)
        .filter(TripMember.trip_id == trip_id)
        .all()
    )

    profiles = (
        db.query(UserProfile)
        .filter(UserProfile.user_id.in_(member_ids))
        .all()
    )

    merged: dict[str, Any] = {field: [] for field in LIST_FIELDS}

    for profile in profiles:
        for field in LIST_FIELDS:
            existing = {value.casefold() for value in merged[field]}
            for value in getattr(profile, field) or []:
                if isinstance(value, str) and value.casefold() not in existing:
                    merged[field].append(value)
                    existing.add(value.casefold())

    budget_levels = [profile.budget_level for profile in profiles if profile.budget_level]
    merged["budget_levels_by_member"] = {
        profile.user_id: profile.budget_level or "Trung bình"
        for profile in profiles
    }
    merged["budget_level"] = _conservative_budget(budget_levels)
    merged["member_count"] = len(member_ids)

    return merged


def _conservative_budget(levels: list[str]) -> str:
    """Chọn mức ngân sách thận trọng nhất trong nhóm."""
    order = {"Tiết kiệm": 0, "Trung bình": 1, "Cao": 2}
    known_levels = [level for level in levels if level in order]
    if not known_levels:
        return "Trung bình"
    return min(known_levels, key=order.get)


def update_long_term_memory(
    db: Session,
    *,
    user_id: str,
    messages: list[str],
    actions: list[PlaceAction],
    generate_json: Callable,
) -> ProfilePatch:
    """Trích xuất sở thích bền vững rồi bổ sung vào hồ sơ cá nhân."""
    profile = (
        db.query(UserProfile)
        .filter(UserProfile.user_id == user_id)
        .first()
    )
    if not profile:
        raise LookupError("Không tìm thấy hồ sơ người dùng")

    patch = extract_preferences(messages, actions, generate_json)
    data = patch.to_db_patch()

    for field in LIST_FIELDS:
        values = list(getattr(profile, field) or [])
        seen = {value.casefold() for value in values if isinstance(value, str)}

        for value in data.get(field, []):
            if value.casefold() not in seen:
                values.append(value)
                seen.add(value.casefold())

        setattr(profile, field, values)

    if data.get("budget_level"):
        profile.budget_level = data["budget_level"]

    db.commit()
    db.refresh(profile)
    return patch


def generate_preferences_with_gemini(
    instruction: str,
    payload: dict[str, Any],
    response_model,
) -> str:
    """Gọi Gemini để trích xuất sở thích từ tin nhắn và phản hồi."""
    import json
    from fastapi import HTTPException

    if not settings.GEMINI_API_KEY:
        raise HTTPException(
            status_code=503,
            detail="Chưa cấu hình GEMINI_API_KEY",
        )

    body = {
        "systemInstruction": {"parts": [{"text": instruction}]},
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"text": json.dumps(payload, ensure_ascii=False)}
                ],
            }
        ],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.0,
        },
    }

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{settings.GEMINI_MODEL}:generateContent"
    )

    try:
        with httpx.Client(timeout=30) as client:
            response = client.post(
                url,
                headers={"x-goog-api-key": settings.GEMINI_API_KEY},
                json=body,
            )
            response.raise_for_status()

        return response.json()["candidates"][0]["content"]["parts"][0]["text"]

    except (httpx.HTTPError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(
            status_code=502,
            detail="Không thể trích xuất sở thích từ Gemini",
        ) from exc