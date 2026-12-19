from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.dependencies import (
    CallAccessActor,
    get_call_or_worker_actor,
    get_current_user,
)
from app.database.session import get_db
from app.models.user import User
from app.schemas.recording import (
    PlaybackUrlResponse,
    RecordingCompleteRequest,
    RecordingResponse,
    RecordingUploadRequest,
    RecordingUploadResponse,
)
from app.services.call_service import CallNotFoundError
from app.services.recording_service import (
    InvalidObjectKeyError,
    RecordingAlreadyExistsError,
    RecordingNotFoundError,
    RecordingService,
    RecordingTooLargeError,
    UploadNotFoundError,
)
from app.services.storage_service import StorageNotConfiguredError, get_storage

router = APIRouter(tags=["Recordings"])

service = RecordingService()


def get_storage_or_503():
    try:
        return get_storage()
    except StorageNotConfiguredError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Recording storage is not configured",
        )


def _call_not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Call not found")


def _recording_not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail="Recording not found"
    )


def _already_exists() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Recording already exists for this call",
    )


@router.post(
    "/api/calls/{call_id}/recording/upload-url",
    response_model=RecordingUploadResponse,
)
def create_upload_url(
    call_id: UUID,
    payload: RecordingUploadRequest,
    db: Session = Depends(get_db),
    actor: CallAccessActor = Depends(get_call_or_worker_actor),
    storage=Depends(get_storage_or_503),
):
    is_worker_or_session = actor.actor_type in {"voice_worker", "voice_session"}
    user_id = actor.user.id if actor.user else None
    user_role = actor.user.role if actor.user else None
    try:
        return service.create_upload_url(
            db,
            user_id,
            call_id,
            payload.format,
            storage,
            user_role=user_role,
            is_worker_or_session=is_worker_or_session,
            session_call_id=actor.session_call_id,
        )
    except CallNotFoundError:
        raise _call_not_found()
    except RecordingAlreadyExistsError:
        raise _already_exists()


@router.post(
    "/api/calls/{call_id}/recording/complete",
    response_model=RecordingResponse,
    status_code=status.HTTP_201_CREATED,
)
def complete_upload(
    call_id: UUID,
    payload: RecordingCompleteRequest,
    db: Session = Depends(get_db),
    actor: CallAccessActor = Depends(get_call_or_worker_actor),
    storage=Depends(get_storage_or_503),
):
    is_worker_or_session = actor.actor_type in {"voice_worker", "voice_session"}
    user_id = actor.user.id if actor.user else None
    user_role = actor.user.role if actor.user else None
    try:
        return service.complete_upload(
            db,
            user_id,
            call_id,
            payload.object_key,
            payload.duration_seconds,
            storage,
            user_role=user_role,
            is_worker_or_session=is_worker_or_session,
            session_call_id=actor.session_call_id,
        )
    except CallNotFoundError:
        raise _call_not_found()
    except RecordingAlreadyExistsError:
        raise _already_exists()
    except InvalidObjectKeyError:
        raise HTTPException(
            status_code=422,
            detail="Invalid object key",
        )
    except UploadNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Recording file has not been uploaded",
        )
    except RecordingTooLargeError:
        raise HTTPException(
            status_code=413,
            detail="Recording file is too large",
        )


@router.get("/api/calls/{call_id}/recording", response_model=RecordingResponse)
def get_recording(
    call_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return service.get_recording(
            db, current_user.id, call_id, user_role=current_user.role
        )
    except CallNotFoundError:
        raise _call_not_found()
    except RecordingNotFoundError:
        raise _recording_not_found()


@router.get(
    "/api/calls/{call_id}/recording/playback-url",
    response_model=PlaybackUrlResponse,
)
def get_playback_url(
    call_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    storage=Depends(get_storage_or_503),
):
    try:
        return service.get_playback_url(
            db,
            current_user.id,
            call_id,
            storage,
            user_role=current_user.role,
        )
    except CallNotFoundError:
        raise _call_not_found()
    except RecordingNotFoundError:
        raise _recording_not_found()