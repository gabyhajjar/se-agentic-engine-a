"""Internal errors."""

from __future__ import annotations


class BotAdapterError(Exception):
    """Base."""


class WebexSendError(BotAdapterError):
    def __init__(self, status: int, body: str) -> None:
        self.status = status
        self.body = body
        super().__init__(f"webex send {status}: {body[:200]}")


class WebexRateLimited(BotAdapterError):
    def __init__(self, retry_after_seconds: int) -> None:
        self.retry_after_seconds = retry_after_seconds
        super().__init__(f"webex 429, retry in {retry_after_seconds}s")
