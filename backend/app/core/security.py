import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from pwdlib import PasswordHash

from app.core.config import settings

_hasher = PasswordHash.recommended()


# ---------- Passwords (Argon2) ----------

def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, hashed: str) -> bool:
    return _hasher.verify(password, hashed)


# ---------- Access token (JWT) ----------

def create_access_token(user_id: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user_id,
        "type": "access",
        "iat": now,
        "exp": now + timedelta(minutes=settings.access_token_expire_minutes),
    }
    return jwt.encode(
        payload,
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )


def decode_access_token(token: str) -> dict:
    payload = jwt.decode(
        token,
        settings.jwt_secret_key,
        algorithms=[settings.jwt_algorithm],
    )
    if payload.get("type") != "access":
        raise jwt.InvalidTokenError("Not an access token")
    return payload


# ---------- Voice session token (short-lived JWT) ----------

def create_voice_session_token(call_id: str, ticket_id: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": call_id,
        "ticket_id": ticket_id,
        "type": "voice_session",
        "iat": now,
        "exp": now + timedelta(minutes=settings.voice_session_expire_minutes),
    }
    return jwt.encode(
        payload,
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )


def decode_voice_session_token(token: str) -> dict:
    payload = jwt.decode(
        token,
        settings.jwt_secret_key,
        algorithms=[settings.jwt_algorithm],
    )
    if payload.get("type") != "voice_session":
        raise jwt.InvalidTokenError("Not a voice session token")
    return payload


# ---------- Refresh token & Private ticket link key ----------

def generate_refresh_token() -> str:
    return secrets.token_urlsafe(48)


def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_ticket_link_key() -> str:
    return secrets.token_urlsafe(32)


def hash_ticket_link_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


# ---------- Privacy masking & sensitive data redaction ----------

_CARD_PATTERN = re.compile(r"\b(?:\d[ -]*?){13,19}\b")
_SENSITIVE_CODE_PATTERN = re.compile(
    r"(?i)\b(otp|pin|cvv|passcode|password)(\s*(?:is|:|-)?\s*)(\d{3,8})\b"
)


def redact_sensitive_text(text: str) -> str:
    """Removes card numbers, PINs, CVVs and OTPs from transcript text."""
    redacted = _CARD_PATTERN.sub("[REDACTED_CARD]", text)
    redacted = _SENSITIVE_CODE_PATTERN.sub(r"\1\2[REDACTED]", redacted)
    return redacted


def mask_email(email: str | None) -> str | None:
    if not email or "@" not in email:
        return email
    local, domain = email.split("@", 1)
    if len(local) <= 2:
        masked_local = local[0] + "***"
    else:
        masked_local = local[0] + "***" + local[-1]
    return f"{masked_local}@{domain}"


def mask_phone(phone: str | None) -> str | None:
    if not phone:
        return phone
    digits = re.sub(r"\D", "", phone)
    if len(digits) <= 4:
        return "****"
    return f"******{digits[-4:]}"