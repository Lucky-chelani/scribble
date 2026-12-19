import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

AudioFormat = Literal["webm", "ogg", "mp3", "wav", "m4a"]


class RecordingUploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: AudioFormat


class RecordingUploadResponse(BaseModel):
    upload_url: str
    method: Literal["PUT"] = "PUT"
    headers: dict[str, str]
    object_key: str
    expires_in: int


class RecordingCompleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    object_key: str = Field(min_length=1, max_length=512)
    duration_seconds: int | None = Field(default=None, ge=0, le=86400)


class RecordingResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    call_id: uuid.UUID
    duration_seconds: int | None
    format: str | None
    delete_after: datetime | None = None
    created_at: datetime


class PlaybackUrlResponse(BaseModel):
    url: str
    expires_in: int