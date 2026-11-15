import re
import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.recording import Recording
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

    def create_upload_url(
        self,
        db: Session,
        user_id: uuid.UUID,
        call_id: uuid.UUID,
        audio_format: str,
        storage: S3Storage,
    ) -> dict:
        self._owned_call(db, user_id, call_id)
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
        user_id: uuid.UUID,
        call_id: uuid.UUID,
        object_key: str,
        duration_seconds: int | None,
        storage: S3Storage,
    ) -> Recording:
        self._owned_call(db, user_id, call_id)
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
        self, db: Session, user_id: uuid.UUID, call_id: uuid.UUID
    ) -> Recording:
        self._owned_call(db, user_id, call_id)
        recording = repo.get_by_call(db, call_id)
        if recording is None:
            raise RecordingNotFoundError()
        return recording

    def get_playback_url(
        self,
        db: Session,
        user_id: uuid.UUID,
        call_id: uuid.UUID,
        storage: S3Storage,
    ) -> dict:
        recording = self.get_recording(db, user_id, call_id)
        expires_in = settings.recording_url_expires_seconds
        return {
            "url": storage.create_download_url(recording.storage_url, expires_in),
            "expires_in": expires_in,
        }