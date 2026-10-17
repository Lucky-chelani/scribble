import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

Speaker = Literal["customer", "agent"]

SegmentText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5000)]
FullText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200000)]
Language = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=16)]


class TranscriptSegmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sequence_no: int = Field(ge=0)
    speaker: Speaker
    text: SegmentText
    start_ms: int | None = Field(default=None, ge=0)
    end_ms: int | None = Field(default=None, ge=0)
    confidence: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def check_time_order(self):
        if (
            self.start_ms is not None
            and self.end_ms is not None
            and self.end_ms < self.start_ms
        ):
            raise ValueError("end_ms must be greater than or equal to start_ms")
        return self


class TranscriptCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: Language | None = None
    full_text: FullText | None = None
    segments: list[TranscriptSegmentCreate] = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def check_unique_sequence(self):
        numbers = [s.sequence_no for s in self.segments]
        if len(numbers) != len(set(numbers)):
            raise ValueError("segments must have unique sequence_no values")
        return self


class TranscriptResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    call_id: uuid.UUID
    full_text: str
    language: str | None
    created_at: datetime


class TranscriptSegmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    sequence_no: int
    speaker: str
    text: str
    start_ms: int | None
    end_ms: int | None
    confidence: float | None


class TranscriptSegmentListResponse(BaseModel):
    items: list[TranscriptSegmentResponse]
    total: int
    limit: int
    offset: int