"""Internal errors."""

from __future__ import annotations


class SyncDetectorError(Exception):
    """Base."""


class Throttled(SyncDetectorError):
    def __init__(self, retry_after_seconds: int) -> None:
        self.retry_after_seconds = retry_after_seconds
        super().__init__(f"sharepoint-gateway throttled, retry after {retry_after_seconds}s")


class NotFound(SyncDetectorError):
    pass


class Upstream(SyncDetectorError):
    def __init__(self, status: int, body: str) -> None:
        self.status = status
        self.body = body
        super().__init__(f"sharepoint-gateway upstream {status}: {body[:200]}")
