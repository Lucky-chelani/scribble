from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

ToolName = Literal[
    "get_customer",
    "check_payment",
    "get_order_status",
    "update_ticket",
    "create_resolution",
    "escalate_ticket",
]

SentimentType = Literal["positive", "neutral", "negative"]
ResolutionType = Literal["resolved", "escalated", "unresolved", "abandoned"]


class VoiceSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    link_key: str | None = None
    consent: bool = True
    consent_version: str = Field(default="v1.0", max_length=50)
    model_version: str | None = Field(default=None, max_length=100)
    prompt_version: str | None = Field(default=None, max_length=100)


class VoiceSessionResponse(BaseModel):
    session_token: str
    token_type: str = "bearer"
    expires_in: int
    call_id: UUID
    ticket_id: UUID
    ticket_number: str
    original_query: str
    category: str | None
    current_step: str
    allowed_tools: list[str]
    starter_instructions: str


class ToolCallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_name: ToolName
    inputs: dict[str, Any] = Field(default_factory=dict)


class ToolCallResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    call_id: UUID
    tool_name: str
    inputs: dict[str, Any]
    result: dict[str, Any]
    status: str
    duration_ms: int | None
    current_step: str | None = None
    ticket_status: str | None = None
    created_at: datetime


class ToolCallListResponse(BaseModel):
    items: list[ToolCallResponse]


class CallAnalysisCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=3, max_length=10000)
    intent: str | None = Field(default=None, max_length=100)
    sentiment: SentimentType | None = None
    resolution: ResolutionType
    solution: str | None = Field(default=None, max_length=5000)
    escalation_reason: str | None = Field(default=None, max_length=5000)
    confidence: float | None = Field(default=None, ge=0, le=1)
    model_version: str | None = Field(default=None, max_length=100)
    prompt_version: str | None = Field(default=None, max_length=100)


class CallAnalysisResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    call_id: UUID
    summary: str
    intent: str | None
    sentiment: str | None
    resolution: str
    solution: str | None
    escalation_reason: str | None
    confidence: float | None
    model_version: str | None
    prompt_version: str | None
    created_at: datetime


class ConverseTurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_text: str = Field(default="", max_length=5000)
    language: str = Field(default="en", max_length=16)
    link_key: str | None = None
    include_audio: bool = False
    voice: str | None = Field(default=None, max_length=80)


class ConverseTurnResponse(BaseModel):
    reply_text: str
    call_id: UUID
    ticket_id: UUID
    ticket_number: str
    call_status: str
    ticket_status: str
    current_step: str
    tools_executed: list[dict[str, Any]]
    rag_context: list[dict[str, Any]]
    should_end_call: bool
    reply_source: str | None = None
    audio_base64: str | None = None
    audio_content_type: str | None = None
    tts_voice: str | None = None
