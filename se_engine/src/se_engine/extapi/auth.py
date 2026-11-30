"""Bearer-key authentication for the /v1 gateway (R5 static hashed keys).

Same plane as ``se_engine.mcp.auth`` — one parameterized SELECT against
``app.api_tokens`` JOIN ``app.users`` — but resolving the /v1 key METADATA too
(``name`` / ``engine``, migration 019) so ``GET /v1/whoami`` can introspect the
key without a second query. Hashing is IMPORTED from ``se_engine.mcp.auth``
(one token store, one pepper, one hash function — never re-implemented).

This is one of the two modules in ``se_engine.extapi`` that build SQL (the
other is ``taxonomies.py``); both are ``app.*``-only (never ``data.*``) and are
allow-listed by path in ``ops/ci/check-import-boundaries.sh`` alongside
``mcp/auth.py``.

The gateway deliberately does NOT update ``last_used_at`` (MCP parity — a write
per request on the auth hot path; revisit as an explicit feature).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

# Re-exported so callers (routes, tests) import the whole auth surface from here.
from se_engine import telemetry
from se_engine.mcp.auth import TokenAuthError, hash_token  # noqa: F401

# One parameterized statement, app.* only (never data.*). The JOIN + active
# filter means a key for a missing/deactivated user resolves to nothing → 401.
_RESOLVE_SQL = text(
    """
    SELECT u.webex_email AS webex_email,
           u.id          AS actor_user_id,
           t.scopes      AS scopes,
           t.expires_at  AS expires_at,
           t.name        AS name,
           t.engine      AS engine,
           t.id          AS key_id
    FROM app.api_tokens t
    JOIN app.users u ON u.webex_email = t.webex_email
    WHERE t.token_hash = :token_hash
      AND u.active = true
    """
)


@dataclass(frozen=True)
class ResolvedKey:
    """A /v1 bearer key resolved to its already-provisioned principal."""

    key_id: int
    webex_email: str
    actor_user_id: int
    scopes: list[str] = field(default_factory=list)
    name: str | None = None
    engine: str | None = None
    token_hash: str = ""  # rate-limit bucket id; NEVER the raw secret

    def has_scope(self, scope: str) -> bool:
        # An empty required scope means "no surface gate" (authz still decides).
        return not scope or scope in self.scopes


def _is_expired(expires_at: datetime | None, *, now: datetime | None = None) -> bool:
    if expires_at is None:
        return False
    ref = now or datetime.now(timezone.utc)
    if expires_at.tzinfo is None:  # DB returns tz-aware, but be defensive
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at <= ref


async def resolve_key(
    session_factory: async_sessionmaker,
    pepper: str,
    raw_token: str,
) -> ResolvedKey:
    """Resolve a raw bearer to a :class:`ResolvedKey` or raise
    :class:`TokenAuthError` (401) if unknown/expired/for an inactive user.

    Scope enforcement is NOT done here — the caller compares ``scopes`` against
    the verb-appropriate surface gate to return 401 vs 403 distinctly."""
    if not raw_token:
        raise TokenAuthError("missing bearer token", status=401)

    token_hash = hash_token(pepper, raw_token)
    async with session_factory() as db:
        row = (await db.execute(_RESOLVE_SQL, {"token_hash": token_hash})).first()

    if row is None:
        raise TokenAuthError("unknown token", status=401)
    if _is_expired(row.expires_at):
        raise TokenAuthError("expired token", status=401)

    # Who is calling, on the /v1 request's server span: the key's NAME and
    # owning engine (never its hash) and the principal it acts as.
    telemetry.set_attrs(
        telemetry.current_span(),
        se__api__key_id=int(row.key_id),
        se__api__key_name=row.name,
        se__api__engine=row.engine,
        enduser__id=row.webex_email,
    )
    return ResolvedKey(
        key_id=int(row.key_id),
        webex_email=row.webex_email,
        actor_user_id=int(row.actor_user_id),
        scopes=list(row.scopes or []),
        name=row.name,
        engine=row.engine,
        token_hash=token_hash,
    )


__all__ = ["ResolvedKey", "TokenAuthError", "hash_token", "resolve_key"]
