import re
import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.call import Call
from app.models.recording import Recording
from app.models.ticket_event import TicketEvent
from app.models.user import UserRole
from app.repositories import recording_repository as repo
from app.repositories import transcript_repository as call_repo
from app.services.call_service import CallNotFoundError
from app.services.storage_service import S3Storage

CONTENT_TYPES = {
    "webm": "audio/webm",
    "ogg": "audio/ogg",
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
    "m4a": "audio/mp4",
}


class RecordingNotFoundError(Exception):
    pass


class RecordingAlreadyExistsError(Exception):
    pass


class InvalidObjectKeyError(Exception):
    pass


class UploadNotFoundError(Exception):
    pass


class RecordingTooLargeError(Exception):
    pass


def parse_object_key(call_id: uuid.UUID, object_key: str) -> str | None:
    """Sahi key ho to uska format (jaise 'webm') lautata hai, warna None."""
    pattern = rf"recordings/{re.escape(str(call_id))}/[0-9a-f]{{32}}\.(webm|ogg|mp3|wav|m4a)"
    match = re.fullmatch(pattern, object_key)
    return match.group(1) if match else None


class RecordingService:
    def _owned_call(self, db: Session, user_id: uuid.UUID, call_id: uuid.UUID):
        call = call_repo.get_call_for_user(db, call_id, user_id)
        if call is None:
            raise CallNotFoundError()
        return call

    def _resolve_call_for_actor(
        self,
        db: Session,
        call_id: uuid.UUID,
        *,
        user_id: uuid.UUID | None = None,
        user_role: str | None = None,
        is_worker_or_session: bool = False,
        session_call_id: uuid.UUID | None = None,
    ) -> Call:
        if is_worker_or_session:
            if session_call_id is not None and session_call_id != call_id:
                raise CallNotFoundError()
            call = db.get(Call, call_id)
            if call is None:
                raise CallNotFoundError()
            return call
        if user_role in {UserRole.AGENT, UserRole.ADMIN}:
            call = db.get(Call, call_id)
            if call is None:
                raise CallNotFoundError()
            return call
        if user_id is None:
            raise CallNotFoundError()
        return self._owned_call(db, user_id, call_id)

    def create_upload_url(
        self,
        db: Session,
        user_id: uuid.UUID | None,
        call_id: uuid.UUID,
        audio_format: str,
        storage: S3Storage,
        *,
        user_role: str | None = None,
        is_worker_or_session: bool = False,
        session_call_id: uuid.UUID | None = None,
    ) -> dict:
        self._resolve_call_for_actor(
            db,
            call_id,
            user_id=user_id,
            user_role=user_role,
            is_worker_or_session=is_worker_or_session,
            session_call_id=session_call_id,
        )
        if repo.get_by_call(db, call_id) is not None:
            raise RecordingAlreadyExistsError()

        object_key = f"recordings/{call_id}/{uuid.uuid4().hex}.{audio_format}"
        content_type = CONTENT_TYPES[audio_format]
        expires_in = settings.recording_url_expires_seconds
        return {
            "upload_url": storage.create_upload_url(object_key, content_type, expires_in),
            "method": "PUT",
            "headers": {"Content-Type": content_type},
            "object_key": object_key,
            "expires_in": expires_in,
        }

    def complete_upload(
        self,
        db: Session,
        user_id: uuid.UUID | None,
        call_id: uuid.UUID,
        object_key: str,
        duration_seconds: int | None,
        storage: S3Storage,
        *,
        user_role: str | None = None,
        is_worker_or_session: bool = False,
        session_call_id: uuid.UUID | None = None,
    ) -> Recording:
        self._resolve_call_for_actor(
            db,
            call_id,
            user_id=user_id,
            user_role=user_role,
            is_worker_or_session=is_worker_or_session,
            session_call_id=session_call_id,
        )
        if repo.get_by_call(db, call_id) is not None:
            raise RecordingAlreadyExistsError()

        audio_format = parse_object_key(call_id, object_key)
        if audio_format is None:
            raise InvalidObjectKeyError()

        info = storage.get_object_info(object_key)
        if info is None or info.size == 0:
            raise UploadNotFoundError()
        if info.size > settings.recording_max_bytes:
            storage.delete_object(object_key)
            raise RecordingTooLargeError()

        try:
            return repo.create(
                db,
                call_id=call_id,
                storage_key=object_key,
                duration_seconds=duration_seconds,
                format=audio_format,
            )
        except IntegrityError:
            raise RecordingAlreadyExistsError()

    def get_recording(
        self,
        db: Session,
        user_id: uuid.UUID,
        call_id: uuid.UUID,
        *,
        user_role: str | None = None,
    ) -> Recording:
        call = self._resolve_call_for_actor(
            db, call_id, user_id=user_id, user_role=user_role
        )
        recording = repo.get_by_call(db, call_id)
        if recording is None:
            raise RecordingNotFoundError()

        if user_role in {UserRole.AGENT, UserRole.ADMIN}:
            db.add(
                TicketEvent(
                    ticket_id=call.ticket_id,
                    actor_id=user_id,
                    actor_type=user_role,
                    event_type="recording_viewed",
                    note=f"Staff accessed recording for call {call_id}",
                )
            )
            db.commit()

        return recording

    def get_playback_url(
        self,
        db: Session,
        user_id: uuid.UUID,
        call_id: uuid.UUID,
        storage: S3Storage,
        *,
        user_role: str | None = None,
    ) -> dict:
        recording = self.get_recording(
            db, user_id, call_id, user_role=user_role
        )
        expires_in = settings.recording_url_expires_seconds
        return {
            "url": storage.create_download_url(recording.storage_url, expires_in),
            "expires_in": expires_in,
        }