"""Errors from secure_query — see architecture/05-secure-query.md."""

from __future__ import annotations


class SecureQueryError(Exception):
    """Base."""


class IdentifierError(SecureQueryError):
    """Unknown / not-live table or unknown column."""


class InputError(SecureQueryError):
    """Validated input violates a closed-set rule (operator, MAX_LIMIT, etc.)."""


class CoercionError(SecureQueryError):
    """Value cannot be coerced to the column's registered sql_type."""


class PermissionDenied(SecureQueryError):
    """Surfaced via the action dispatcher; included here for parity with the doc."""
