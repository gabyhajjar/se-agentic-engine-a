"""Domain errors for the MS Graph client. Moved verbatim from sharepoint-gateway (P1).

In-process callers map these to their own error types (see each sync service's
``sp_client``)."""

from __future__ import annotations


class GatewayError(Exception):
    """Base class."""


class AuthError(GatewayError):
    """Graph 401/403 that survived a refresh, or token-fetch failure."""


class Throttled(GatewayError):
    def __init__(self, retry_after_seconds: int) -> None:
        self.retry_after_seconds = retry_after_seconds
        super().__init__(f"throttled by Graph, retry after {retry_after_seconds}s")


class NotFound(GatewayError):
    pass


class InputError(GatewayError):
    pass


class Upstream(GatewayError):
    def __init__(self, status: int, body: str) -> None:
        self.status = status
        self.body = body
        super().__init__(f"graph upstream {status}: {body[:200]}")
