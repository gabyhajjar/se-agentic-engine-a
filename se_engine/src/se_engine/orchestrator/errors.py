"""Internal errors."""

from __future__ import annotations


class AiEngineError(Exception):
    """Base."""


class CircuitGatewayError(AiEngineError):
    def __init__(self, status: int, code: str, message: str) -> None:
        self.status = status
        self.code = code
        super().__init__(f"circuit-gateway {status} {code}: {message[:200]}")


class CircuitRateLimited(CircuitGatewayError):
    def __init__(self, retry_after_seconds: int | None) -> None:
        self.retry_after_seconds = retry_after_seconds
        super().__init__(429, "rate_limit", "upstream rate limited")
