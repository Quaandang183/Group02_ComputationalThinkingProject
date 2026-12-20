"""Read-only Trip Assistant API router (BE-04).

Exposes POST /api/v1/trips/{trip_id}/assistant/chat, delegating all NLU and answer
generation strictly to app.modules.planning.assistant_service.answer_trip_question().
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from limits import parse as parse_rate_limit
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.core.security import get_user_or_ip_key
from app.database.connection import get_db
from app.database.models import User
from app.modules.planning.assistant_context import (
    InvalidCurrentItemError,
    build_authorized_trip_snapshot,
    validate_assistant_proposals,
)
from app.modules.planning.assistant_schemas import (
    AssistantChatRequest,
    AssistantChatResponse,
    AssistantProposalOut,
)
from app.modules.planning.assistant_service import answer_trip_question
from app.modules.planning.schedule_constraints import LOCAL_TZ

logger = logging.getLogger(__name__)
router = APIRouter()

ASSISTANT_RATE_LIMIT = "30/minute"
_ASSISTANT_LIMIT_ITEM = parse_rate_limit(ASSISTANT_RATE_LIMIT)


def _local_now() -> datetime:
    """Return current timezone-aware timestamp in Asia/Ho_Chi_Minh."""
    return datetime.now(LOCAL_TZ)


def require_assistant_rate_limit(request: Request) -> None:
    """Per-user (fallback IP) rate limit for chatbot requests using the shared SlowAPI limiter."""
    active_limiter = getattr(request.app.state, "limiter", None)
    if active_limiter is None or not getattr(active_limiter, "enabled", True):
        return

    client_key = get_user_or_ip_key(request)
    route = request.scope.get("route")
    route_key = getattr(route, "path", request.url.path)
    if not active_limiter._limiter.hit(_ASSISTANT_LIMIT_ITEM, client_key, route_key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": "RATE_LIMIT_EXCEEDED",
                "message": "Bạn đang hỏi trợ lý quá nhanh. Vui lòng thử lại sau ít phút.",
            },
        )


@router.post(
    "/{trip_id}/assistant/chat",
    response_model=AssistantChatResponse,
    dependencies=[Depends(require_assistant_rate_limit)],
)
async def assistant_chat(
    trip_id: str,
    payload: AssistantChatRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> AssistantChatResponse:
    """Read-only trip assistant endpoint backed by authorized DB snapshot and assistant_service."""
    now = _local_now()
    today = now.date()
    captured: dict[str, Any] = {}

    async def _load_snapshot(requested_trip_id: str, requested_user_id: str) -> dict[str, Any] | None:
        if requested_trip_id != trip_id or requested_user_id != user.id:
            return None
        snapshot = build_authorized_trip_snapshot(
            db,
            trip_id=requested_trip_id,
            user_id=requested_user_id,
            current_item_id=payload.current_item_id,
            today=today,
            now=now,
        )
        if snapshot is not None:
            captured["snapshot"] = snapshot
        return snapshot

    try:
        result = await answer_trip_question(
            trip_id,
            user.id,
            payload.message,
            _load_snapshot,
            today=today,
        )
    except InvalidCurrentItemError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "INVALID_CURRENT_ITEM", "message": str(exc)},
        ) from exc
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "TRIP_NOT_FOUND", "message": "Không tìm thấy chuyến đi."},
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "INVALID_ASSISTANT_REQUEST", "message": "Câu hỏi hoặc ngữ cảnh chuyến đi chưa hợp lệ."},
        ) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Database error while loading assistant snapshot for trip %s", trip_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": "INTERNAL_ERROR",
                "message": "Không thể tải dữ liệu chuyến đi lúc này. Vui lòng thử lại sau.",
            },
        ) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Unexpected assistant_service failure for trip %s", trip_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "ASSISTANT_UNAVAILABLE",
                "message": "Trợ lý hiện tạm thời không khả dụng. Vui lòng thử lại sau.",
            },
        ) from exc

    snapshot = captured.get("snapshot")
    if not isinstance(snapshot, dict) or snapshot.get("trip_id") != trip_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "TRIP_NOT_FOUND", "message": "Không tìm thấy chuyến đi."},
        )

    validated_proposals = [
        AssistantProposalOut.model_validate(item)
        for item in validate_assistant_proposals(result.proposals, snapshot, trip_id)
    ]

    return AssistantChatResponse(
        trip_id=trip_id,
        answer=result.answer,
        reminders=list(result.reminders),
        proposals=validated_proposals,
        requires_confirmation=bool(validated_proposals),
        revision=int(snapshot.get("revision", 1)),
        generated_at=now.isoformat(),
    )
