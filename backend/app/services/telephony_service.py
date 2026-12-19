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
    """Manages automatic and manual outbound phone calls via Exotel (with sandbox simulation fallback)."""

    def _place_exotel_call(self, customer_phone: str, ticket_number: str) -> str:
        """Calls Exotel Outbound API if configured, otherwise returns a simulated provider_call_id."""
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

        provider_call_id = self._place_exotel_call(clean_phone, ticket.ticket_number)
        masked = mask_phone(clean_phone)

        call = Call(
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
