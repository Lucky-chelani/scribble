import json
import uuid
from datetime import datetime
from typing import Literal
from uuid import UUID

from decimal import Decimal
from xml.sax.saxutils import escape as xml_escape

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.dependencies import require_admin, require_staff
from app.core.security import mask_phone
from app.database.session import get_db
from app.models.call import Call, CallTransport
from app.models.call_analysis import CallAnalysis
from app.models.order import OrderRecord
from app.models.payment import PaymentRecord
from app.models.recording import Recording
from app.models.ticket import Ticket, TicketStatus
from app.models.ticket_event import TicketEvent
from app.models.tool_call import ToolCall
from app.models.user import User
from app.repositories.call_repository import CallRepository
from app.repositories.ticket_repository import TicketRepository
from app.schemas.admin import (
    AdminTicketDetailResponse,
    AdminTicketListResponse,
    AdminTicketUpdate,
    AnalyticsOverviewResponse,
    ExotelStatusCallbackRequest,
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
from app.schemas.ticket import TicketResponse
from app.services.rag_service import RAGService
from app.services.telephony_service import TelephonyService

router = APIRouter(tags=["Admin & Telephony"])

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


@router.get(
    "/api/admin/tickets",
    response_model=AdminTicketListResponse,
)
def admin_list_tickets(
    q: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    category: str | None = Query(default=None),
    assigned_to: UUID | None = Query(default=None),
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
            )
        )
    if status_filter:
        filters.append(Ticket.status == status_filter.strip().lower())
    if category:
        filters.append(Ticket.category == category.strip().lower())
    if assigned_to:
        filters.append(Ticket.assigned_to == assigned_to)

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
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get(
    "/api/admin/tickets/{ticket_id}",
    response_model=AdminTicketDetailResponse,
)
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
        ticket=TicketResponse.model_validate(ticket),
        guest_name=ticket.guest_name,
        guest_email=ticket.guest_email,
        guest_phone=ticket.guest_phone,
        customer_email=customer_email,
        calls=calls,
        events=[TicketEventResponse.model_validate(e) for e in events],
    )


@router.patch(
    "/api/admin/tickets/{ticket_id}",
    response_model=TicketResponse,
)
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
        and payload.category is None
        and payload.note is None
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="At least one field must be provided to update the ticket",
        )

    if payload.assigned_to is not None:
        assignee = db.get(User, payload.assigned_to)
        if assignee is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Assigned user not found",
            )
        ticket.assigned_to = payload.assigned_to

    if payload.category is not None:
        ticket.category = payload.category.strip().lower() or None

    new_status = payload.status if payload.status is not None else ticket.status
    ticket.status = new_status

    event_type = "status_changed" if payload.status and payload.status != old_status else (
        "assigned" if payload.assigned_to is not None else "updated"
    )
    db.add(
        TicketEvent(
            ticket_id=ticket.id,
            actor_id=current_user.id,
            actor_type=current_user.role,
            event_type=event_type,
            from_status=old_status,
            to_status=new_status,
            note=payload.note.strip() if payload.note else None,
        )
    )
    db.commit()
    db.refresh(ticket)
    return ticket


