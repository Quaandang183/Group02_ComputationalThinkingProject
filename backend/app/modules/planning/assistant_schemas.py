"""Pydantic request and response contracts for the BE-04 Trip Assistant API."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, field_validator


class AssistantChatRequest(BaseModel):
    """Strict read-only chat request; forbids client-supplied identity, role, snapshot, or system prompt."""

    model_config = ConfigDict(extra="forbid")

    message: str
    current_item_id: str | None = None

    @field_validator("message")
    @classmethod
    def _validate_message(cls, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("Tin nhắn phải là chuỗi văn bản hợp lệ.")
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Vui lòng nhập câu hỏi cho trợ lý TripWise.")
        if len(cleaned) > 1000:
            raise ValueError("Câu hỏi không được vượt quá 1000 ký tự.")
        return cleaned

    @field_validator("current_item_id")
    @classmethod
    def _validate_current_item_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("current_item_id phải là chuỗi hợp lệ.")
        cleaned = value.strip()
        if not cleaned:
            return None
        if len(cleaned) > 64:
            raise ValueError("current_item_id vượt quá độ dài cho phép (64 ký tự).")
        return cleaned


class AssistantProposalOut(BaseModel):
    """Validated, confirmation-gated Smart Notice proposal reference."""

    model_config = ConfigDict(extra="forbid")

    trip_id: str
    notice_id: str
    item_id: str
    replacement_place_id: str
    requires_confirmation: bool = True


class AssistantChatResponse(BaseModel):
    """Response envelope returned by POST /api/v1/trips/{trip_id}/assistant/chat."""

    model_config = ConfigDict(extra="forbid")

    trip_id: str
    answer: str
    reminders: list[str]
    proposals: list[AssistantProposalOut]
    requires_confirmation: bool
    revision: int
    generated_at: str
