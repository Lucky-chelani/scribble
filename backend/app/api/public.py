import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.dependencies import get_optional_user
from app.core.security import generate_ticket_link_key, hash_ticket_link_key
from app.database.session import get_db
from app.models.call import Call, CallTransport
from app.models.call_analysis import CallAnalysis
from app.models.lead import Lead
from app.models.ticket import Ticket
from app.models.user import User, UserRole
from app.repositories.call_repository import CallRepository
from app.repositories.ticket_repository import TicketRepository
from app.schemas.call import CallCreate, CallResponse
from app.services.order_service import get_order_for_ticket, serialize_order
from app.services.rag_service import RAGService
from app.services.telephony_service import TelephonyService
from app.schemas.public import (
    LeadCreate,
    LeadResponse,
    PublicTicketCreate,
    PublicTicketCreatedResponse,
    PublicTicketDetailResponse,
)

router = APIRouter(prefix="/api/public", tags=["Public"])

tickets_repo = TicketRepository()
calls_repo = CallRepository()
telephony_service = TelephonyService()
rag_service = RAGService()

# Lightweight in-memory sliding-window rate limiter per IP (resets cleanly in tests)
_RATE_BUCKETS: dict[str, list[float]] = defaultdict(list)
RATE_LIMIT_WINDOW_SECONDS = 60
RATE_LIMIT_MAX_REQUESTS = 20


def reset_rate_limits() -> None:
    _RATE_BUCKETS.clear()


def _check_rate_limit(request: Request, bucket_prefix: str) -> None:
    client_ip = request.client.host if request.client else "unknown"
    key = f"{bucket_prefix}:{client_ip}"
    now = time.monotonic()
    window_start = now - RATE_LIMIT_WINDOW_SECONDS
    recent = [t for t in _RATE_BUCKETS[key] if t > window_start]
    if len(recent) >= RATE_LIMIT_MAX_REQUESTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Please wait a minute and try again.",
        )
    recent.append(now)
    _RATE_BUCKETS[key] = recent


def verify_ticket_link_or_user(
    ticket: Ticket,
    link_key: str | None,
    current_user: User | None,
) -> None:
    """Checks that either a valid non-expired ticket link key or owner/staff user is present."""
    if current_user is not None:
        if current_user.role in {UserRole.AGENT, UserRole.ADMIN}:
            return
        if ticket.user_id is not None and ticket.user_id == current_user.id:
            return

    if not link_key or not ticket.link_key_hash:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket not found",
        )

    if hash_ticket_link_key(link_key) != ticket.link_key_hash:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket not found",
        )

    now = datetime.now(timezone.utc)
    if ticket.link_expires_at is not None:
        expires = ticket.link_expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires <= now:
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="Ticket link has expired",
            )


@router.post(
    "/tickets",
    response_model=PublicTicketCreatedResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_public_ticket(
    payload: PublicTicketCreate,
    request: Request,
    db: Session = Depends(get_db),
):
    _check_rate_limit(request, "public_ticket")

    raw_key = generate_ticket_link_key()
    key_hash = hash_ticket_link_key(raw_key)
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=settings.ticket_link_expire_days)

    clean_category = payload.category.strip().lower() if payload.category else None
    clean_email = payload.guest_email.strip().lower() if payload.guest_email else None
    clean_order_id = payload.order_id.strip().upper() if payload.order_id else None

    ticket = tickets_repo.create_guest(
        db,
        original_query=payload.original_query.strip(),
        category=clean_category or None,
        order_id=clean_order_id or None,
        guest_name=payload.guest_name,
        guest_email=clean_email,
        guest_phone=payload.guest_phone,
        link_key_hash=key_hash,
        link_expires_at=expires_at,
        consent_at=now,
        consent_version=payload.consent_version,
    )

    auto_call = None
    if payload.auto_call and payload.guest_phone:
        auto_call = telephony_service.auto_trigger_outbound_call(
            db,
            ticket=ticket,
            phone_number=payload.guest_phone,
            actor_id=None,
            actor_type="guest",
        )

    matched_order = None
    if ticket.order_id and clean_email:
        ord_rec = get_order_for_ticket(db, ticket)
        if ord_rec and ord_rec.customer_email and ord_rec.customer_email.lower() == clean_email:
            matched_order = serialize_order(db, ord_rec)

    return PublicTicketCreatedResponse(
        id=ticket.id,
        ticket_number=ticket.ticket_number,
        status=ticket.status,
        original_query=ticket.original_query,
        category=ticket.category,
        order_id=ticket.order_id,
        order=matched_order,
        link_key=raw_key,
        private_url=f"/tickets/{ticket.ticket_number}#key={raw_key}",
        link_expires_at=expires_at,
        auto_call=auto_call,
        created_at=ticket.created_at,
    )


