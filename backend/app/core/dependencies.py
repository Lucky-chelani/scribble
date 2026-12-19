from uuid import UUID

import jwt
from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import decode_access_token, decode_voice_session_token
from app.database.session import get_db
from app.models.user import User, UserRole
from app.repositories.user_repository import UserRepository

bearer = HTTPBearer(auto_error=False)
users = UserRepository()


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    if credentials is None:
        raise _unauthorized("Not authenticated")

    try:
        payload = decode_access_token(credentials.credentials)
        user_id = UUID(payload["sub"])
    except (jwt.InvalidTokenError, KeyError, ValueError):
        raise _unauthorized("Invalid or expired token")

    user = users.get_by_id(db, user_id)
    if user is None:
        raise _unauthorized("Invalid or expired token")

    return user


def get_optional_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> User | None:
    if credentials is None:
        return None
    try:
        payload = decode_access_token(credentials.credentials)
        user_id = UUID(payload["sub"])
    except (jwt.InvalidTokenError, KeyError, ValueError):
        return None
    return users.get_by_id(db, user_id)


def require_staff(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role not in {UserRole.AGENT, UserRole.ADMIN}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Staff privileges required",
        )
    return current_user


def require_admin(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != UserRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required",
        )
    return current_user


class CallAccessActor:
    def __init__(
        self,
        *,
        actor_type: str,
        user: User | None = None,
        session_call_id: UUID | None = None,
    ):
        self.actor_type = actor_type
        self.user = user
        self.session_call_id = session_call_id


def get_call_or_worker_actor(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    x_voice_worker_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> CallAccessActor:
    """Allows voice worker key, voice_session JWT, or authenticated user JWT."""
    if (
        settings.voice_worker_secret
        and x_voice_worker_key
        and x_voice_worker_key == settings.voice_worker_secret
    ):
        return CallAccessActor(actor_type="voice_worker")

    if credentials is None:
        raise _unauthorized("Not authenticated")

    token = credentials.credentials
    # First check if it's a voice_session JWT
    try:
        payload = decode_voice_session_token(token)
        return CallAccessActor(
            actor_type="voice_session",
            session_call_id=UUID(payload["sub"]),
        )
    except (jwt.InvalidTokenError, KeyError, ValueError):
        pass

    # Otherwise validate as standard user access token
    try:
        payload = decode_access_token(token)
        user_id = UUID(payload["sub"])
    except (jwt.InvalidTokenError, KeyError, ValueError):
        raise _unauthorized("Invalid or expired token")

    user = users.get_by_id(db, user_id)
    if user is None:
        raise _unauthorized("Invalid or expired token")

    return CallAccessActor(actor_type=user.role, user=user)