from datetime import datetime, timezone
from uuid import UUID

import jwt
from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from app.api.public import verify_ticket_link_or_user
from app.core.dependencies import bearer, get_current_user, users as user_repo
from app.core.security import decode_access_token, decode_voice_session_token
from app.database.session import get_db
from app.models.call import Call, CallStatus, CallTransport
from app.models.ticket import Ticket
from app.models.user import User, UserRole
from app.repositories.call_repository import CallRepository
from app.schemas.call import (
    CallActionRequest,
    CallCreate,
    CallListResponse,
    CallResponse,
)
from app.services.call_service import (
    CallNotFoundError,
    CallService,
    InvalidCallTransitionError,
)
from app.services.ticket_service import TicketNotFoundError

router = APIRouter(tags=["Calls"])

service = CallService()
calls_repo = CallRepository()


def _ticket_not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found"
    )


def _call_not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail="Call not found"
    )


def _invalid_transition() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Call status does not allow this action",
    )


@router.post(
    "/api/tickets/{ticket_id}/calls",
    response_model=CallResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_call(
    ticket_id: UUID,
    payload: CallCreate | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    transport = payload.transport if payload else CallTransport.BROWSER
    try:
        return service.create_call(db, current_user.id, ticket_id, transport)
    except TicketNotFoundError:
        raise _ticket_not_found()


@router.get("/api/tickets/{ticket_id}/calls", response_model=CallListResponse)
def list_calls(
    ticket_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        items = service.list_calls(db, current_user.id, ticket_id)
    except TicketNotFoundError:
        raise _ticket_not_found()
    return {"items": items}


@router.get("/api/calls/{call_id}", response_model=CallResponse)
def get_call(
    call_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return service.get_call(db, current_user.id, call_id)
    except CallNotFoundError:
        raise _call_not_found()


def _authorize_call_action(
    db: Session,
    call_id: UUID,
    *,
    credentials: HTTPAuthorizationCredentials | None,
    link_key: str | None,
) -> Call:
    """Allows call owner, staff, matching voice_session JWT, or guest holding a valid ticket link_key."""
    if credentials is None and not link_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )

    call = db.get(Call, call_id)
    session_call_id: UUID | None = None
    current_user: User | None = None

    if credentials is not None:
        token = credentials.credentials
        try:
            payload = decode_voice_session_token(token)
            session_call_id = UUID(payload["sub"])
        except (jwt.InvalidTokenError, KeyError, ValueError):
            try:
                payload = decode_access_token(token)
                user_id = UUID(payload["sub"])
                current_user = user_repo.get_by_id(db, user_id)
            except (jwt.InvalidTokenError, KeyError, ValueError):
                current_user = None
            if current_user is None and not link_key:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid or expired token",
                    headers={"WWW-Authenticate": "Bearer"},
                )

    if call is None:
        raise _call_not_found()

    if session_call_id is not None:
        if session_call_id != call.id:
            raise _call_not_found()
        return call

    ticket = db.get(Ticket, call.ticket_id)
    if ticket is None:
        raise _call_not_found()

    if current_user is not None and (
        current_user.role in {UserRole.AGENT, UserRole.ADMIN}
        or (ticket.user_id is not None and ticket.user_id == current_user.id)
    ):
        return call

    try:
        verify_ticket_link_or_user(ticket, link_key, current_user)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_404_NOT_FOUND:
            raise _call_not_found()
        raise
    return call


@router.post("/api/calls/{call_id}/start", response_model=CallResponse)
def start_call(
    call_id: UUID,
    payload: CallActionRequest | None = None,
    key: str | None = Query(default=None),
    x_ticket_key: str | None = Header(default=None),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    provided_key = (payload.link_key if payload else None) or x_ticket_key or key
    call = _authorize_call_action(
        db, call_id, credentials=credentials, link_key=provided_key
    )
    changed = calls_repo.transition(
        db,
        call=call,
        from_status=CallStatus.CREATED,
        to_status=CallStatus.IN_PROGRESS,
        started_at=datetime.now(timezone.utc),
    )
    if not changed:
        raise _invalid_transition()
    return call


@router.post("/api/calls/{call_id}/end", response_model=CallResponse)
def end_call(
    call_id: UUID,
    payload: CallActionRequest | None = None,
    key: str | None = Query(default=None),
    x_ticket_key: str | None = Header(default=None),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    provided_key = (payload.link_key if payload else None) or x_ticket_key or key
    call = _authorize_call_action(
        db, call_id, credentials=credentials, link_key=provided_key
    )
    changed = calls_repo.transition(
        db,
        call=call,
        from_status=CallStatus.IN_PROGRESS,
        to_status=CallStatus.COMPLETED,
        ended_at=datetime.now(timezone.utc),
    )
    if not changed:
        raise _invalid_transition()
    return call