from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field

from app.services.tts_service import TTSService

router = APIRouter(prefix="/api/tts", tags=["TTS Audio"])

tts_service = TTSService()


class TTSSpeakRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=2000)
    language: str | None = Field(default="auto", max_length=16)
    voice: str | None = Field(default=None, max_length=80)
    rate: str | None = Field(default=None, max_length=16)


@router.get("/voices")
def list_tts_voices():
    """Returns curated Hindi & Indian-English neural voices managed by the backend."""
    return tts_service.list_voices()


@router.post("/speak")
async def speak_text(payload: TTSSpeakRequest):
    """Synthesizes natural MP3 speech audio for the given text."""
    lang = None if not payload.language or payload.language == "auto" else payload.language
    audio_bytes, chosen_voice = await tts_service.synthesize_mp3_async(
        payload.text,
        language=lang,
        voice=payload.voice,
        rate=payload.rate,
    )
    if not audio_bytes:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Backend TTS audio could not be generated right now",
        )
    return Response(
        content=audio_bytes,
        media_type="audio/mpeg",
        headers={"X-TTS-Voice": chosen_voice},
    )
