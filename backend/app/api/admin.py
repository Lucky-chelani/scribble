from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.dependencies import require_admin, require_staff
from app.database.session import get_db
from app.models.call import Call
from app.models.call_analysis import CallAnalysis
from app.models.order import OrderRecord
from app.models.payment import PaymentRecord
from app.models.recording import Recording
from app.models.ticket import Ticket, TicketStatus
from app.models.ticket_event import TicketEvent
from app.models.tool_call import ToolCall
from app.models.user import User, UserRole
from app.repositories.call_repository import CallRepository
from app.repositories.ticket_repository import TicketRepository
from app.schemas.admin import (
    AdminTicketAssignRequest,
    AdminTicketDetailResponse,
    AdminTicketListResponse,
    AdminTicketUpdate,
    AdminUserListItem,
    AdminUserListResponse,
    AdminUserRoleUpdate,
    AnalyticsOverviewResponse,
    KnowledgeChunkCreate,
    KnowledgeChunkResponse,
    OrderRecordCreate,
    OrderRecordResponse,
    OutboundCallRequest,
    PaymentRecordCreate,
    PaymentRecordResponse,
    TicketEventResponse,
)
from app.schemas.call import CallResponse
from app.schemas.order import AdminOrderUpdate, SeedOrdersResponse
from app.schemas.ticket import TicketResponse
from app.services.order_service import (
    enrich_ticket_dict,
    get_payment_for_order,
    seed_orders_for_existing_users,
    serialize_order,
)
from app.services.rag_service import RAGService
from app.services.telephony_service import TelephonyDialError, TelephonyService

router = APIRouter(prefix="/api/admin", tags=["Admin"])

tickets_repo = TicketRepository()
calls_repo = CallRepository()
telephony_service = TelephonyService()
rag_service = RAGService()


def _resolve_ticket(db: Session, identifier: str) -> Ticket:
    try:
        as_uuid = UUID(identifier)
        ticket = tickets_repo.get_by_id(db, as_uuid)
    except ValueError:
        ticket = tickets_repo.get_by_ticket_number(db, identifier)

    if ticket is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket not found",
        )
    return ticket


