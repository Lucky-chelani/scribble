from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models.auth_session import AuthSession


class AuthSessionRepository:

    def create(
        self,
        db: Session,
        user_id: UUID,
        refresh_token_hash: str,
        expires_at: datetime,
    ) -> AuthSession:
        session = AuthSession(
            user_id=user_id,
            refresh_token_hash=refresh_token_hash,
            expires_at=expires_at,
        )
        db.add(session)
        db.commit()
        db.refresh(session)
        return session

    def get_by_token_hash(
        self, db: Session, refresh_token_hash: str
    ) -> AuthSession | None:
        return db.scalar(
            select(AuthSession).where(
                AuthSession.refresh_token_hash == refresh_token_hash
            )
        )

    def revoke(self, db: Session, session: AuthSession) -> None:
        session.revoked_at = datetime.now(timezone.utc)
        db.commit()

    def revoke_all_for_user(self, db: Session, user_id: UUID) -> None:
        db.execute(
            update(AuthSession)
            .where(
                AuthSession.user_id == user_id,
                AuthSession.revoked_at.is_(None),
            )
            .values(revoked_at=datetime.now(timezone.utc))
        )
        db.commit()