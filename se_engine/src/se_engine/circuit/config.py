"""Settings for the CIRCUIT client. Moved verbatim from circuit-gateway (P1)."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    OKTA_CLIENT_ID: str
    OKTA_CLIENT_SECRET: str
    OKTA_TOKEN_URL: str = "https://id.cisco.com/oauth2/default/v1/token"

    CIRCUIT_APPKEY: str
    CIRCUIT_BASE_URL: str = "https://chat-ai.cisco.com"
    CIRCUIT_API_VERSION: str = "2025-04-01-preview"

    REDIS_URL: str = "redis://redis:6379/0"

    DEFAULT_MODEL: str = "gemini-3.1-flash-lite"
    CIRCUIT_ALLOWED_MODELS: str = "gemini-3.1-flash-lite,gpt-5-nano"

    TOKEN_CACHE_TTL_SECONDS: int = 3300
    TOKEN_REFRESH_INTERVAL_SECONDS: int = 3000

    LOG_LEVEL: str = "INFO"

    @property
    def allowed_models(self) -> set[str]:
        return {m.strip() for m in self.CIRCUIT_ALLOWED_MODELS.split(",") if m.strip()}
