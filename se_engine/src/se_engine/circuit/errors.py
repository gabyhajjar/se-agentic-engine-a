"""Domain errors for the CIRCUIT client. Moved verbatim from circuit-gateway (P1).

These were mapped to HTTP responses by the old gateway's routes.py; in-process
callers map them to their own error types (see ai-engine's circuit_client).
"""

from __future__ import annotations

import re


class CircuitGatewayError(Exception):
    """Base class for all errors raised by the CIRCUIT client."""


class ModelNotAllowed(CircuitGatewayError):
    def __init__(self, model: str) -> None:
        self.model = model
        super().__init__(f"model not allowed: {model}")


class AuthError(CircuitGatewayError):
    """Okta or CIRCUIT 401/403 that survived a refresh."""


class RateLimited(CircuitGatewayError):
    def __init__(self, retry_after: int | None) -> None:
        self.retry_after = retry_after
        super().__init__("upstream rate limited")


_APPKEY = re.compile(r'(appkey\\?"\s*:\s*\\?")[^"\\]*')


def redact(body: str) -> str:
    """CIRCUIT echoes the request's ``user`` field, appkey included, in some
    error bodies (seen on a 400 for an unknown session id). Error text is
    logged, audited and shown in traces: never let the key reach them."""
    return _APPKEY.sub(r"\1[redacted]", body)


class Upstream(CircuitGatewayError):
    def __init__(self, status: int, body: str) -> None:
        body = redact(body)
        self.status = status
        self.body = body
        super().__init__(f"upstream error {status}: {body[:200]}")