@router.get("/tickets", response_model=AdminTicketListResponse)
def admin_list_tickets(
    q: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    category: str | None = Query(default=None),
    assigned_to: UUID | None = Query(default=None),
    order_id: str | None = Query(default=None),
    sort_by: Literal["created_at", "updated_at", "status"] = Query(default="created_at"),
    sort_order: Literal["asc", "desc"] = Query(default="desc"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(require_staff),
    db: Session = Depends(get_db),
):
    filters = []
    if q and q.strip():
        term = f"%{q.strip()}%"
        filters.append(
            or_(
                Ticket.ticket_number.ilike(term),
                Ticket.original_query.ilike(term),
                Ticket.guest_email.ilike(term),
                Ticket.guest_name.ilike(term),
                Ticket.order_id.ilike(term),
            )
        )
    if status_filter:
        filters.append(Ticket.status == status_filter.strip().lower())
    if category:
        filters.append(Ticket.category == category.strip().lower())
    if assigned_to:
        filters.append(Ticket.assigned_to == assigned_to)
    if order_id and order_id.strip():
        filters.append(Ticket.order_id == order_id.strip().upper())

    count_stmt = select(func.count()).select_from(Ticket)
    if filters:
        count_stmt = count_stmt.where(*filters)
    total = db.scalar(count_stmt) or 0

    sort_col = getattr(Ticket, sort_by)
    order_expr = sort_col.asc() if sort_order == "asc" else sort_col.desc()

    stmt = select(Ticket)
    if filters:
        stmt = stmt.where(*filters)
    stmt = stmt.order_by(order_expr, Ticket.id.desc()).limit(limit).offset(offset)
    items = list(db.scalars(stmt).all())

    return {
        "items": [enrich_ticket_dict(db, t) for t in items],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get("/tickets/{ticket_id}", response_model=AdminTicketDetailResponse)
def admin_get_ticket_detail(
    ticket_id: str,
    current_user: User = Depends(require_staff),
    db: Session = Depends(get_db),
):
    ticket = _resolve_ticket(db, ticket_id)
    customer_email = None
    if ticket.user_id:
        customer = db.get(User, ticket.user_id)
        if customer:
            customer_email = customer.email

    calls = calls_repo.list_for_ticket(db, ticket_id=ticket.id)
    events = list(
        db.scalars(
            select(TicketEvent)
            .where(TicketEvent.ticket_id == ticket.id)
            .order_by(TicketEvent.created_at.asc(), TicketEvent.id.asc())
        ).all()
    )

    return AdminTicketDetailResponse(
        ticket=TicketResponse.model_validate(enrich_ticket_dict(db, ticket)),
        guest_name=ticket.guest_name,
        guest_email=ticket.guest_email,
        guest_phone=ticket.guest_phone,
        customer_email=customer_email,
        calls=calls,
        events=[TicketEventResponse.model_validate(e) for e in events],
    )


@router.patch("/tickets/{ticket_id}", response_model=TicketResponse)
def admin_update_ticket(
    ticket_id: str,
    payload: AdminTicketUpdate,
    current_user: User = Depends(require_staff),
    db: Session = Depends(get_db),
):
    ticket = _resolve_ticket(db, ticket_id)
    old_status = ticket.status

    if (
        payload.status is None
        and payload.assigned_to is None
        and not payload.unassign
        and payload.category is None
        and payload.note is None
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="At least one field must be provided to update the ticket",
        )

    event_note = payload.note.strip() if payload.note else None
    if payload.unassign:
        ticket.assigned_to = None
        if not event_note:
            event_note = "Ticket unassigned"
    elif payload.assigned_to is not None:
        assignee = db.get(User, payload.assigned_to)
        if assignee is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Assigned user not found",
            )
        ticket.assigned_to = payload.assigned_to
        if not event_note:
            event_note = f"Assigned to {assignee.name or assignee.email}"

    if payload.category is not None:
        ticket.category = payload.category.strip().lower() or None

    new_status = payload.status if payload.status is not None else ticket.status
    ticket.status = new_status

    event_type = (
        "status_changed"
        if payload.status and payload.status != old_status
        else ("assigned" if (payload.assigned_to is not None or payload.unassign) else "updated")
    )
    db.add(
        TicketEvent(
            ticket_id=ticket.id,
            actor_id=current_user.id,
            actor_type=current_user.role,
            event_type=event_type,
            from_status=old_status,
            to_status=new_status,
            note=event_note,
        )
    )
    db.commit()
    db.refresh(ticket)
    return enrich_ticket_dict(db, ticket)


@router.patch("/tickets/{ticket_id}/assign", response_model=TicketResponse)
def admin_assign_ticket(
    ticket_id: str,
    payload: AdminTicketAssignRequest,
    current_user: User = Depends(require_staff),
    db: Session = Depends(get_db),
):
    ticket = _resolve_ticket(db, ticket_id)
    if payload.assigned_to is None:
        ticket.assigned_to = None
        note = payload.note.strip() if payload.note else "Ticket unassigned"
    else:
        assignee = db.get(User, payload.assigned_to)
        if assignee is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Staff member not found",
            )
        ticket.assigned_to = assignee.id
        note = payload.note.strip() if payload.note else f"Assigned to {assignee.name or assignee.email}"

    db.add(
        TicketEvent(
            ticket_id=ticket.id,
            actor_id=current_user.id,
            actor_type=current_user.role,
            event_type="assigned",
            from_status=ticket.status,
            to_status=ticket.status,
            note=note,
        )
    )
    db.commit()
    db.refresh(ticket)
    return enrich_ticket_dict(db, ticket)


