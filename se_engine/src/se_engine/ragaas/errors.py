"""Domain errors for the RAGaaS client (P8-7 R1.1).

Mirrors ``se_engine.circuit.errors``. One addition: the RAGaaS gateway
frequently answers HTTP 200 with an application-level error envelope
(``{"errorCode": "110", "status": "error", ...}``) — ``IngestRejected``
carries that envelope so callers can distinguish "bad payload" from
transport failures.
"""

from __future__ import annotations


class RagaasError(Exception):
    """Base class for all errors raised by the RAGaaS client."""


class AuthError(RagaasError):
    """Okta or RAGaaS 401/403 that survived a token refresh."""


class RateLimited(RagaasError):
    def __init__(self, retry_after: int | None) -> None:
        self.retry_after = retry_after
        super().__init__("ragaas rate limited")


class Upstream(RagaasError):
    def __init__(self, status: int, body: str) -> None:
        self.status = status
        self.body = body
        super().__init__(f"ragaas upstream error {status}: {body[:200]}")


class IngestRejected(RagaasError):
    """HTTP 200 with an application-level error envelope (errorCode != 0)."""

    def __init__(self, error_code: str, message: str) -> None:
        self.error_code = error_code
        self.message = message
        super().__init__(f"ragaas ingest rejected [{error_code}]: {message}")
