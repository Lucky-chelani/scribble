from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.database.session import get_db
from app.models.user import User
from app.schemas.ticket import (
    TicketCreate,
    TicketListResponse,
    TicketResponse,
)
from app.services.order_service import enrich_ticket_dict, get_order_for_user
from app.services.ticket_service import TicketNotFoundError, TicketService

router = APIRouter(prefix="/api/tickets", tags=["Tickets"])

service = TicketService()


@router.post("", response_model=TicketResponse, status_code=status.HTTP_201_CREATED)
def create_ticket(
    payload: TicketCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    clean_order_id = None
    if payload.order_id:
        order = get_order_for_user(db, payload.order_id, current_user)
        if order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Order not found for your account",
            )
        clean_order_id = order.order_id

    try:
        if payload.phone and not current_user.phone:
            current_user.phone = payload.phone.strip()
            db.commit()
        ticket = service.create_ticket(
            db,
            current_user.id,
            payload.original_query,
            payload.category,
            order_id=clean_order_id,
            phone=payload.phone,
            user_phone=current_user.phone,
            auto_call=payload.auto_call,
        )
        return enrich_ticket_dict(db, ticket)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        )


@router.get("", response_model=TicketListResponse)
def list_tickets(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    items = service.list_tickets(db, current_user.id, limit, offset)
    return {"items": items, "limit": limit, "offset": offset}


@router.get("/{ticket_id}", response_model=TicketResponse)
def get_ticket(
    ticket_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        ticket = service.get_ticket(db, ticket_id, current_user.id)
        return enrich_ticket_dict(db, ticket)
    except TicketNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket not found",
        )