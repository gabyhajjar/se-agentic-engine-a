"""Settings for the RAGaaS client (P8-7 R1.1).

Variable names match the committed ``.env.example`` RAGaaS block verbatim.
The GCP variables (``RAGAAS_GCP_PROJECT``/``RAGAAS_GCS_BUCKET``/
``RAGAAS_PUBSUB_TOPIC``) belong to the v2 file-ingest tier and are read only
when that tier lands — v1 text-mode ingest is pure REST (R0b finding).
"""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    RAGAAS_SSO_TOKEN_URL: str = "https://id.cisco.com/oauth2/default/v1/token"
    RAGAAS_INGEST_URL: str = (
        "https://chat-ai.cisco.com/genai-rag/ingest/v1.0/ragaas_ingest"
    )
    RAGAAS_CHAT_URL: str = "https://chat-ai.cisco.com/genai-rag/api/v2.0/ragaas"

    RAGAAS_INGEST_API_KEY: str
    RAGAAS_INGEST_CLIENT_ID: str
    RAGAAS_INGEST_CLIENT_SECRET: str
    RAGAAS_SEARCH_API_KEY: str
    RAGAAS_SEARCH_CLIENT_ID: str
    RAGAAS_SEARCH_CLIENT_SECRET: str

    # The documented ingest calls carry a ``client-id`` header; the vendor docs
    # disagree on its value (OAuth client-id in the curl samples, appKey in the
    # Python sample — both accepted live, R0b). Empty → RAGAAS_INGEST_CLIENT_ID.
    RAGAAS_CLIENT_ID_HEADER: str = ""

    # Prefixed onto relative table_registry.sharepoint_path values to build
    # citation URLs (the vendor suppresses non-cisco.com reference links —
    # verified live: relative paths yield reference_urls=[]). Example:
    # https://<tenant>/sites/<site>/Shared%20Documents
    RAGAAS_CITATION_BASE_URL: str = ""

    REDIS_URL: str = "redis://redis:6379/0"

    TOKEN_CACHE_TTL_SECONDS: int = 3300
    TOKEN_REFRESH_INTERVAL_SECONDS: int = 3000

    HTTP_TIMEOUT_SECONDS: float = 60.0

    LOG_LEVEL: str = "INFO"

    @property
    def status_url(self) -> str:
        """The ingest-status endpoint lives beside the ingest endpoint."""
        return self.RAGAAS_INGEST_URL.rsplit("/", 1)[0] + "/ragaas_ingest_status"

    @property
    def client_id_header(self) -> str:
        return self.RAGAAS_CLIENT_ID_HEADER or self.RAGAAS_INGEST_CLIENT_ID
