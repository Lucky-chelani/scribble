from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import (
    create_access_token,
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
    verify_password,
)
from app.models.user import User, UserRole
from app.repositories.auth_session_repository import AuthSessionRepository
from app.repositories.user_repository import UserRepository


class EmailAlreadyRegisteredError(Exception):
    pass


class InvalidCredentialsError(Exception):
    pass


class InvalidRefreshTokenError(Exception):
    pass


# Unknown email par bhi password verify karte hain, taaki response time
# se pata na chale ki email registered hai ya nahi.
_DUMMY_HASH = hash_password("dummy-password-for-timing")


class AuthService:

    def __init__(self):
        self.users = UserRepository()
        self.sessions = AuthSessionRepository()

    def signup(
        self,
        db: Session,
        email: str,
        password: str,
        *,
        name: str | None = None,
        phone: str | None = None,
    ) -> User:
        email = email.strip().lower()

        if self.users.get_by_email(db, email):
            raise EmailAlreadyRegisteredError()

        bootstrap_email = (
            settings.initial_admin_email.strip().lower()
            if settings.initial_admin_email
            else None
        )
        role = UserRole.ADMIN if bootstrap_email and email == bootstrap_email else UserRole.CUSTOMER

        try:
            return self.users.create(
                db=db,
                email=email,
                password_hash=hash_password(password),
                name=name,
                phone=phone,
                role=role,
            )
        except IntegrityError:
            # Do requests ek saath aayein to DB ka UNIQUE constraint rokta hai.
            db.rollback()
            raise EmailAlreadyRegisteredError()

    def login(
        self, db: Session, email: str, password: str
    ) -> tuple[User, str, str]:
        email = email.strip().lower()
        user = self.users.get_by_email(db, email)

        if user is None:
            verify_password(password, _DUMMY_HASH)
            raise InvalidCredentialsError()

        if not verify_password(password, user.password_hash):
            raise InvalidCredentialsError()

        access_token, refresh_token = self._issue_tokens(db, user.id)
        return user, access_token, refresh_token

    def refresh(self, db: Session, refresh_token: str) -> tuple[str, str]:
        session = self.sessions.get_by_token_hash(
            db, hash_refresh_token(refresh_token)
        )

        if session is None:
            raise InvalidRefreshTokenError()

        if session.revoked_at is not None:
            # Purana (pehle se revoke) token dobara aaya: chori ka shak.
            # Is user ki saari sessions band kar do.
            self.sessions.revoke_all_for_user(db, session.user_id)
            raise InvalidRefreshTokenError()

        expires_at = session.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= datetime.now(timezone.utc):
            raise InvalidRefreshTokenError()

        # Rotation: purani session revoke, nayi issue.
        self.sessions.revoke(db, session)
        return self._issue_tokens(db, session.user_id)

    def logout(self, db: Session, user_id: UUID, refresh_token: str) -> None:
        session = self.sessions.get_by_token_hash(
            db, hash_refresh_token(refresh_token)
        )

        # Sirf apni hi session revoke ho sakti hai. Na mile to chup-chaap theek hai.
        if (
            session is not None
            and session.user_id == user_id
            and session.revoked_at is None
        ):
            self.sessions.revoke(db, session)

    def _issue_tokens(self, db: Session, user_id: UUID) -> tuple[str, str]:
        raw_refresh = generate_refresh_token()
        expires_at = datetime.now(timezone.utc) + timedelta(
            days=settings.refresh_token_expire_days
        )
        self.sessions.create(
            db,
            user_id=user_id,
            refresh_token_hash=hash_refresh_token(raw_refresh),
            expires_at=expires_at,
        )
        return create_access_token(str(user_id)), raw_refresh