@router.get(
    "/tickets/{ticket_number}",
    response_model=PublicTicketDetailResponse,
)
def get_public_ticket(
    ticket_number: str,
    key: str | None = Query(default=None),
    x_ticket_key: str | None = Header(default=None),
    current_user: User | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    ticket = tickets_repo.get_by_ticket_number(db, ticket_number)
    if ticket is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket not found",
        )

    provided_key = x_ticket_key or key
    verify_ticket_link_or_user(ticket, provided_key, current_user)

    calls = calls_repo.list_for_ticket(db, ticket_id=ticket.id)

    latest_resolution = None
    latest_summary = None
    if calls:
        latest_analysis = db.scalar(
            select(CallAnalysis)
            .where(CallAnalysis.call_id == calls[0].id)
        )
        if latest_analysis is not None:
            latest_resolution = latest_analysis.resolution
            latest_summary = latest_analysis.summary

    assigned_name = None
    if ticket.assigned_to:
        staff = db.get(User, ticket.assigned_to)
        if staff:
            assigned_name = staff.name or staff.email.split("@")[0]

    matched_order = None
    if ticket.order_id:
        ord_rec = get_order_for_ticket(db, ticket)
        if ord_rec:
            is_staff = current_user is not None and current_user.role in {UserRole.AGENT, UserRole.ADMIN}
            owner_match = (
                (current_user is not None and ord_rec.user_id == current_user.id)
                or (
                    ticket.guest_email
                    and ord_rec.customer_email
                    and ord_rec.customer_email.lower() == ticket.guest_email.lower()
                )
            )
            if is_staff or owner_match:
                matched_order = serialize_order(db, ord_rec)

    return PublicTicketDetailResponse(
        id=ticket.id,
        ticket_number=ticket.ticket_number,
        status=ticket.status,
        original_query=ticket.original_query,
        category=ticket.category,
        order_id=ticket.order_id,
        order=matched_order,
        assigned_to_name=assigned_name,
        consent_at=ticket.consent_at,
        consent_version=ticket.consent_version,
        created_at=ticket.created_at,
        updated_at=ticket.updated_at,
        calls=calls,
        latest_resolution=latest_resolution,
        latest_summary=latest_summary,
    )


@router.post(
    "/tickets/{ticket_number}/calls",
    response_model=CallResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_public_ticket_call(
    ticket_number: str,
    payload: CallCreate | None = None,
    key: str | None = Query(default=None),
    x_ticket_key: str | None = Header(default=None),
    current_user: User | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    ticket = tickets_repo.get_by_ticket_number(db, ticket_number)
    if ticket is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket not found",
        )

    provided_key = x_ticket_key or key
    verify_ticket_link_or_user(ticket, provided_key, current_user)

    transport = payload.transport if payload else CallTransport.BROWSER
    return calls_repo.create(db, ticket_id=ticket.id, transport=transport)


@router.post(
    "/leads",
    response_model=LeadResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_lead(
    payload: LeadCreate,
    request: Request,
    db: Session = Depends(get_db),
):
    _check_rate_limit(request, "public_lead")

    lead = Lead(
        name=payload.name.strip(),
        email=payload.email.strip().lower() if payload.email else None,
        phone=payload.phone.strip() if payload.phone else None,
        company=payload.company.strip() if payload.company else None,
        message=payload.message.strip(),
        service_interest=(
            payload.service_interest.strip().lower()
            if payload.service_interest
            else None
        ),
        consent=payload.consent,
    )
    db.add(lead)
    db.commit()
    db.refresh(lead)
    return lead


@router.get("/rag/search")
def public_rag_search(
    q: str = Query(..., min_length=2, max_length=500),
    category: str | None = Query(default=None),
    top_k: int = Query(default=3, ge=1, le=10),
    db: Session = Depends(get_db),
):
    """Searches the RAG knowledge base and returns the top-K relevant support SOP chunks."""
    items = rag_service.retrieve(db, q, category=category, top_k=top_k)
    return {"query": q, "items": items}


def build_service_status() -> dict:
    """Safe, read-only configuration status without exposing any secret values."""
    return {
        "status": "ok",
        "gemini_configured": bool(settings.gemini_api_key),
        "gemini_model": settings.gemini_model,
        "deepseek_configured": bool(settings.deepseek_api_key),
        "deepseek_model": settings.deepseek_model,
        "twilio_configured": telephony_service.is_twilio_configured(),
        "twilio_has_account_sid": bool(settings.twilio_account_sid),
        "twilio_has_auth_token": bool(settings.twilio_auth_token),
        "twilio_has_phone_number": bool(settings.twilio_phone_number),
        "twilio_voice_hi": settings.twilio_voice_hi,
        "twilio_voice_en": settings.twilio_voice_en,
        "tts_enabled": settings.tts_enabled,
        "tts_voice_hi": settings.tts_voice_hi,
        "tts_voice_en": settings.tts_voice_en,
        "storage_configured": bool(
            settings.s3_bucket
            and settings.s3_access_key_id
            and settings.s3_secret_access_key
        ),
        "bootstrap_admin_configured": bool(settings.initial_admin_email),
    }


@router.get("/status")
def public_service_status():
    """Read-only check for whether Gemini, Twilio, and S3 storage are configured on the server."""
    return build_service_status()
