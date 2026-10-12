from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.database.session import get_db
from app.models.call import CallTransport
from app.models.user import User
from app.schemas.call import CallCreate, CallListResponse, CallResponse
from app.services.call_service import (
    CallNotFoundError,
    CallService,
    InvalidCallTransitionError,
)
from app.services.ticket_service import TicketNotFoundError

router = APIRouter(tags=["Calls"])

service = CallService()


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


@router.post("/api/calls/{call_id}/start", response_model=CallResponse)
def start_call(
    call_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return service.start_call(db, current_user.id, call_id)
    except CallNotFoundError:
        raise _call_not_found()
    except InvalidCallTransitionError:
        raise _invalid_transition()


@router.post("/api/calls/{call_id}/end", response_model=CallResponse)
def end_call(
    call_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return service.end_call(db, current_user.id, call_id)
    except CallNotFoundError:
        raise _call_not_found()
    except InvalidCallTransitionError:
        raise _invalid_transition()