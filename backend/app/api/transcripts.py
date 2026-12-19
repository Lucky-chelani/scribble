from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.dependencies import (
    CallAccessActor,
    get_call_or_worker_actor,
    get_current_user,
)
from app.database.session import get_db
from app.models.user import User
from app.schemas.transcript import (
    TranscriptCreate,
    TranscriptResponse,
    TranscriptSegmentListResponse,
)
from app.services.call_service import CallNotFoundError
from app.services.transcript_service import (
    TranscriptAlreadyExistsError,
    TranscriptNotFoundError,
    TranscriptService,
)

router = APIRouter(tags=["Transcripts"])

service = TranscriptService()


def _call_not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail="Call not found"
    )


def _transcript_not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail="Transcript not found"
    )


@router.put(
    "/api/calls/{call_id}/transcript",
    response_model=TranscriptResponse,
    status_code=status.HTTP_201_CREATED,
)
def save_transcript(
    call_id: UUID,
    payload: TranscriptCreate,
    db: Session = Depends(get_db),
    actor: CallAccessActor = Depends(get_call_or_worker_actor),
):
    is_worker_or_session = actor.actor_type in {"voice_worker", "voice_session"}
    user_id = actor.user.id if actor.user else None
    user_role = actor.user.role if actor.user else None
    try:
        return service.save_transcript(
            db,
            user_id,
            call_id,
            payload,
            user_role=user_role,
            is_worker_or_session=is_worker_or_session,
            session_call_id=actor.session_call_id,
        )
    except CallNotFoundError:
        raise _call_not_found()
    except TranscriptAlreadyExistsError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Transcript already exists for this call",
        )


@router.get("/api/calls/{call_id}/transcript", response_model=TranscriptResponse)
def get_transcript(
    call_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return service.get_transcript(
            db, current_user.id, call_id, user_role=current_user.role
        )
    except CallNotFoundError:
        raise _call_not_found()
    except TranscriptNotFoundError:
        raise _transcript_not_found()


@router.get(
    "/api/calls/{call_id}/transcript/segments",
    response_model=TranscriptSegmentListResponse,
)
def list_transcript_segments(
    call_id: UUID,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        items, total = service.list_segments(
            db,
            current_user.id,
            call_id,
            limit,
            offset,
            user_role=current_user.role,
        )
    except CallNotFoundError:
        raise _call_not_found()
    except TranscriptNotFoundError:
        raise _transcript_not_found()
    return {"items": items, "total": total, "limit": limit, "offset": offset}