import json
from urllib.parse import parse_qs
from uuid import UUID
from xml.sax.saxutils import escape as xml_escape

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.database.session import get_db
from app.models.call import Call
from app.models.ticket import Ticket
from app.schemas.call import CallResponse
from app.services.rag_service import RAGService, _detect_reply_mode
from app.services.telephony_service import TelephonyService

router = APIRouter(prefix="/api/telephony/twilio", tags=["Telephony (Twilio)"])

telephony_service = TelephonyService()
rag_service = RAGService()


def _resolve_twilio_language(requested_lang: str | None, *texts: str) -> tuple[str, str, str]:
    """Returns (api_language_code, twiml_say_language, twiml_voice_name)."""
    mode = _detect_reply_mode(requested_lang, *texts)
    if mode == "hi":
        return "hi-IN", "hi-IN", settings.twilio_voice_hi
    return "en-IN", "en-IN", settings.twilio_voice_en


async def _parse_twilio_payload(request: Request) -> dict[str, str]:
    data: dict[str, str] = dict(request.query_params)
    raw_bytes = await request.body()
    if not raw_bytes:
        return data
    raw_text = raw_bytes.decode("utf-8", errors="ignore")
    try:
        parsed_json = json.loads(raw_text)
        if isinstance(parsed_json, dict):
            for k, v in parsed_json.items():
                if v is not None:
                    data[str(k)] = str(v)
            return data
    except Exception:
        pass

    for k, values in parse_qs(raw_text, keep_blank_values=True).items():
        if values:
            data[k] = values[-1]
    return data


@router.post("/voice")
async def twilio_voice_webhook(
    call_id: UUID = Query(...),
    language: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    """Twilio TwiML webhook: strictly uses call_id (never falls back to another ticket)."""
    call = db.get(Call, call_id)
    if call is None:
        return Response(
            content='<?xml version="1.0" encoding="UTF-8"?><Response><Say>Call not found.</Say><Hangup/></Response>',
            media_type="application/xml",
        )
    ticket = db.get(Ticket, call.ticket_id)
    if ticket is None:
        return Response(
            content='<?xml version="1.0" encoding="UTF-8"?><Response><Say>Ticket not found.</Say><Hangup/></Response>',
            media_type="application/xml",
        )
    api_lang, twiml_lang, twiml_voice = _resolve_twilio_language(language, ticket.original_query)
    turn = rag_service.converse_turn(
        db,
        call=call,
        ticket=ticket,
        customer_text="__start__",
        language=api_lang,
    )
    reply_xml = xml_escape(turn["reply_text"])
    voice_xml = xml_escape(twiml_voice)
    gather_url = f"/api/telephony/twilio/gather?call_id={call.id}&amp;language={twiml_lang}"
    twiml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f'<Gather input="speech" language="{twiml_lang}" speechTimeout="auto" action="{gather_url}" method="POST">'
        f'<Say language="{twiml_lang}" voice="{voice_xml}">{reply_xml}</Say>'
        "</Gather>"
        "</Response>"
    )
    return Response(content=twiml, media_type="application/xml")


@router.post("/gather")
async def twilio_gather_webhook(
    request: Request,
    call_id: UUID = Query(...),
    language: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    """Twilio speech-gather webhook: passes customer speech to Gemini + RAG and speaks the reply."""
    call = db.get(Call, call_id)
    if call is None:
        return Response(
            content='<?xml version="1.0" encoding="UTF-8"?><Response><Hangup/></Response>',
            media_type="application/xml",
        )
    ticket = db.get(Ticket, call.ticket_id)
    if ticket is None:
        return Response(
            content='<?xml version="1.0" encoding="UTF-8"?><Response><Hangup/></Response>',
            media_type="application/xml",
        )
    payload = await _parse_twilio_payload(request)
    speech_result = str(payload.get("SpeechResult") or "").strip()
    api_lang, twiml_lang, twiml_voice = _resolve_twilio_language(
        language, speech_result, ticket.original_query
    )

    turn = rag_service.converse_turn(
        db,
        call=call,
        ticket=ticket,
        customer_text=speech_result or "Please help me with my ticket",
        language=api_lang,
    )
    reply_xml = xml_escape(turn["reply_text"])
    voice_xml = xml_escape(twiml_voice)
    if turn["should_end_call"]:
        twiml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            f'<Response><Say language="{twiml_lang}" voice="{voice_xml}">{reply_xml}</Say><Hangup/></Response>'
        )
    else:
        gather_url = f"/api/telephony/twilio/gather?call_id={call.id}&amp;language={twiml_lang}"
        twiml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<Response>"
            f'<Gather input="speech" language="{twiml_lang}" speechTimeout="auto" action="{gather_url}" method="POST">'
            f'<Say language="{twiml_lang}" voice="{voice_xml}">{reply_xml}</Say>'
            "</Gather>"
            "</Response>"
        )
    return Response(content=twiml, media_type="application/xml")


@router.post("/status-callback", response_model=CallResponse)
async def twilio_status_callback(
    request: Request,
    db: Session = Depends(get_db),
):
    """Twilio call status callback webhook (accepts Twilio form-data or JSON)."""
    data = await _parse_twilio_payload(request)

    provider_call_id = str(
        data.get("CallSid")
        or data.get("provider_call_id")
        or data.get("call_sid")
        or ""
    ).strip()
    call_status = str(
        data.get("CallStatus")
        or data.get("status")
        or data.get("Status")
        or ""
    ).strip()

    if not provider_call_id or not call_status:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="CallSid (or provider_call_id) and CallStatus (or status) are required",
        )

    call = telephony_service.handle_status_webhook(
        db,
        provider_call_id=provider_call_id,
        call_status=call_status,
    )
    if call is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Call not found for provider_call_id",
        )
    return call
