from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    StringConstraints,
    model_validator,
)

from app.schemas.call import CallResponse
from app.schemas.order import OrderSummaryResponse

QueryStr = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=5, max_length=10000)
]
CategoryStr = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=100)
]
NameStr = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)
]
PhoneStr = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=7, max_length=30)
]


class PublicTicketCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    original_query: QueryStr
    category: CategoryStr | None = None
    order_id: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None
    guest_name: NameStr | None = None
    guest_email: EmailStr | None = None
    guest_phone: PhoneStr | None = None
    auto_call: bool = True
    consent: bool = True
    consent_version: str = Field(default="v1.0", max_length=50)

    @model_validator(mode="after")
    def validate_consent(self):
        if not self.consent:
            raise ValueError("Recording and data processing consent is required")
        return self


class PublicTicketCreatedResponse(BaseModel):
    id: UUID
    ticket_number: str
    status: str
    original_query: str
    category: str | None
    order_id: str | None = None
    order: OrderSummaryResponse | None = None
    link_key: str
    private_url: str
    link_expires_at: datetime
    auto_call: CallResponse | None = None
    created_at: datetime


class PublicTicketDetailResponse(BaseModel):
    id: UUID
    ticket_number: str
    status: str
    original_query: str
    category: str | None
    order_id: str | None = None
    order: OrderSummaryResponse | None = None
    assigned_to_name: str | None = None
    consent_at: datetime | None
    consent_version: str | None
    created_at: datetime
    updated_at: datetime
    calls: list[CallResponse]
    latest_resolution: str | None = None
    latest_summary: str | None = None


class LeadCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: NameStr
    email: EmailStr | None = None
    phone: PhoneStr | None = None
    company: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=255)
    ] | None = None
    message: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=5, max_length=5000)
    ]
    service_interest: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=100)
    ] | None = None
    consent: bool = True

    @model_validator(mode="after")
    def check_contact_and_consent(self):
        if not self.email and not self.phone:
            raise ValueError("Either email or phone must be provided")
        if not self.consent:
            raise ValueError("Consent is required to submit a contact request")
        return self


class LeadResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    email: str | None
    phone: str | None
    company: str | None
    message: str
    service_interest: str | None
    consent: bool
    created_at: datetime
