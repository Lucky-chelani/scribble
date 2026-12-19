import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.recording import Recording


def get_by_call(db: Session, call_id: uuid.UUID) -> Recording | None:
    stmt = select(Recording).where(Recording.call_id == call_id)
    return db.execute(stmt).scalar_one_or_none()


def create(
    db: Session,
    *,
    call_id: uuid.UUID,
    storage_key: str,
    duration_seconds: int | None,
    format: str,
) -> Recording:
    delete_after = datetime.now(timezone.utc) + timedelta(
        days=settings.recording_retention_days
    )
    recording = Recording(
        call_id=call_id,
        storage_url=storage_key,
        duration_seconds=duration_seconds,
        format=format,
        delete_after=delete_after,
    )
    db.add(recording)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise
    db.refresh(recording)
    return recording