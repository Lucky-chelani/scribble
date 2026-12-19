from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints

from app.schemas.call import CallResponse

Query = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=5, max_length=10000)
]
Category = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
PhoneOpt = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=7, max_length=30)
]


class TicketCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    original_query: Query
    category: Category | None = None
    phone: PhoneOpt | None = None
    auto_call: bool = True


class TicketResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    ticket_number: str
    user_id: UUID | None = None
    assigned_to: UUID | None = None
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
    original_query: str
    category: str | None
    status: str
    created_at: datetime
    updated_at: datetime


class TicketListResponse(BaseModel):
    items: list[TicketListItem]
    limit: int
    offset: int