@router.get("/analytics/overview", response_model=AnalyticsOverviewResponse)
def admin_analytics_overview(
    from_date: datetime | None = Query(default=None),
    to_date: datetime | None = Query(default=None),
    current_user: User = Depends(require_staff),
    db: Session = Depends(get_db),
):
    ticket_filters = []
    call_filters = []
    if from_date is not None:
        ticket_filters.append(Ticket.created_at >= from_date)
        call_filters.append(Call.created_at >= from_date)
    if to_date is not None:
        ticket_filters.append(Ticket.created_at <= to_date)
        call_filters.append(Call.created_at <= to_date)

    t_stmt = select(Ticket)
    if ticket_filters:
        t_stmt = t_stmt.where(*ticket_filters)
    tickets = list(db.scalars(t_stmt).all())
    total_tickets = len(tickets)

    tickets_by_status: dict[str, int] = {
        TicketStatus.OPEN: 0,
        TicketStatus.IN_PROGRESS: 0,
        TicketStatus.RESOLVED: 0,
        TicketStatus.ESCALATED: 0,
        TicketStatus.CLOSED: 0,
    }
    tickets_by_category: dict[str, int] = {}
    for t in tickets:
        tickets_by_status[t.status] = tickets_by_status.get(t.status, 0) + 1
        cat = t.category or "uncategorized"
        tickets_by_category[cat] = tickets_by_category.get(cat, 0) + 1

    c_stmt = select(Call)
    if call_filters:
        c_stmt = c_stmt.where(*call_filters)
    calls = list(db.scalars(c_stmt).all())
    total_calls = len(calls)

    calls_by_status: dict[str, int] = {}
    durations: list[float] = []
    for c in calls:
        calls_by_status[c.status] = calls_by_status.get(c.status, 0) + 1
        if c.started_at and c.ended_at:
            diff = (c.ended_at - c.started_at).total_seconds()
            if diff >= 0:
                durations.append(diff)

    if not durations:
        rec_durations = list(
            db.scalars(
                select(Recording.duration_seconds).where(
                    Recording.duration_seconds.is_not(None)
                )
            ).all()
        )
        durations = [float(d) for d in rec_durations if d is not None]

    avg_duration = round(sum(durations) / len(durations), 2) if durations else 0.0

    resolved_count = tickets_by_status.get(TicketStatus.RESOLVED, 0) + tickets_by_status.get(
        TicketStatus.CLOSED, 0
    )
    escalated_count = tickets_by_status.get(TicketStatus.ESCALATED, 0)
    resolution_rate = (
        round((resolved_count / total_tickets) * 100.0, 2) if total_tickets else 0.0
    )
    escalation_rate = (
        round((escalated_count / total_tickets) * 100.0, 2) if total_tickets else 0.0
    )

    analyses = list(db.scalars(select(CallAnalysis)).all())
    sentiment_breakdown: dict[str, int] = {}
    top_intents: dict[str, int] = {}
    for a in analyses:
        if a.sentiment:
            sentiment_breakdown[a.sentiment] = (
                sentiment_breakdown.get(a.sentiment, 0) + 1
            )
        if a.intent:
            top_intents[a.intent] = top_intents.get(a.intent, 0) + 1

    total_tool_calls = db.scalar(select(func.count()).select_from(ToolCall)) or 0

    return AnalyticsOverviewResponse(
        total_tickets=total_tickets,
        tickets_by_status=tickets_by_status,
        tickets_by_category=tickets_by_category,
        total_calls=total_calls,
        calls_by_status=calls_by_status,
        average_call_duration_seconds=avg_duration,
        resolution_rate=resolution_rate,
        escalation_rate=escalation_rate,
        sentiment_breakdown=sentiment_breakdown,
        top_intents=top_intents,
        total_tool_calls=total_tool_calls,
    )


