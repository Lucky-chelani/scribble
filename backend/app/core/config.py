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
    default_model_version: str = "claude-opus-5.5-low"
    default_prompt_version: str = "v1.0"

    auto_outbound_call_on_ticket: bool = True
    exotel_sid: str | None = None
    exotel_api_key: str | None = None
    exotel_api_token: str | None = None
    exotel_subdomain: str = "api.in.exotel.com"
    exotel_caller_id: str | None = None
    exotel_app_id: str | None = None

    twilio_account_sid: str | None = None
    twilio_api_key_sid: str | None = None
    twilio_auth_token: str | None = None
    twilio_phone_number: str | None = None
    public_base_url: str = "https://sunosewaai-backend.onrender.com"

    bland_api_key: str | None = None
    vapi_api_key: str | None = None
    vapi_phone_number_id: str | None = None
    bolna_api_key: str | None = None
    bolna_agent_id: str | None = None

    groq_api_key: str | None = None
    gemini_api_key: str | None = None
    anthropic_api_key: str | None = None
    sarvam_api_key: str | None = None
    
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        extra="ignore",
    )


settings = Settings()