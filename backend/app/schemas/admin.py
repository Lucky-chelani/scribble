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
    unassign: bool = False
    category: str | None = Field(default=None, max_length=100)
    note: str | None = Field(default=None, max_length=5000)


class AdminTicketAssignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assigned_to: UUID | None = None
    note: str | None = Field(default=None, max_length=2000)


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


class KnowledgeChunkCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3, max_length=255)
    category: str = Field(default="general", max_length=100)
    content: str = Field(min_length=10, max_length=10000)
    keywords: str | None = Field(default=None, max_length=500)


class KnowledgeChunkResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    category: str
    content: str
    keywords: str | None
    created_at: datetime


class PaymentRecordCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    transaction_id: str = Field(min_length=3, max_length=64)
    user_id: UUID | None = None
    customer_email: str | None = Field(default=None, max_length=255)
    customer_phone: str | None = Field(default=None, max_length=30)
    amount: float = Field(gt=0)
    currency: str = Field(default="INR", max_length=10)
    status: Literal["paid", "failed", "pending", "refunded"] = "paid"
    payment_method: str = Field(default="upi", max_length=50)
    order_id: str | None = Field(default=None, max_length=64)
    refund_eta: str | None = Field(default=None, max_length=100)


class PaymentRecordResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    transaction_id: str
    user_id: UUID | None
    customer_email: str | None
    customer_phone: str | None
    amount: float
    currency: str
    status: str
    payment_method: str
    order_id: str | None
    refund_eta: str | None
    created_at: datetime


class OrderRecordCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: str = Field(min_length=3, max_length=64)
    transaction_id: str | None = Field(default=None, max_length=64)
    user_id: UUID | None = None
    customer_email: str | None = Field(default=None, max_length=255)
    customer_phone: str | None = Field(default=None, max_length=30)
    amount: float = Field(gt=0)
    order_state: Literal[
        "not_created", "confirmed", "processing", "shipped", "delivered", "cancelled"
    ] = "confirmed"
    items_summary: str | None = Field(default=None, max_length=2000)
    description: str | None = Field(default=None, max_length=4000)
    shipping_status: str = Field(default="processing", max_length=40)
    tracking_number: str | None = Field(default=None, max_length=80)
    courier_name: str | None = Field(default=None, max_length=80)
    estimated_delivery: str | None = Field(default=None, max_length=50)
    shipping_address_masked: str | None = Field(default=None, max_length=255)


class OrderRecordResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    order_id: str
    transaction_id: str | None
    user_id: UUID | None
    customer_name: str | None = None
    customer_email: str | None
    customer_phone: str | None
    amount: float
    currency: str = "INR"
    order_state: str
    items_summary: str | None
    description: str | None = None
    payment_status: str | None = None
    payment_method: str | None = None
    refund_eta: str | None = None
    shipping_status: str = "processing"
    tracking_number: str | None = None
    courier_name: str | None = None
    estimated_delivery: str | None = None
    shipping_address_masked: str | None = None
    linked_tickets_count: int | None = None
    created_at: datetime
    updated_at: datetime


UserRoleLiteral = Literal["customer", "agent", "admin"]


class AdminUserRoleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: UserRoleLiteral


class AdminUserListItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    name: str | None
    phone: str | None
    role: str
    created_at: datetime


class AdminUserListResponse(BaseModel):
    items: list[AdminUserListItem]
    total: int
    limit: int
    offset: int