@router.post(
    "/calls/outbound",
    response_model=CallResponse,
    status_code=status.HTTP_201_CREATED,
)
def admin_create_outbound_call(
    payload: OutboundCallRequest,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if payload.call_purpose == "promotional" or payload.caller_id_series == "140":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Promotional outbound calls (140 series) are not permitted; only service calls are allowed",
        )

    ticket = tickets_repo.get_by_id(db, payload.ticket_id)
    if ticket is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket not found",
        )
    if ticket.status in {TicketStatus.RESOLVED, TicketStatus.CLOSED}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Outbound service calls can only be placed for open or in-progress tickets",
        )

    try:
        call = telephony_service.auto_trigger_outbound_call(
            db,
            ticket=ticket,
            phone_number=payload.customer_phone,
            actor_id=current_user.id,
            actor_type=current_user.role,
            raise_on_dial_failure=True,
        )
    except TelephonyDialError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Twilio failed to place outbound call: {exc}",
        )
    if call is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid customer phone number",
        )
    return call


@router.get("/knowledge", response_model=list[KnowledgeChunkResponse])
def admin_list_knowledge(
    current_user: User = Depends(require_staff),
    db: Session = Depends(get_db),
):
    return rag_service.list_chunks(db)


@router.post(
    "/knowledge",
    response_model=KnowledgeChunkResponse,
    status_code=status.HTTP_201_CREATED,
)
def admin_add_knowledge(
    payload: KnowledgeChunkCreate,
    current_user: User = Depends(require_staff),
    db: Session = Depends(get_db),
):
    return rag_service.add_chunk(
        db,
        title=payload.title,
        category=payload.category,
        content=payload.content,
        keywords=payload.keywords,
    )


@router.get("/payments", response_model=list[PaymentRecordResponse])
def admin_list_payments(
    current_user: User = Depends(require_staff),
    db: Session = Depends(get_db),
):
    return list(
        db.scalars(
            select(PaymentRecord).order_by(PaymentRecord.created_at.desc())
        ).all()
    )


@router.post(
    "/payments",
    response_model=PaymentRecordResponse,
    status_code=status.HTTP_201_CREATED,
)
def admin_create_payment(
    payload: PaymentRecordCreate,
    current_user: User = Depends(require_staff),
    db: Session = Depends(get_db),
):
    txn_id = payload.transaction_id.strip().upper()
    existing = db.scalar(
        select(PaymentRecord).where(PaymentRecord.transaction_id == txn_id)
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Payment with this transaction_id already exists",
        )
    rec = PaymentRecord(
        transaction_id=txn_id,
        user_id=payload.user_id,
        customer_email=payload.customer_email.strip().lower() if payload.customer_email else None,
        customer_phone=payload.customer_phone.strip() if payload.customer_phone else None,
        amount=Decimal(str(payload.amount)),
        currency=payload.currency.strip().upper(),
        status=payload.status,
        payment_method=payload.payment_method.strip().lower(),
        order_id=payload.order_id.strip().upper() if payload.order_id else None,
        refund_eta=payload.refund_eta,
    )
    db.add(rec)
    db.commit()
    db.refresh(rec)
    return rec


@router.get("/orders", response_model=list[OrderRecordResponse])
def admin_list_orders(
    q: str | None = Query(default=None),
    user_id: UUID | None = Query(default=None),
    order_state: str | None = Query(default=None),
    shipping_status: str | None = Query(default=None),
    current_user: User = Depends(require_staff),
    db: Session = Depends(get_db),
):
    filters = []
    if q and q.strip():
        term = f"%{q.strip()}%"
        filters.append(
            or_(
                OrderRecord.order_id.ilike(term),
                OrderRecord.transaction_id.ilike(term),
                OrderRecord.customer_email.ilike(term),
                OrderRecord.items_summary.ilike(term),
                OrderRecord.tracking_number.ilike(term),
            )
        )
    if user_id is not None:
        filters.append(OrderRecord.user_id == user_id)
    if order_state:
        filters.append(OrderRecord.order_state == order_state.strip().lower())
    if shipping_status:
        filters.append(OrderRecord.shipping_status == shipping_status.strip().lower())

    stmt = select(OrderRecord)
    if filters:
        stmt = stmt.where(*filters)
    orders = list(db.scalars(stmt.order_by(OrderRecord.created_at.desc())).all())
    return [serialize_order(db, o, include_ticket_count=True) for o in orders]


