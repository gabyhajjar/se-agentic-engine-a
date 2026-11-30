"""Internal errors."""

from __future__ import annotations


class SyncIngesterError(Exception):
    """Base."""


class Throttled(SyncIngesterError):
    def __init__(self, retry_after_seconds: int) -> None:
        self.retry_after_seconds = retry_after_seconds
        super().__init__(f"sharepoint-gateway throttled, retry after {retry_after_seconds}s")


class NotFound(SyncIngesterError):
    pass


class Upstream(SyncIngesterError):
    def __init__(self, status: int, body: str) -> None:
        self.status = status
        self.body = body
        super().__init__(f"sharepoint-gateway upstream {status}: {body[:200]}")


class SchemaMismatch(SyncIngesterError):
    """Header row of the workbook doesn't carry every registered source_header."""


class CoercionError(SyncIngesterError):
    """A specific cell value cannot be coerced to its registered sql_type."""


class IngestAborted(SyncIngesterError):
    """Too many row errors; transaction rolled back."""
