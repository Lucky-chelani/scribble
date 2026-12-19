import re
import uuid
from datetime import datetime, timezone
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import mask_phone
from app.models.call import Call, CallStatus, CallTransport
from app.models.ticket import Ticket
from app.models.ticket_event import TicketEvent


def normalize_phone(phone: str | None) -> str | None:
    if not phone:
        return None
    cleaned = phone.strip()
    digits = re.sub(r"\D", "", cleaned)
    if len(digits) < 7:
        return None
    return cleaned


class TelephonyService:
    """Manages automatic and manual outbound phone calls via Exotel or Twilio (with sandbox simulation fallback)."""

    def _place_outbound_call(
        self, customer_phone: str, ticket: Ticket, call_id: UUID
    ) -> str:
        """Calls Bolna AI (India), Bland AI, Vapi, Twilio, or Exotel Outbound API if configured; otherwise returns a simulated provider_call_id."""
        ticket_number = ticket.ticket_number

        # 0. Bolna AI (India-native +91 AI Voice Agent — app.bolna.ai)
        if settings.bolna_api_key and settings.bolna_agent_id:
            try:
                with httpx.Client(timeout=12.0) as client:
                    resp = client.post(
                        "https://api.bolna.ai/call",
                        headers={"Authorization": f"Bearer {settings.bolna_api_key}"},
                        json={
                            "agent_id": settings.bolna_agent_id,
                            "recipient_phone_number": customer_phone,
                            "user_data": {
                                "customer_name": ticket.guest_name or "Customer",
                                "ticket_number": ticket_number,
                                "original_query": ticket.original_query,
                                "category": ticket.category or "payment",
                                "call_id": str(call_id),
                            },
                        },
                    )
                    if resp.status_code in (200, 201):
                        execution_id = (
                            resp.json().get("execution_id")
                            or resp.json().get("call_id")
                            or resp.json().get("id")
                        )
                        if execution_id:
                            return f"bolna-{execution_id}"
            except Exception:
                pass

        # 0a. Bland AI (1-Key Setup — No phone number purchase needed!)
        if settings.bland_api_key:
            try:
                with httpx.Client(timeout=12.0) as client:
                    resp = client.post(
                        "https://api.bland.ai/v1/calls",
                        headers={"authorization": settings.bland_api_key},
                        json={
                            "phone_number": customer_phone,
                            "task": (
                                f"You are SunoSewa's AI voice support assistant calling {ticket.guest_name or 'the customer'} "
                                f"about support ticket {ticket_number}: '{ticket.original_query}'. "
                                "Greet them politely in Hinglish or English, inform them this call is recorded, "
                                "ask for their Transaction ID (such as TXN-1001) or Order ID, confirm their payment and order sync, "
                                "and ask if their issue is resolved."
                            ),
                            "first_sentence": (
                                f"Namaste {ticket.guest_name or ''}! I am SunoSewa's AI support assistant calling about your ticket {ticket_number}. "
                                "This call is recorded. Could you share your Transaction ID so I can check your payment right away?"
                            ),
                            "record": True,
                            "metadata": {
                                "call_id": str(call_id),
                                "ticket_id": str(ticket.id),
                                "ticket_number": ticket_number,
                            },
                        },
                    )
                    if resp.status_code in (200, 201):
                        cid = resp.json().get("call_id")
                        if cid:
                            return f"bland-{cid}"
            except Exception:
                pass

        # 0b. Vapi.ai ($10 Free Credit on Signup)
        if settings.vapi_api_key and settings.vapi_phone_number_id:
            try:
                with httpx.Client(timeout=12.0) as client:
                    resp = client.post(
                        "https://api.vapi.ai/call/phone",
                        headers={"Authorization": f"Bearer {settings.vapi_api_key}"},
                        json={
                            "phoneNumberId": settings.vapi_phone_number_id,
                            "customer": {
                                "number": customer_phone,
                                "name": ticket.guest_name or "Customer",
                            },
                            "assistant": {
                                "firstMessage": (
                                    f"Namaste {ticket.guest_name or ''}! I am SunoSewa's AI support assistant calling about your ticket {ticket_number}. "
                                    "Could you please share your Transaction ID so I can verify your payment and order?"
                                ),
                                "model": {
                                    "provider": "google",
                                    "model": "gemini-2.0-flash",
                                    "messages": [
                                        {
                                            "role": "system",
                                            "content": (
                                                f"You are SunoSewa's AI support assistant on a call about ticket {ticket_number}: "
                                                f"'{ticket.original_query}'. Speak short sentences in English or Hinglish."
                                            ),
                                        }
                                    ],
                                },
                            },
                        },
                    )
                    if resp.status_code in (200, 201):
                        vid = resp.json().get("id")
                        if vid:
                            return f"vapi-{vid}"
            except Exception:
                pass

        # 1. Twilio Free-Trial / Production Outbound Voice Call (uses TwiML <Gather input="speech"> + RAG AI)
        if (
            settings.twilio_account_sid
            and settings.twilio_auth_token
            and settings.twilio_phone_number
        ):
            twilio_url = (
                f"https://api.twilio.com/2010-04-01/Accounts/"
                f"{settings.twilio_account_sid}/Calls.json"
            )
            webhook_url = (
                f"{settings.public_base_url.rstrip('/')}/api/telephony/twilio/voice"
                f"?call_id={call_id}"
            )
            auth_user = settings.twilio_api_key_sid or settings.twilio_account_sid
            try:
                with httpx.Client(timeout=10.0) as client:
                    resp = client.post(
                        twilio_url,
                        auth=(auth_user, settings.twilio_auth_token),
                        data={
                            "To": customer_phone,
                            "From": settings.twilio_phone_number,
                            "Url": webhook_url,
                        },
                    )
                    if resp.status_code in (200, 201):
                        sid = resp.json().get("sid")
                        if sid:
                            return sid
            except Exception:
                pass

        # 2. Exotel Outbound Voice Call
        if (
            settings.exotel_sid
            and settings.exotel_api_key
            and settings.exotel_api_token
            and settings.exotel_caller_id
        ):
            url = (
                f"https://{settings.exotel_subdomain}/v1/Accounts/"
                f"{settings.exotel_sid}/Calls/connect.json"
            )
            form_data = {
                "From": customer_phone,
                "CallerId": settings.exotel_caller_id,
                "CustomField": ticket_number,
            }
            if settings.exotel_app_id:
                form_data["Url"] = (
                    f"http://my.exotel.com/{settings.exotel_sid}/exoml/start_voice/"
                    f"{settings.exotel_app_id}"
                )
            try:
                with httpx.Client(timeout=10.0) as client:
                    resp = client.post(
                        url,
                        auth=(settings.exotel_api_key, settings.exotel_api_token),
                        data=form_data,
                    )
                    if resp.status_code in (200, 201):
                        body = resp.json()
                        sid = body.get("Call", {}).get("Sid")
                        if sid:
                            return sid
            except Exception:
                pass

        return f"exotel-auto-{uuid.uuid4().hex[:12]}"

    def auto_trigger_outbound_call(
        self,
        db: Session,
        *,
        ticket: Ticket,
        phone_number: str,
        actor_id: UUID | None = None,
        actor_type: str = "system",
    ) -> Call | None:
        clean_phone = normalize_phone(phone_number)
        if not clean_phone or not settings.auto_outbound_call_on_ticket:
            return None

        call_id = uuid.uuid4()
        provider_call_id = self._place_outbound_call(
            clean_phone, ticket, call_id
        )
        masked = mask_phone(clean_phone)

        call = Call(
            id=call_id,
            ticket_id=ticket.id,
            transport=CallTransport.PHONE,
            status=CallStatus.CREATED,
            provider_call_id=provider_call_id,
            masked_number=masked,
            model_version=settings.default_model_version,
            prompt_version=settings.default_prompt_version,
        )
        db.add(call)
        db.add(
            TicketEvent(
                ticket_id=ticket.id,
                actor_id=actor_id,
                actor_type=actor_type,
                event_type="outbound_call_auto_triggered",
                from_status=ticket.status,
                to_status=ticket.status,
                note=f"Automatic outbound call ({provider_call_id}) initiated to {masked}",
            )
        )
        db.commit()
        db.refresh(call)
        return call

    def handle_status_webhook(
        self,
        db: Session,
        *,
        provider_call_id: str,
        exotel_status: str,
    ) -> Call | None:
        call = db.scalar(
            select(Call).where(Call.provider_call_id == provider_call_id)
        )
        if call is None:
            return None

        normalized = exotel_status.strip().lower()
        now = datetime.now(timezone.utc)
        if normalized in {"in-progress", "ringing", "answered"}:
            call.status = CallStatus.IN_PROGRESS
            if call.started_at is None:
                call.started_at = now
        elif normalized == "completed":
            call.status = CallStatus.COMPLETED
            if call.started_at is None:
                call.started_at = now
            call.ended_at = now
            call.end_reason = "completed"
        elif normalized in {"busy", "no-answer", "failed", "canceled", "cancelled"}:
            call.status = (
                CallStatus.CANCELLED
                if normalized in {"canceled", "cancelled"}
                else CallStatus.FAILED
            )
            call.ended_at = now
            call.end_reason = normalized

        db.commit()
        db.refresh(call)
        return call
