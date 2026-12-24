"""Backend-managed Neural TTS service powered by edge-tts (free, zero API key)."""
import asyncio
import base64
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from app.core.config import settings

logger = logging.getLogger(__name__)

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097f]")

CURATED_VOICES: list[dict[str, str]] = [
    {
        "id": "hi-IN-SwaraNeural",
        "language": "hi-IN",
        "gender": "female",
        "label": "Swara — Hindi (Natural Female)",
    },
    {
        "id": "hi-IN-MadhurNeural",
        "language": "hi-IN",
        "gender": "male",
        "label": "Madhur — Hindi (Natural Male)",
    },
    {
        "id": "en-IN-NeerjaNeural",
        "language": "en-IN",
        "gender": "female",
        "label": "Neerja — Indian English (Natural Female)",
    },
    {
        "id": "en-IN-PrabhatNeural",
        "language": "en-IN",
        "gender": "male",
        "label": "Prabhat — Indian English (Natural Male)",
    },
]

_ALLOWED_VOICE_IDS = {v["id"] for v in CURATED_VOICES}
_EXECUTOR = ThreadPoolExecutor(max_workers=2)


class TTSService:
    """Synthesizes natural MP3 speech audio for Hindi, Hinglish, and Indian English."""

    def resolve_voice(
        self,
        text: str,
        *,
        language: str | None = None,
        requested_voice: str | None = None,
    ) -> str:
        if requested_voice and requested_voice in _ALLOWED_VOICE_IDS:
            return requested_voice
        lang = (language or "").strip().lower()
        if lang.startswith("hi") or _DEVANAGARI_RE.search(text or ""):
            return settings.tts_voice_hi
        return settings.tts_voice_en

    def list_voices(self) -> dict[str, Any]:
        return {
            "enabled": settings.tts_enabled,
            "default_voice_hi": settings.tts_voice_hi,
            "default_voice_en": settings.tts_voice_en,
            "default_rate": settings.tts_rate,
            "voices": CURATED_VOICES,
        }

    async def synthesize_mp3_async(
        self,
        text: str,
        *,
        language: str | None = None,
        voice: str | None = None,
        rate: str | None = None,
    ) -> tuple[bytes, str]:
        clean = (text or "").strip()
        if not clean or not settings.tts_enabled:
            return b"", ""

        chosen_voice = self.resolve_voice(
            clean, language=language, requested_voice=voice
        )
        chosen_rate = (rate or settings.tts_rate or "+0%").strip()
        try:
            import edge_tts

            buf = bytearray()
            communicate = edge_tts.Communicate(
                clean, chosen_voice, rate=chosen_rate
            )
            async for chunk in communicate.stream():
                if chunk.get("type") == "audio":
                    buf.extend(chunk["data"])
            return bytes(buf), chosen_voice
        except Exception as exc:
            logger.warning(
                "Backend TTS synthesis failed (voice=%s): %s: %s",
                chosen_voice,
                type(exc).__name__,
                exc,
            )
            return b"", chosen_voice

    def synthesize_mp3_sync(
        self,
        text: str,
        *,
        language: str | None = None,
        voice: str | None = None,
        rate: str | None = None,
    ) -> tuple[bytes, str]:
        """Safe sync wrapper usable inside FastAPI threadpool endpoints."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(
                self.synthesize_mp3_async(
                    text, language=language, voice=voice, rate=rate
                )
            )
        fut = _EXECUTOR.submit(
            asyncio.run,
            self.synthesize_mp3_async(
                text, language=language, voice=voice, rate=rate
            ),
        )
        return fut.result(timeout=20.0)

    def synthesize_base64_sync(
        self,
        text: str,
        *,
        language: str | None = None,
        voice: str | None = None,
        rate: str | None = None,
    ) -> tuple[str | None, str | None]:
        audio_bytes, chosen_voice = self.synthesize_mp3_sync(
            text, language=language, voice=voice, rate=rate
        )
        if not audio_bytes:
            return None, chosen_voice or None
        return base64.b64encode(audio_bytes).decode("ascii"), chosen_voice
