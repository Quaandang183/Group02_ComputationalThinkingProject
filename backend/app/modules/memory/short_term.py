"""Bộ nhớ ngắn hạn cho phiên lập kế hoạch TripWise."""
from __future__ import annotations

from typing import Annotated, Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.database.models import TripWorkingMemory
from app.database.models import Trip
from app.database.queries import is_user_in_trip


class HardConstraints(BaseModel):
    """Các điều kiện bắt buộc khi tạo hoặc chỉnh sửa lịch trình."""

    model_config = ConfigDict(extra="forbid")

    required_place_ids: list[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    ] = Field(default_factory=list, max_length=50)
    excluded_place_ids: list[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    ] = Field(default_factory=list, max_length=100)
    must_be_indoor: bool | None = None
    accessibility_notes: str | None = Field(default=None, max_length=1000)
    dietary_restrictions: list[str] = Field(default_factory=list, max_length=30)
    daily_start: str = Field(
        default="08:00",
        pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$",
    )
    daily_end: str = Field(
        default="21:00",
        pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$",
    )

    @model_validator(mode="after")
    def validate_daily_window(self) -> "HardConstraints":
        if self.daily_end <= self.daily_start:
            raise ValueError("daily_end phải muộn hơn daily_start")
        return self


def get_working_memory(
    db,
    *,
    user_id: str,
    trip_id: str,
) -> dict[str, Any]:
    """Lấy ngữ cảnh và điều kiện của phiên; chỉ thành viên chuyến đi được truy cập."""
    if not is_user_in_trip(db, user_id, trip_id):
        raise PermissionError("Người dùng không thuộc chuyến đi này")

    row = (
        db.query(TripWorkingMemory)
        .filter(TripWorkingMemory.trip_id == trip_id)
        .first()
    )

    if row:
        return {
            "context": row.context or {},
            "hard_constraints": row.hard_constraints or {},
        }

    return {
        "context": {},
        "hard_constraints": HardConstraints().model_dump(),
    }


def save_working_memory(
    db,
    *,
    user_id: str,
    trip_id: str,
    context_patch: dict[str, Any] | None = None,
    hard_constraints: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Lưu ngữ cảnh phiên và điều kiện bắt buộc vào database."""
    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if not trip or not is_user_in_trip(db, user_id, trip_id):
        raise PermissionError("Không tìm thấy chuyến đi hoặc người dùng không thuộc chuyến đi")

    if hard_constraints is not None and trip.status != "DRAFT":
        raise ValueError("Chỉ được sửa điều kiện khi chuyến đi còn ở trạng thái DRAFT")

    row = (
        db.query(TripWorkingMemory)
        .filter(TripWorkingMemory.trip_id == trip_id)
        .first()
    )

    if not row:
        row = TripWorkingMemory(
            trip_id=trip_id,
            owner_id=trip.owner_id,
            context={},
            hard_constraints={},
        )
        db.add(row)

    if context_patch:
        # Cập nhật từng khóa để không làm mất ngữ cảnh đã lưu trước đó.
        row.context = {**(row.context or {}), **context_patch}

    if hard_constraints is not None:
        validated = HardConstraints.model_validate(hard_constraints)
        row.hard_constraints = validated.model_dump()

    db.commit()
    db.refresh(row)

    return {
        "context": row.context or {},
        "hard_constraints": row.hard_constraints or {},
        "updated_at": row.updated_at,
    }


def clear_working_memory(
    db,
    *,
    user_id: str,
    trip_id: str,
) -> bool:
    """Xóa bộ nhớ phiên của chuyến đi."""
    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if not trip or not is_user_in_trip(db, user_id, trip_id):
        raise PermissionError("Không tìm thấy chuyến đi hoặc người dùng không thuộc chuyến đi")

    row = (
        db.query(TripWorkingMemory)
        .filter(TripWorkingMemory.trip_id == trip_id)
        .first()
    )
    if not row:
        return False

    db.delete(row)
    db.commit()
    return True