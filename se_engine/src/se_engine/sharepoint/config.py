"""Settings for the MS Graph / SharePoint client. Moved verbatim from
sharepoint-gateway (P1)."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    GRAPH_TENANT_ID: str
    GRAPH_CLIENT_ID: str
    GRAPH_CLIENT_SECRET: str
    GRAPH_SCOPE: str = "https://graph.microsoft.com/.default"
    GRAPH_TOKEN_URL_TEMPLATE: str = (
        "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
    )
    GRAPH_BASE_URL: str = "https://graph.microsoft.com/v1.0"

    SHAREPOINT_SITE_ID: str
    SHAREPOINT_ROOT_FOLDER: str = "/Shared Documents/Data"

    GRAPH_POOL_SIZE: int = 6
    GRAPH_RATE_LIMIT_PER_MINUTE: int = 60

    REDIS_URL: str = "redis://redis:6379/0"

    TOKEN_CACHE_TTL_SECONDS: int = 3300
    TOKEN_REFRESH_INTERVAL_SECONDS: int = 3000

    HEADER_CACHE_TTL_SECONDS: int = 300

    LOG_LEVEL: str = "INFO"

    @property
    def token_url(self) -> str:
        return self.GRAPH_TOKEN_URL_TEMPLATE.format(tenant=self.GRAPH_TENANT_ID)
