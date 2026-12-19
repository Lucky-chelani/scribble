import uuid
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import redact_sensitive_text
from app.models.call import Call
from app.models.ticket import Ticket
from app.models.ticket_event import TicketEvent
from app.models.transcript import Transcript, TranscriptSegment
from app.models.user import User, UserRole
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

    def save_transcript(
        self,
        db: Session,
        user_id: uuid.UUID | None,
        call_id: uuid.UUID,
        data: TranscriptCreate,
        *,
        user_role: str | None = None,
        is_worker_or_session: bool = False,
        session_call_id: uuid.UUID | None = None,
    ) -> Transcript:
        self._resolve_call_for_actor(
            db,
            call_id,
            user_id=user_id,
            user_role=user_role,
            is_worker_or_session=is_worker_or_session,
            session_call_id=session_call_id,
        )

        if repo.get_by_call(db, call_id) is not None:
            raise TranscriptAlreadyExistsError()

        ordered = sorted(data.segments, key=lambda s: s.sequence_no)
        segments = [
            {
                "sequence_no": s.sequence_no,
                "speaker": s.speaker,
                "text": redact_sensitive_text(s.text),
                "start_ms": s.start_ms,
                "end_ms": s.end_ms,
                "confidence": None if s.confidence is None else Decimal(str(s.confidence)),
            }
            for s in ordered
        ]
        if data.full_text:
            full_text = redact_sensitive_text(data.full_text)
        else:
            full_text = "\n".join(f"{s['speaker']}: {s['text']}" for s in segments)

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
        self,
        db: Session,
        user_id: uuid.UUID,
        call_id: uuid.UUID,
        *,
        user_role: str | None = None,
    ) -> Transcript:
        call = self._resolve_call_for_actor(
            db, call_id, user_id=user_id, user_role=user_role
        )
        transcript = repo.get_by_call(db, call_id)
        if transcript is None:
            raise TranscriptNotFoundError()

        if user_role in {UserRole.AGENT, UserRole.ADMIN}:
            db.add(
                TicketEvent(
                    ticket_id=call.ticket_id,
                    actor_id=user_id,
                    actor_type=user_role,
                    event_type="transcript_viewed",
                    note=f"Staff viewed transcript for call {call_id}",
                )
            )
            db.commit()

        return transcript

    def list_segments(
        self,
        db: Session,
        user_id: uuid.UUID,
        call_id: uuid.UUID,
        limit: int,
        offset: int,
        *,
        user_role: str | None = None,
    ) -> tuple[list[TranscriptSegment], int]:
        transcript = self.get_transcript(
            db, user_id, call_id, user_role=user_role
        )
        return repo.list_segments(db, transcript.id, limit, offset)