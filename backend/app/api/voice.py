from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.public import verify_ticket_link_or_user
from app.core.dependencies import (
    CallAccessActor,
    get_call_or_worker_actor,
    get_optional_user,
)
from app.database.session import get_db
from app.models.call import Call
from app.models.ticket import Ticket
from app.models.user import User, UserRole
from app.schemas.voice import (
    CallAnalysisCreate,
    CallAnalysisResponse,
    ConverseTurnRequest,
    ConverseTurnResponse,
    ToolCallListResponse,
    ToolCallRequest,
    ToolCallResponse,
    VoiceSessionRequest,
    VoiceSessionResponse,
)
from app.services.rag_service import RAGService
from app.services.tts_service import TTSService
from app.services.voice_service import (
    AnalysisNotFoundError,
    ToolInputValidationError,
    ToolRuleViolationError,
    VoiceService,
)

router = APIRouter(tags=["Voice & Agent Tools"])

service = VoiceService()
rag_service = RAGService()
tts_service = TTSService()


def _get_call_and_ticket_or_404(
    db: Session, call_id: UUID
) -> tuple[Call, Ticket]:
    call = db.get(Call, call_id)
    if call is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Call not found"
        )
    ticket = db.get(Ticket, call.ticket_id)
    if ticket is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found"
        )
    return call, ticket


def _verify_actor_for_call(
    actor: CallAccessActor, call: Call, ticket: Ticket
) -> None:
    if actor.actor_type == "voice_worker":
        return
    if actor.actor_type == "voice_session":
        if actor.session_call_id != call.id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Call not found"
            )
        return
    if actor.user is not None:
        if actor.user.role in {UserRole.AGENT, UserRole.ADMIN}:
            return
        if ticket.user_id is not None and ticket.user_id == actor.user.id:
            return
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail="Call not found"
    )


@router.post(
    "/api/calls/{call_id}/session",
    response_model=VoiceSessionResponse,
)
def create_voice_session(
    call_id: UUID,
    payload: VoiceSessionRequest | None = None,
    key: str | None = Query(default=None),
    x_ticket_key: str | None = Header(default=None),
    current_user: User | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    call, ticket = _get_call_and_ticket_or_404(db, call_id)
    body = payload or VoiceSessionRequest()
    provided_key = body.link_key or x_ticket_key or key

    if current_user is None and not provided_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )

    verify_ticket_link_or_user(ticket, provided_key, current_user)

    try:
        return service.issue_session(
            db,
            call,
            ticket,
            consent=body.consent,
            consent_version=body.consent_version,
            model_version=body.model_version,
            prompt_version=body.prompt_version,
        )
    except ToolInputValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        )


@router.post(
    "/api/calls/{call_id}/tools",
    response_model=ToolCallResponse,
)
def execute_agent_tool(
    call_id: UUID,
    payload: ToolCallRequest,
    actor: CallAccessActor = Depends(get_call_or_worker_actor),
    db: Session = Depends(get_db),
):
    call, ticket = _get_call_and_ticket_or_404(db, call_id)
    _verify_actor_for_call(actor, call, ticket)

    try:
        tool_log = service.execute_tool(
            db, call, ticket, payload.tool_name, payload.inputs
        )
    except ToolInputValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        )
    except ToolRuleViolationError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        )

    return ToolCallResponse(
        id=tool_log.id,
        call_id=tool_log.call_id,
        tool_name=tool_log.tool_name,
        inputs=tool_log.inputs,
        result=tool_log.result,
        status=tool_log.status,
        duration_ms=tool_log.duration_ms,
        current_step=call.current_step,
        ticket_status=ticket.status,
        created_at=tool_log.created_at,
    )


@router.get(
    "/api/calls/{call_id}/tools",
    response_model=ToolCallListResponse,
)
def list_agent_tool_calls(
    call_id: UUID,
    actor: CallAccessActor = Depends(get_call_or_worker_actor),
    db: Session = Depends(get_db),
):
    call, ticket = _get_call_and_ticket_or_404(db, call_id)
    _verify_actor_for_call(actor, call, ticket)
    items = service.list_tool_calls(db, call.id)
    return {"items": items}


@router.put(
    "/api/calls/{call_id}/analysis",
    response_model=CallAnalysisResponse,
    status_code=status.HTTP_201_CREATED,
)
def save_call_analysis(
    call_id: UUID,
    payload: CallAnalysisCreate,
    actor: CallAccessActor = Depends(get_call_or_worker_actor),
    db: Session = Depends(get_db),
):
    call, ticket = _get_call_and_ticket_or_404(db, call_id)
    _verify_actor_for_call(actor, call, ticket)
    return service.save_analysis(db, call, ticket, payload)


@router.get(
    "/api/calls/{call_id}/analysis",
    response_model=CallAnalysisResponse,
)
def get_call_analysis(
    call_id: UUID,
    actor: CallAccessActor = Depends(get_call_or_worker_actor),
    db: Session = Depends(get_db),
):
    call, ticket = _get_call_and_ticket_or_404(db, call_id)
    _verify_actor_for_call(actor, call, ticket)
    try:
        return service.get_analysis(db, call.id)
    except AnalysisNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Call analysis not found",
        )


@router.post(
    "/api/calls/{call_id}/converse",
    response_model=ConverseTurnResponse,
)
def converse_with_ai_agent(
    call_id: UUID,
    payload: ConverseTurnRequest,
    key: str | None = Query(default=None),
    x_ticket_key: str | None = Header(default=None),
    current_user: User | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    """Live conversational turn: retrieves RAG context + ticket context, executes backend tools, and returns the AI's spoken reply."""
    call, ticket = _get_call_and_ticket_or_404(db, call_id)
    provided_key = payload.link_key or x_ticket_key or key

    # Allow either a valid ticket link_key OR an authenticated user/session/staff token
    if current_user is None and not provided_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )
    verify_ticket_link_or_user(ticket, provided_key, current_user)

    result = rag_service.converse_turn(
        db,
        call=call,
        ticket=ticket,
        customer_text=payload.customer_text,
        language=payload.language,
    )
    if payload.include_audio:
        audio_b64, chosen_voice = tts_service.synthesize_base64_sync(
            result["reply_text"],
            language=payload.language,
            voice=payload.voice,
        )
        result["audio_base64"] = audio_b64
        result["audio_content_type"] = "audio/mpeg" if audio_b64 else None
        result["tts_voice"] = chosen_voice
    return result