@router.post(
    "/orders",
    response_model=OrderRecordResponse,
    status_code=status.HTTP_201_CREATED,
)
def admin_create_order(
    payload: OrderRecordCreate,
    current_user: User = Depends(require_staff),
    db: Session = Depends(get_db),
):
    ord_id = payload.order_id.strip().upper()
    existing = db.scalar(
        select(OrderRecord).where(OrderRecord.order_id == ord_id)
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Order with this order_id already exists",
        )
    rec = OrderRecord(
        order_id=ord_id,
        transaction_id=payload.transaction_id.strip().upper() if payload.transaction_id else None,
        user_id=payload.user_id,
        customer_email=payload.customer_email.strip().lower() if payload.customer_email else None,
        customer_phone=payload.customer_phone.strip() if payload.customer_phone else None,
        amount=Decimal(str(payload.amount)),
        order_state=payload.order_state,
        items_summary=payload.items_summary,
        description=payload.description,
        shipping_status=payload.shipping_status,
        tracking_number=payload.tracking_number,
        courier_name=payload.courier_name,
        estimated_delivery=payload.estimated_delivery,
        shipping_address_masked=payload.shipping_address_masked,
    )
    db.add(rec)
    db.commit()
    db.refresh(rec)
    return serialize_order(db, rec, include_ticket_count=True)


@router.patch("/orders/{order_id}", response_model=OrderRecordResponse)
def admin_update_order(
    order_id: str,
    payload: AdminOrderUpdate,
    current_user: User = Depends(require_staff),
    db: Session = Depends(get_db),
):
    clean_id = order_id.strip().upper()
    order = db.scalar(select(OrderRecord).where(OrderRecord.order_id == clean_id))
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found",
        )

    for field in (
        "order_state",
        "shipping_status",
        "tracking_number",
        "courier_name",
        "estimated_delivery",
        "shipping_address_masked",
        "items_summary",
        "description",
    ):
        val = getattr(payload, field)
        if val is not None:
            setattr(order, field, val)

    if payload.payment_status is not None or payload.refund_eta is not None:
        pay = get_payment_for_order(db, order)
        if pay is not None:
            if payload.payment_status is not None:
                pay.status = payload.payment_status
            if payload.refund_eta is not None:
                pay.refund_eta = payload.refund_eta

    db.commit()
    db.refresh(order)
    return serialize_order(db, order, include_ticket_count=True)


@router.post("/orders/seed-for-users", response_model=SeedOrdersResponse)
def admin_seed_orders_for_users(
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Idempotently creates realistic sample orders & payments for every existing user in the database."""
    return seed_orders_for_existing_users(db)


@router.get("/users", response_model=AdminUserListResponse)
def admin_list_users(
    role: str | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    filters = []
    if role:
        filters.append(User.role == role.strip().lower())
    if q and q.strip():
        term = f"%{q.strip()}%"
        filters.append(or_(User.email.ilike(term), User.name.ilike(term)))

    count_stmt = select(func.count()).select_from(User)
    if filters:
        count_stmt = count_stmt.where(*filters)
    total = db.scalar(count_stmt) or 0

    stmt = select(User)
    if filters:
        stmt = stmt.where(*filters)
    stmt = stmt.order_by(User.created_at.desc(), User.id.desc()).limit(limit).offset(offset)
    items = list(db.scalars(stmt).all())

    return {
        "items": [AdminUserListItem.model_validate(u) for u in items],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.patch("/users/{user_id}/role", response_model=AdminUserListItem)
def admin_update_user_role(
    user_id: UUID,
    payload: AdminUserRoleUpdate,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )

    if user.role == UserRole.ADMIN and payload.role != UserRole.ADMIN:
        admin_count = (
            db.scalar(
                select(func.count()).select_from(User).where(User.role == UserRole.ADMIN)
            )
            or 0
        )
        if admin_count <= 1:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot demote the last remaining admin user",
            )

    user.role = payload.role
    db.commit()
    db.refresh(user)
    return AdminUserListItem.model_validate(user)
