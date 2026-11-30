"""Mint (ISSUE) R5 static bearer tokens for the MCP surface.

Companion to :mod:`se_engine.mcp.auth` (which RESOLVES a bearer): this module
ISSUES one. It is the ONLY writer of ``app.api_tokens`` — a single parameterized
INSERT of the peppered hash (``sha256(pepper || raw)`` via
:func:`auth.hash_token`) plus the target ``webex_email`` / ``scopes`` /
``expires_at``. The *raw* token is returned to the caller and shown exactly ONCE;
only its hash is ever stored, so a lost token is unrecoverable (mint a new one).

Like ``mcp/auth.py`` this builds ONE ``app.*`` statement (never ``data.*``); it
therefore belongs on the rule-(2) allow-list of
``ops/ci/check-import-boundaries.sh`` right next to ``mcp/auth.py`` (see the P6
boundary report). It touches no ``data.*`` table and emits no ``data.*`` SQL.

Callers:
  * ``se_engine.admin.routes.tokens`` — ``POST /api/tokens`` (app_admin session).
  * ``python -m se_engine.mcp.mint``   — the ops CLI (``ops/mint-mcp-token``),
    which opens its OWN app_admin session from the process env DSN.

Assign-to-known-users: a token can only name an EXISTING ``app.users`` row. Mint
rejects an unknown ``webex_email`` up front with :class:`UnknownUserError` rather
than leaning on the FK violation, so callers can surface a clean 404.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import secrets
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from .auth import hash_token
from .config import Settings

# Default surface scope stamped on a minted token when the caller supplies none.
# Sourced from the SAME setting the gateway checks at resolve time
# (``MCP_REQUIRED_SCOPE``) so the two never drift — a token minted with the
# default always clears the surface gate. (Read off the class, not an instance, so
# this does NOT require ``POSTGRES_DSN`` at import time.)
DEFAULT_SCOPE: str = Settings.model_fields["MCP_REQUIRED_SCOPE"].default

# Peppering secret env var the ISSUING process (the ``admin`` container / ops CLI)
# exposes. Mirrors ``mcp.config.Settings.MCP_TOKEN_PEPPER`` and is the SAME value
# the gateway resolves with, so a minted token round-trips through resolve.
_PEPPER_ENV = "MCP_TOKEN_PEPPER"

# DSN env names the issuing process exposes, in priority order. ``app_admin`` holds
# the INSERT grant on ``app.api_tokens`` (migrations 006/007), so its DSN is
# preferred; a plain ``POSTGRES_DSN`` is a fallback for generic contexts.
_DSN_ENVS = ("POSTGRES_DSN_APP_ADMIN", "POSTGRES_DSN")


class MintError(Exception):
    """Base for mint-time rejections surfaced to a human/API caller."""


class UnknownUserError(MintError):
    """``webex_email`` names no ``app.users`` row (assign-to-known-users). The
    string form is the offending email."""


@dataclass(frozen=True)
class MintedToken:
    """The result of a successful mint. ``raw`` is shown ONCE and never persisted
    (only its hash is stored); everything else mirrors the stored row so callers
    can render a response / print metadata without re-reading the table."""

    id: int
    raw: str
    webex_email: str
    scopes: list[str]
    expires_at: datetime | None
    created_at: datetime
    # /v1 key metadata (migration 019). None for plain MCP tokens.
    name: str | None = None
    engine: str | None = None


def _pepper() -> str:
    """The peppering secret from the issuing process env (``MCP_TOKEN_PEPPER``).

    Same value :class:`mcp.config.Settings` exposes and
    :func:`mcp.auth.resolve_token` hashes with. An empty pepper still hashes
    (sha256 of the raw token) but is discouraged in prod."""
    return os.environ.get(_PEPPER_ENV, "")


async def mint_api_token_row(
    session: AsyncSession,
    *,
    webex_email: str,
    scopes: list[str],
    expires_at: datetime | None,
    name: str | None = None,
    engine: str | None = None,
) -> MintedToken:
    """Issue one bearer token for ``webex_email`` and return the full
    :class:`MintedToken` (raw + stored metadata) in a single round trip.

    Generates a 256-bit URL-safe secret, stores only ``sha256(pepper || raw)``
    (:func:`auth.hash_token`), and INSERTs it against the CALLER'S session — the
    caller owns the commit (matching the admin-route convention). Raises
    :class:`UnknownUserError` if ``webex_email`` names no ``app.users`` row.

    ``name``/``engine`` are the /v1 key metadata columns (migration 019): a
    human label for the key and the owning portfolio tenant slug. Plain MCP
    tokens leave both None."""
    # Assign-to-known-users: reject an unknown email cleanly, before the FK fires.
    exists = (
        await session.execute(
            text("SELECT 1 FROM app.users WHERE webex_email = :email"),
            {"email": webex_email},
        )
    ).scalar_one_or_none()
    if exists is None:
        raise UnknownUserError(webex_email)

    raw = secrets.token_urlsafe(32)
    token_hash = hash_token(_pepper(), raw)
    scope_list = list(scopes)

    row = (
        await session.execute(
            text(
                """
                INSERT INTO app.api_tokens
                    (token_hash, webex_email, scopes, expires_at, name, engine)
                VALUES
                    (:token_hash, :webex_email, :scopes, :expires_at, :name, :engine)
                RETURNING id, created_at, expires_at
                """
            ),
            {
                "token_hash": token_hash,
                "webex_email": webex_email,
                "scopes": scope_list,
                "expires_at": expires_at,
                "name": name,
                "engine": engine,
            },
        )
    ).mappings().one()

    return MintedToken(
        id=int(row["id"]),
        raw=raw,
        webex_email=webex_email,
        scopes=scope_list,
        expires_at=row["expires_at"],
        created_at=row["created_at"],
        name=name,
        engine=engine,
    )


async def mint_api_token(
    session: AsyncSession,
    *,
    webex_email: str,
    scopes: list[str],
    expires_at: datetime | None,
) -> str:
    """Mint core (public API): issue a token and return ONLY the RAW token string
    (the caller shows it once; only the hash is stored). Thin wrapper over
    :func:`mint_api_token_row` for callers that just need the secret."""
    minted = await mint_api_token_row(
        session, webex_email=webex_email, scopes=scopes, expires_at=expires_at
    )
    return minted.raw


# ── CLI: ``python -m se_engine.mcp.mint`` ─────────────────────────────────────


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m se_engine.mcp.mint",
        description=(
            "Mint an MCP API bearer token for an existing user. The raw token is "
            "printed ONCE and never stored — save it now."
        ),
    )
    p.add_argument("--email", required=True, help="target app.users.webex_email")
    p.add_argument(
        "--scope",
        action="append",
        dest="scopes",
        metavar="SCOPE",
        help=f"surface scope (repeatable; default: {DEFAULT_SCOPE})",
    )
    p.add_argument(
        "--days",
        type=int,
        default=None,
        metavar="N",
        help="expire the token N days from now (default: no expiry)",
    )
    p.add_argument(
        "--name",
        default=None,
        help="human label for the key (/v1 keys; shown in the portal)",
    )
    p.add_argument(
        "--engine",
        default=None,
        help="owning portfolio tenant slug (/v1 keys; e.g. 3-cx-tac-governance)",
    )
    return p


def _dsn() -> str:
    for name in _DSN_ENVS:
        value = os.environ.get(name)
        if value:
            return value
    raise SystemExit(
        f"error: no database DSN in env (looked for {', '.join(_DSN_ENVS)})"
    )


async def _run(
    email: str,
    scopes: list[str],
    days: int | None,
    name: str | None = None,
    engine_tag: str | None = None,
) -> MintedToken:
    expires_at = (
        datetime.now(timezone.utc) + timedelta(days=days) if days is not None else None
    )
    engine = create_async_engine(_dsn())
    try:
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as session:
            minted = await mint_api_token_row(
                session,
                webex_email=email,
                scopes=scopes,
                expires_at=expires_at,
                name=name,
                engine=engine_tag,
            )
            await session.commit()
            return minted
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.days is not None and args.days < 1:
        print("error: --days must be a positive integer", file=sys.stderr)
        return 2
    scopes = args.scopes or [DEFAULT_SCOPE]

    try:
        minted = asyncio.run(
            _run(args.email, scopes, args.days, args.name, args.engine)
        )
    except UnknownUserError as exc:
        print(
            f"error: unknown user {exc} — assign tokens only to existing "
            "app.users rows",
            file=sys.stderr,
        )
        return 1

    expiry = minted.expires_at.isoformat() if minted.expires_at else "never"
    bar = "=" * 72
    print(bar)
    print("  MCP API TOKEN — store this now, it will NOT be shown again:")
    print(bar)
    print(f"  token       : {minted.raw}")
    print(f"  id          : {minted.id}")
    print(f"  webex_email : {minted.webex_email}")
    print(f"  scopes      : {','.join(minted.scopes)}")
    print(f"  expires_at  : {expiry}")
    print(f"  created_at  : {minted.created_at.isoformat()}")
    print(bar)
    return 0


__all__ = [
    "DEFAULT_SCOPE",
    "MintError",
    "MintedToken",
    "UnknownUserError",
    "mint_api_token",
    "mint_api_token_row",
]


if __name__ == "__main__":
    raise SystemExit(main())
