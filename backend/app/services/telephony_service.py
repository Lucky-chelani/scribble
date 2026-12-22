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


class TelephonyDialError(Exception):
    """Raised when Twilio is configured and explicitly fails to place an outbound call."""


class TelephonyService:
    """Manages outbound phone calls and call status webhooks via Twilio Voice."""

    def is_twilio_configured(self) -> bool:
        return bool(
            settings.twilio_account_sid
            and settings.twilio_auth_token
            and settings.twilio_phone_number
        )

    def _place_twilio_call(
        self, customer_phone: str, call_id: UUID
    ) -> tuple[str, str, str | None]:
        """Returns (provider_call_id, delivery_mode, error_detail).

        delivery_mode is 'live' when Twilio accepts the call, 'simulated' when Twilio
        credentials/number are not configured, or 'failed' when Twilio rejects/errors.
        """
        if not self.is_twilio_configured():
            missing = []
            if not settings.twilio_account_sid:
                missing.append("TWILIO_ACCOUNT_SID")
            if not settings.twilio_auth_token:
                missing.append("TWILIO_AUTH_TOKEN")
            if not settings.twilio_phone_number:
                missing.append("TWILIO_PHONE_NUMBER")
            return (
                f"twilio-sim-{uuid.uuid4().hex[:12]}",
                "simulated",
                f"Twilio not configured (missing: {', '.join(missing)})",
            )

        base = settings.public_base_url.rstrip("/")
        twilio_url = (
            f"https://api.twilio.com/2010-04-01/Accounts/"
            f"{settings.twilio_account_sid}/Calls.json"
        )
        voice_webhook = f"{base}/api/telephony/twilio/voice?call_id={call_id}"
        status_webhook = f"{base}/api/telephony/twilio/status-callback"
        auth_user = settings.twilio_api_key_sid or settings.twilio_account_sid
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.post(
                    twilio_url,
                    auth=(auth_user, settings.twilio_auth_token),
                    data={
                        "To": customer_phone,
                        "From": settings.twilio_phone_number,
                        "Url": voice_webhook,
                        "StatusCallback": status_webhook,
                        "StatusCallbackMethod": "POST",
                    },
                )
            if resp.status_code in (200, 201):
                sid = resp.json().get("sid")
                if sid:
                    return sid, "live", None
                return (
                    f"twilio-failed-{uuid.uuid4().hex[:12]}",
                    "failed",
                    "Twilio response did not include a call SID",
                )
            try:
                err_msg = resp.json().get("message") or resp.text[:200]
            except Exception:
                err_msg = resp.text[:200]
            return (
                f"twilio-failed-{uuid.uuid4().hex[:12]}",
                "failed",
                f"Twilio HTTP {resp.status_code}: {err_msg}",
            )
        except Exception as exc:
            return (
                f"twilio-failed-{uuid.uuid4().hex[:12]}",
                "failed",
                f"Twilio request error: {exc}",
            )

    def auto_trigger_outbound_call(
        self,
        db: Session,
        *,
        ticket: Ticket,
        phone_number: str,
        actor_id: UUID | None = None,
        actor_type: str = "system",
        raise_on_dial_failure: bool = False,
    ) -> Call | None:
        clean_phone = normalize_phone(phone_number)
        if not clean_phone or not settings.auto_outbound_call_on_ticket:
            return None

        call_id = uuid.uuid4()
        provider_call_id, delivery_mode, error_detail = self._place_twilio_call(
            clean_phone, call_id
        )
        masked = mask_phone(clean_phone)

        if delivery_mode == "failed":
            call_status = CallStatus.FAILED
            end_reason = (error_detail or "twilio_dial_failed")[:100]
            event_type = "outbound_call_failed"
            note = f"Twilio outbound call failed to {masked}: {error_detail}"
        elif delivery_mode == "simulated":
            call_status = CallStatus.CREATED
            end_reason = None
            event_type = "outbound_call_simulated"
            note = f"Simulated outbound call ({provider_call_id}) queued for {masked} ({error_detail})"
        else:
            call_status = CallStatus.CREATED
            end_reason = None
            event_type = "outbound_call_auto_triggered"
            note = f"Twilio outbound call ({provider_call_id}) initiated to {masked}"

        call = Call(
            id=call_id,
            ticket_id=ticket.id,
            transport=CallTransport.PHONE,
            status=call_status,
            provider_call_id=provider_call_id,
            masked_number=masked,
            end_reason=end_reason,
            ended_at=datetime.now(timezone.utc) if delivery_mode == "failed" else None,
            model_version=settings.default_model_version,
            prompt_version=settings.default_prompt_version,
        )
        db.add(call)
        db.add(
            TicketEvent(
                ticket_id=ticket.id,
                actor_id=actor_id,
                actor_type=actor_type,
                event_type=event_type,
                from_status=ticket.status,
                to_status=ticket.status,
                note=note,
            )
        )
        db.commit()
        db.refresh(call)

        if raise_on_dial_failure and delivery_mode == "failed":
            raise TelephonyDialError(error_detail or "Twilio failed to place the outbound call")

        return call

    def handle_status_webhook(
        self,
        db: Session,
        *,
        provider_call_id: str,
        call_status: str,
    ) -> Call | None:
        call = db.scalar(
            select(Call).where(Call.provider_call_id == provider_call_id)
        )
        if call is None:
            return None

        normalized = call_status.strip().lower()
        now = datetime.now(timezone.utc)
        if normalized in {"in-progress", "ringing", "answered", "queued"}:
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
