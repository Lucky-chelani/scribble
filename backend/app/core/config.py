from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    database_url: str
    jwt_secret_key: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 30
    test_database_url: str | None = None
    cors_origins: str = "http://localhost:5173"

    s3_endpoint_url: str | None = None
    s3_bucket: str | None = None
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None
    s3_region: str = "auto"
    recording_url_expires_seconds: int = 900
    recording_max_bytes: int = 104857600
    recording_retention_days: int = 90

    voice_session_expire_minutes: int = 15
    ticket_link_expire_days: int = 30
    voice_worker_secret: str | None = None
    default_model_version: str = "gemini-2.5-flash"
    default_prompt_version: str = "v1.0"

    # Gemini AI (Primary LLM)
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.5-flash"

    # DeepSeek AI (Optional Secondary Fallback LLM — OpenAI-compatible)
    deepseek_api_key: str | None = None
    deepseek_model: str = "deepseek-chat"
    deepseek_base_url: str = "https://api.deepseek.com"

    # Twilio Voice Telephony
    auto_outbound_call_on_ticket: bool = True
    twilio_account_sid: str | None = None
    twilio_api_key_sid: str | None = None
    twilio_auth_token: str | None = None
    twilio_phone_number: str | None = None
    twilio_voice_hi: str = "Polly.Aditi"
    twilio_voice_en: str = "Polly.Aditi"
    public_base_url: str = "https://sunosewaai-backend.onrender.com"

    # Backend-managed Neural TTS Audio (edge-tts — free, no API key required)
    tts_enabled: bool = True
    tts_voice_hi: str = "hi-IN-SwaraNeural"
    tts_voice_en: str = "en-IN-NeerjaNeural"
    tts_rate: str = "+0%"

    # Optional bootstrap admin email (auto-promoted on signup)
    initial_admin_email: str | None = None

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        extra="ignore",
    )


settings = Settings()