@router.get(
    "/api/admin/analytics/overview",
    response_model=AnalyticsOverviewResponse,
)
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

    # Tickets aggregation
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

    # Calls aggregation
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

    # Call analysis sentiment & intent breakdown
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
    "/api/admin/calls/outbound",
    response_model=CallResponse,
    status_code=status.HTTP_201_CREATED,
)
def admin_create_outbound_call(
    payload: OutboundCallRequest,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    # TRAI number series rules (Pages 16-17): Leave promotional calls out; only service calls about open tickets
    if payload.call_purpose == "promotional" or payload.caller_id_series == "140":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Promotional outbound calls (140 series) are not permitted; only 1600/1601 service calls are allowed",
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

    call = Call(
        ticket_id=ticket.id,
        transport=CallTransport.PHONE,
        provider_call_id=f"exotel-out-{uuid.uuid4().hex[:12]}",
        masked_number=mask_phone(payload.customer_phone),
    )
    db.add(call)
    db.add(
        TicketEvent(
            ticket_id=ticket.id,
            actor_id=current_user.id,
            actor_type=current_user.role,
            event_type="outbound_call_queued",
            from_status=ticket.status,
            to_status=ticket.status,
            note=f"Outbound phone call queued on {payload.caller_id_series} series to {mask_phone(payload.customer_phone)}",
        )
    )
    db.commit()
    db.refresh(call)
    return call


@router.api_route(
    "/api/telephony/exotel/status-callback",
    methods=["GET", "POST"],
)
async def exotel_status_callback(
    request: Request,
    db: Session = Depends(get_db),
):
    """Handles Exotel Voice Agents Session Start, Test URL pings, and Call Status callbacks."""
    data: dict = dict(request.query_params)
    if request.method == "POST":
        raw_bytes = await request.body()
        if raw_bytes:
            try:
                parsed = json.loads(raw_bytes)
                if isinstance(parsed, dict):
                    data.update(parsed)
            except Exception:
                try:
                    form = await request.form()
                    data.update(dict(form))
                except Exception:
                    pass

    provider_call_id = str(
        data.get("provider_call_id")
        or data.get("CallSid")
        or data.get("call_sid")
        or data.get("session_id")
        or data.get("call_id")
        or ""
    ).strip()
    status_val = str(
        data.get("status")
        or data.get("Status")
        or data.get("DialCallStatus")
        or data.get("event")
        or "in-progress"
    ).strip()
    caller_phone = str(
        data.get("contact_uri")
        or data.get("from")
        or data.get("From")
        or data.get("caller_id")
        or data.get("phone")
        or data.get("customer_phone")
        or ""
    ).strip()

    call = None
    if provider_call_id:
        call = telephony_service.handle_status_webhook(
            db,
            provider_call_id=provider_call_id,
            exotel_status=status_val,
        )

    # Find matching ticket by call, caller phone, or latest open ticket for Session Start context
    ticket = None
    if call is not None:
        ticket = db.get(Ticket, call.ticket_id)
    if ticket is None and caller_phone:
        digits = "".join(ch for ch in caller_phone if ch.isdigit())[-10:]
        if digits:
            ticket = db.scalar(
                select(Ticket)
                .where(Ticket.guest_phone.ilike(f"%{digits}%"))
                .order_by(Ticket.created_at.desc())
            )
    if ticket is None:
        ticket = db.scalar(
            select(Ticket).order_by(Ticket.created_at.desc())
        )

    # If Exotel sends post-call transcript_summary / sentiment / disposition, save CallAnalysis
    transcript_summary = data.get("transcript_summary")
    if transcript_summary and call is not None and ticket is not None:
        from app.schemas.voice import CallAnalysisCreate
        from app.services.voice_service import VoiceService

        raw_sent = str(data.get("sentiment") or "neutral").lower()
        sentiment_val = raw_sent if raw_sent in {"positive", "neutral", "negative"} else "neutral"
        disp = str(data.get("disposition") or "").lower()
        res_val = "escalated" if data.get("transfer_reason") or "escalat" in disp else (
            "resolved" if "resolv" in disp or "complet" in disp else "unresolved"
        )
        VoiceService().save_analysis(
            db,
            call,
            ticket,
            CallAnalysisCreate(
                summary=str(transcript_summary),
                intent=ticket.category or "support",
                sentiment=sentiment_val,  # type: ignore[arg-type]
                resolution=res_val,  # type: ignore[arg-type]
                escalation_reason=str(data.get("transfer_reason")) if data.get("transfer_reason") else None,
                confidence=0.95,
            ),
        )

    if call is not None:
        payload_out = CallResponse.model_validate(call).model_dump(mode="json")
    else:
        payload_out = {
            "status": status_val or "ok",
            "provider_call_id": provider_call_id or "exotel-session-test",
        }

    if ticket is not None:
        ticket_vars = {
            "ticket_id": str(ticket.id),
            "ticket_number": ticket.ticket_number,
            "ticket_status": ticket.status,
            "customer_name": ticket.guest_name or "Customer",
            "original_query": ticket.original_query,
            "category": ticket.category or "payment",
        }
    else:
        ticket_vars = {
            "ticket_number": "TKT-2026-00001",
            "ticket_status": "open",
            "customer_name": "Customer",
            "original_query": "Payment deducted but order not created",
            "category": "payment",
        }

    payload_out.update(ticket_vars)
    # Exotel Voice Agents requires http_code (int) in the webhook JSON response
    payload_out["http_code"] = 200
    payload_out["message"] = "success"
    payload_out["session_constants"] = ticket_vars
    payload_out["custom_params"] = ticket_vars
    payload_out["entities"] = ticket_vars
    return payload_out


@router.api_route(
    "/api/telephony/exotel/converse",
    methods=["GET", "POST"],
)
async def exotel_voicebot_converse_webhook(
    request: Request,
    db: Session = Depends(get_db),
):
    """Webhook for Exotel Voicebot Workflow / Function nodes: runs RAG + database payment/order tools and returns spoken reply."""
    data: dict = dict(request.query_params)
    if request.method == "POST":
        raw_bytes = await request.body()
        if raw_bytes:
            try:
                parsed = json.loads(raw_bytes)
                if isinstance(parsed, dict):
                    data.update(parsed)
            except Exception:
                pass

    user_text = str(
        data.get("customer_text")
        or data.get("text")
        or data.get("query")
        or data.get("utterance")
        or data.get("transaction_id")
        or "__start__"
    ).strip()

    ticket = db.scalar(select(Ticket).order_by(Ticket.created_at.desc()))
    if ticket is None:
        ticket = tickets_repo.create_guest(
            db,
            original_query="My payment was deducted from my account but the order was not created.",
            category="payment",
            guest_name="Exotel Caller",
            guest_email=None,
            guest_phone=str(data.get("from") or "+919876543210"),
            link_key_hash=f"exotel-{uuid.uuid4().hex}",
            link_expires_at=datetime.now(),
            consent_at=datetime.now(),
            consent_version="v1.0",
        )

    calls = calls_repo.list_for_ticket(db, ticket_id=ticket.id)
    call = calls[0] if calls else calls_repo.create(db, ticket_id=ticket.id, transport=CallTransport.PHONE)

    turn = rag_service.converse_turn(
        db,
        call=call,
        ticket=ticket,
        customer_text=user_text,
    )
    return {
        "http_code": 200,
        "status": "ok",
        "reply_text": turn["reply_text"],
        "ticket_number": turn["ticket_number"],
        "ticket_status": turn["ticket_status"],
        "call_status": turn["call_status"],
        "should_end_call": turn["should_end_call"],
        "session_constants": {
            "reply_text": turn["reply_text"],
            "ticket_number": turn["ticket_number"],
            "ticket_status": turn["ticket_status"],
        },
    }


@router.get(
    "/api/admin/knowledge",
    response_model=list[KnowledgeChunkResponse],
)
def admin_list_knowledge(
    current_user: User = Depends(require_staff),
    db: Session = Depends(get_db),
):
    return rag_service.list_chunks(db)


@router.post(
    "/api/admin/knowledge",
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


@router.get(
    "/api/admin/payments",
    response_model=list[PaymentRecordResponse],
)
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
    "/api/admin/payments",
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


@router.get(
    "/api/admin/orders",
    response_model=list[OrderRecordResponse],
)
def admin_list_orders(
    current_user: User = Depends(require_staff),
    db: Session = Depends(get_db),
):
    return list(
        db.scalars(
            select(OrderRecord).order_by(OrderRecord.created_at.desc())
        ).all()
    )


@router.post(
    "/api/admin/orders",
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
    )
    db.add(rec)
    db.commit()
    db.refresh(rec)
    return rec


@router.post("/api/telephony/twilio/voice")
async def twilio_voice_webhook(
    call_id: UUID = Query(...),
    db: Session = Depends(get_db),
):
    """Twilio TwiML webhook: speaks the AI opening greeting and gathers speech from the customer."""
    call = db.get(Call, call_id)
    if call is None:
        return Response(
            content='<?xml version="1.0" encoding="UTF-8"?><Response><Say>Call not found.</Say><Hangup/></Response>',
            media_type="application/xml",
        )
    ticket = db.get(Ticket, call.ticket_id)
    turn = rag_service.converse_turn(
        db, call=call, ticket=ticket, customer_text="__start__"
    )
    reply_xml = xml_escape(turn["reply_text"])
    gather_url = f"/api/telephony/twilio/gather?call_id={call.id}"
    twiml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f'<Gather input="speech" language="en-IN" speechTimeout="auto" action="{gather_url}" method="POST">'
        f'<Say language="en-IN">{reply_xml}</Say>'
        "</Gather>"
        "</Response>"
    )
    return Response(content=twiml, media_type="application/xml")


@router.post("/api/telephony/twilio/gather")
async def twilio_gather_webhook(
    request: Request,
    call_id: UUID = Query(...),
    db: Session = Depends(get_db),
):
    """Twilio speech-gather webhook: passes customer speech to the RAG AI engine and speaks the reply."""
    call = db.get(Call, call_id)
    if call is None:
        return Response(
            content='<?xml version="1.0" encoding="UTF-8"?><Response><Hangup/></Response>',
            media_type="application/xml",
        )
    ticket = db.get(Ticket, call.ticket_id)
    form = await request.form()
    speech_result = str(form.get("SpeechResult") or "").strip()

    turn = rag_service.converse_turn(
        db,
        call=call,
        ticket=ticket,
        customer_text=speech_result or "Please help me with my ticket",
    )
    reply_xml = xml_escape(turn["reply_text"])
    if turn["should_end_call"]:
        twiml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            f'<Response><Say language="en-IN">{reply_xml}</Say><Hangup/></Response>'
        )
    else:
        gather_url = f"/api/telephony/twilio/gather?call_id={call.id}"
        twiml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<Response>"
            f'<Gather input="speech" language="en-IN" speechTimeout="auto" action="{gather_url}" method="POST">'
            f'<Say language="en-IN">{reply_xml}</Say>'
            "</Gather>"
            "</Response>"
        )
    return Response(content=twiml, media_type="application/xml")


