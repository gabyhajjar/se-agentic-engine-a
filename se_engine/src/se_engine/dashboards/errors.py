"""Internal errors mapped to HTTP responses."""

from __future__ import annotations


class DashboardServiceError(Exception):
    """Base."""


class NotFound(DashboardServiceError):
    pass


class Expired(DashboardServiceError):
    pass


class BadToken(DashboardServiceError):
    pass


class RenderError(DashboardServiceError):
    pass
