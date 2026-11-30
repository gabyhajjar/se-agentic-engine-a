"""Shared exception types and their LLM/HTTP visibility mapping.

P0 keeps the canonical definitions inside ``se_engine.secure_query.errors``
(moved verbatim) and re-exports them here so the documented top-level path in
02-shared-package.md (``se_engine.errors``) resolves to the *same* class
objects — no duplicate definitions, no drift. ``UnknownAction`` is owned by the
``actions`` registry and arrives in a later phase; it is intentionally not
defined here yet.
"""

from __future__ import annotations

from se_engine.secure_query.errors import (
    CoercionError,
    IdentifierError,
    InputError,
    PermissionDenied,
    SecureQueryError,
)

__all__ = [
    "SecureQueryError",
    "IdentifierError",
    "InputError",
    "CoercionError",
    "PermissionDenied",
]
