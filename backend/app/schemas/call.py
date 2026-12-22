from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class CallCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    transport: Literal["browser"] = "browser"


class CallActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    link_key: str | None = None


class CallResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    ticket_id: UUID
    status: str
    transport: str
    current_step: str = "greet_and_notify"
    provider_call_id: str | None = None
    masked_number: str | None = None
    end_reason: str | None = None
    model_version: str | None = None
    prompt_version: str | None = None
    started_at: datetime | None
    ended_at: datetime | None
    created_at: datetime


class CallListResponse(BaseModel):
    items: list[CallResponse]