import uuid
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.transcript import Transcript, TranscriptSegment
from app.repositories import transcript_repository as repo
from app.schemas.transcript import TranscriptCreate
from app.services.call_service import CallNotFoundError


class TranscriptNotFoundError(Exception):
    pass


class TranscriptAlreadyExistsError(Exception):
    pass


class TranscriptService:
    def _owned_call(self, db: Session, user_id: uuid.UUID, call_id: uuid.UUID):
        call = repo.get_call_for_user(db, call_id, user_id)
        if call is None:
            raise CallNotFoundError()
        return call

    def save_transcript(
        self,
        db: Session,
        user_id: uuid.UUID,
        call_id: uuid.UUID,
        data: TranscriptCreate,
    ) -> Transcript:
        self._owned_call(db, user_id, call_id)

        if repo.get_by_call(db, call_id) is not None:
            raise TranscriptAlreadyExistsError()

        ordered = sorted(data.segments, key=lambda s: s.sequence_no)
        full_text = data.full_text or "\n".join(f"{s.speaker}: {s.text}" for s in ordered)
        segments = [
            {
                "sequence_no": s.sequence_no,
                "speaker": s.speaker,
                "text": s.text,
                "start_ms": s.start_ms,
                "end_ms": s.end_ms,
                "confidence": None if s.confidence is None else Decimal(str(s.confidence)),
            }
            for s in ordered
        ]
        try:
            return repo.create_with_segments(
                db,
                call_id=call_id,
                full_text=full_text,
                language=data.language,
                segments=segments,
            )
        except IntegrityError:
            # do requests ek saath aayi aur dusri ne pehle save kar diya
            raise TranscriptAlreadyExistsError()

    def get_transcript(
        self, db: Session, user_id: uuid.UUID, call_id: uuid.UUID
    ) -> Transcript:
        self._owned_call(db, user_id, call_id)
        transcript = repo.get_by_call(db, call_id)
        if transcript is None:
            raise TranscriptNotFoundError()
        return transcript

    def list_segments(
        self,
        db: Session,
        user_id: uuid.UUID,
        call_id: uuid.UUID,
        limit: int,
        offset: int,
    ) -> tuple[list[TranscriptSegment], int]:
        transcript = self.get_transcript(db, user_id, call_id)
        return repo.list_segments(db, transcript.id, limit, offset)