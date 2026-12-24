from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints

from app.schemas.call import CallResponse
from app.schemas.order import OrderSummaryResponse

Query = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=5, max_length=10000)
]
Category = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
OrderIdOpt = Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)]
PhoneOpt = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=7, max_length=30)
]


class TicketCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    original_query: Query
    category: Category | None = None
    order_id: OrderIdOpt | None = None
    phone: PhoneOpt | None = None
    auto_call: bool = True


class TicketResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    ticket_number: str
    user_id: UUID | None = None
    assigned_to: UUID | None = None
    assigned_to_name: str | None = None
    assigned_to_email: str | None = None
    order_id: str | None = None
    order: OrderSummaryResponse | None = None
    original_query: str
    category: str | None
    status: str
    auto_call: CallResponse | None = None
    created_at: datetime
    updated_at: datetime


class TicketListItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    ticket_number: str
    order_id: str | None = None
    assigned_to: UUID | None = None
    original_query: str
    category: str | None
    status: str
    created_at: datetime
    updated_at: datetime


class TicketListResponse(BaseModel):
    items: list[TicketListItem]
    limit: int
    offset: int