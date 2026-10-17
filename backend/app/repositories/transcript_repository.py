import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.call import Call
from app.models.ticket import Ticket
from app.models.transcript import Transcript, TranscriptSegment


def get_call_for_user(db: Session, call_id: uuid.UUID, user_id: uuid.UUID) -> Call | None:
    stmt = (
        select(Call)
        .join(Ticket, Ticket.id == Call.ticket_id)
        .where(Call.id == call_id, Ticket.user_id == user_id)
    )
    return db.execute(stmt).scalar_one_or_none()


def get_by_call(db: Session, call_id: uuid.UUID) -> Transcript | None:
    stmt = select(Transcript).where(Transcript.call_id == call_id)
    return db.execute(stmt).scalar_one_or_none()


def create_with_segments(
    db: Session,
    *,
    call_id: uuid.UUID,
    full_text: str,
    language: str | None,
    segments: list[dict],
) -> Transcript:
    """Transcript aur uske saare segments ek hi transaction mein save hote hain."""
    transcript = Transcript(call_id=call_id, full_text=full_text, language=language)
    db.add(transcript)
    try:
        db.flush()  # transcript.id yahin milti hai
        db.add_all(
            [TranscriptSegment(transcript_id=transcript.id, **s) for s in segments]
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        raise
    db.refresh(transcript)
    return transcript


def list_segments(
    db: Session, transcript_id: uuid.UUID, limit: int, offset: int
) -> tuple[list[TranscriptSegment], int]:
    total = db.execute(
        select(func.count())
        .select_from(TranscriptSegment)
        .where(TranscriptSegment.transcript_id == transcript_id)
    ).scalar_one()
    stmt = (
        select(TranscriptSegment)
        .where(TranscriptSegment.transcript_id == transcript_id)
        .order_by(TranscriptSegment.sequence_no)
        .limit(limit)
        .offset(offset)
    )
    items = list(db.execute(stmt).scalars().all())
    return items, total