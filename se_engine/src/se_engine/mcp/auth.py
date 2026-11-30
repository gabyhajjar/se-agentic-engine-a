"""Bearer-token authentication for the MCP gateway (R5 static hashed tokens).

This is the ONLY module in ``se_engine.mcp`` that builds SQL. It runs a single
parameterized ``SELECT`` against ``app.api_tokens`` (JOINed to ``app.users``) to
resolve a bearer into an already-provisioned principal — structurally the same as
``se_engine.authz`` reading ``app.users``/``app.permissions``. It touches NO
``data.*`` table and emits no ``data.*`` SQL, so it belongs on the rule-(2)
allow-list of ``ops/ci/check-import-boundaries.sh`` alongside ``authz/`` (see the
returned summary's boundary-report).

Flow (06-mcp-gateway.md § Auth, steps 1-5):

    Authorization: Bearer <raw>
      -> token_hash = sha256(pepper || raw)
      -> SELECT ... WHERE token_hash = :h AND users.active
      -> reject if missing / expired            (401)
      -> reject if scopes lack the surface gate (403, decided by the caller)
      -> ResolvedToken(webex_email, actor_user_id, scopes)

The gateway is ``app_mcp`` and deliberately does NOT update ``last_used_at`` (that
would be a write); it only reads.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from se_engine import telemetry

# One parameterized statement, app.* only (never data.*). The JOIN + active filter
# means a token for a missing/disabled user resolves to nothing → 401.
_RESOLVE_SQL = text(
    """
    SELECT u.webex_email AS webex_email,
           u.id          AS actor_user_id,
           t.scopes      AS scopes,
           t.expires_at  AS expires_at
    FROM app.api_tokens t
    JOIN app.users u ON u.webex_email = t.webex_email
    WHERE t.token_hash = :token_hash
      AND u.active = true
    """
)


class TokenAuthError(Exception):
    """Bearer could not be authenticated/authorized. ``status`` is the HTTP code
    the transport should return (401 unauthenticated, 403 insufficient scope)."""

    def __init__(self, message: str, status: int = 401) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class ResolvedToken:
    webex_email: str
    actor_user_id: int
    scopes: list[str] = field(default_factory=list)

    def has_scope(self, scope: str) -> bool:
        # An empty required scope means "no surface gate" (authz still decides).
        return not scope or scope in self.scopes


def hash_token(pepper: str, raw_token: str) -> str:
    """``sha256(pepper || raw_token)`` as lowercase hex. Deterministic; the stored
    ``app.api_tokens.token_hash`` is produced the same way at issuance time."""
    digest = hashlib.sha256()
    digest.update((pepper or "").encode("utf-8"))
    digest.update((raw_token or "").encode("utf-8"))
    return digest.hexdigest()


def _is_expired(expires_at: datetime | None, *, now: datetime | None = None) -> bool:
    if expires_at is None:
        return False
    ref = now or datetime.now(timezone.utc)
    if expires_at.tzinfo is None:  # DB returns tz-aware, but be defensive
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at <= ref


async def resolve_token(
    session_factory: async_sessionmaker,
    pepper: str,
    raw_token: str,
) -> ResolvedToken:
    """Resolve a raw bearer to a :class:`ResolvedToken` or raise
    :class:`TokenAuthError` (401) if unknown/expired/for an inactive user.

    Scope enforcement is NOT done here (the caller compares ``scopes`` against the
    required surface gate to return 401 vs 403 distinctly)."""
    if not raw_token:
        raise TokenAuthError("missing bearer token", status=401)

    token_hash = hash_token(pepper, raw_token)
    async with session_factory() as db:
        row = (await db.execute(_RESOLVE_SQL, {"token_hash": token_hash})).first()

    if row is None:
        raise TokenAuthError("unknown token", status=401)
    if _is_expired(row.expires_at):
        raise TokenAuthError("expired token", status=401)

    scopes = list(row.scopes or [])
    # The principal behind this MCP call, on the request's server span (the
    # token itself and its hash are never recorded).
    telemetry.set_attrs(
        telemetry.current_span(), enduser__id=row.webex_email, se__mcp__scopes=",".join(scopes)
    )
    return ResolvedToken(
        webex_email=row.webex_email,
        actor_user_id=int(row.actor_user_id),
        scopes=scopes,
    )


__all__ = ["ResolvedToken", "TokenAuthError", "hash_token", "resolve_token"]
