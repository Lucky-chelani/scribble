from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class CallCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    transport: Literal["browser"] = "browser"


class CallResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    ticket_id: UUID
    status: str
    transport: str
    started_at: datetime | None
    ended_at: datetime | None
    created_at: datetime


class CallListResponse(BaseModel):
    items: list[CallResponse]