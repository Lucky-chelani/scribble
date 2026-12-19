from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.call import CallResponse
from app.schemas.ticket import TicketResponse

TicketStatusLiteral = Literal[
    "open", "in_progress", "resolved", "closed", "escalated"
]


class AdminTicketUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: TicketStatusLiteral | None = None
    assigned_to: UUID | None = None
    category: str | None = Field(default=None, max_length=100)
    note: str | None = Field(default=None, max_length=5000)


class TicketEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    ticket_id: UUID
    actor_id: UUID | None
    actor_type: str
    event_type: str
    from_status: str | None
    to_status: str | None
    note: str | None
    created_at: datetime


class AdminTicketDetailResponse(BaseModel):
    ticket: TicketResponse
    guest_name: str | None = None
    guest_email: str | None = None
    guest_phone: str | None = None
    customer_email: str | None = None
    calls: list[CallResponse]
    events: list[TicketEventResponse]


class AdminTicketListResponse(BaseModel):
    items: list[TicketResponse]
    total: int
    limit: int
    offset: int


class AnalyticsOverviewResponse(BaseModel):
    total_tickets: int
    tickets_by_status: dict[str, int]
    tickets_by_category: dict[str, int]
    total_calls: int
    calls_by_status: dict[str, int]
    average_call_duration_seconds: float
    resolution_rate: float
    escalation_rate: float
    sentiment_breakdown: dict[str, int]
    top_intents: dict[str, int]
    total_tool_calls: int


class OutboundCallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_id: UUID
    customer_phone: str = Field(min_length=7, max_length=30)
    caller_id_series: Literal["1600", "1601", "140", "other"] = "1600"
    call_purpose: Literal["service", "promotional"] = "service"


class ExotelStatusCallbackRequest(BaseModel):
    provider_call_id: str = Field(min_length=1, max_length=255)
    status: str = Field(min_length=1, max_length=60)