@router.websocket("/api/telephony/exotel")
async def exotel_telephony_websocket(websocket: WebSocket):
    """Version 2 Exotel AgentStream two-way audio WebSocket endpoint."""
    await websocket.accept()
    await websocket.send_json(
        {
            "event": "ready",
            "protocol": "exotel-agentstream-v1",
            "supported_sample_rates": [8000, 16000, 24000],
        }
    )
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                await websocket.send_json({"event": "error", "detail": "Invalid JSON frame"})
                continue

            event_type = msg.get("event")
            if event_type == "start":
                await websocket.send_json(
                    {
                        "event": "started",
                        "stream_sid": msg.get("stream_sid") or msg.get("streamSid"),
                        "notice": "Namaste, I am SunoSewa's AI assistant. This call is recorded for quality and support.",
                    }
                )
            elif event_type == "media":
                await websocket.send_json(
                    {
                        "event": "ack",
                        "sequence_number": msg.get("sequence_number"),
                    }
                )
            elif event_type == "dtmf":
                digit = msg.get("dtmf", {}).get("digit")
                await websocket.send_json(
                    {
                        "event": "dtmf_received",
                        "digit": digit,
                    }
                )
            elif event_type == "stop":
                await websocket.send_json({"event": "stopped"})
                break
    except WebSocketDisconnect:
        pass
