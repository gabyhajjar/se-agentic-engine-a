"""MCP API-token management (mint / list / revoke) for the admin portal.

``app_admin`` ISSUES R5 static bearer tokens (``app.api_tokens`` — table from
migration 006, admin grant from 007): the RAW token is generated + returned ONCE
by :func:`se_engine.mcp.mint.mint_api_token_row`; only its
``sha256(pepper || raw)`` hash is stored, and the read-only ``mcp-gateway``
(``app_mcp``) RESOLVES it. These routes NEVER expose the hash or the raw token
(except the single one-time mint response).

Tokens can only be assigned to an EXISTING ``app.users`` row; the mint core
rejects an unknown email with :class:`UnknownUserError`, mapped here to 404.
Every mutation (mint, revoke) writes exactly one ``audit.events`` row.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from se_engine.mcp.mint import (
    DEFAULT_SCOPE,
    UnknownUserError,
    mint_api_token_row,
)

from ..route_helpers import write_audit

router = APIRouter(prefix="/api")


class CreateTokenBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    webex_email: str = Field(min_length=1)
    scopes: list[str] | None = None
    expires_days: int | None = None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


@router.post("/tokens", status_code=201)
async def create_token(body: CreateTokenBody, request: Request) -> JSONResponse:
    if body.expires_days is not None and body.expires_days < 1:
        raise HTTPException(
            status_code=400,
            detail={"code": "validation", "message": "expires_days must be >= 1"},
        )

    scopes = body.scopes or [DEFAULT_SCOPE]
    expires_at = (
        datetime.now(timezone.utc) + timedelta(days=body.expires_days)
        if body.expires_days is not None
        else None
    )

    factory = request.app.state.session_factory
    try:
        async with factory() as db:
            minted = await mint_api_token_row(
                db,
                webex_email=body.webex_email,
                scopes=scopes,
                expires_at=expires_at,
            )
            await db.commit()
    except UnknownUserError:
        await write_audit(
            request,
            action="mint_api_token",
            result="error",
            resource=f"user:{body.webex_email}",
            payload={"scopes": scopes},
            error="unknown user",
        )
        raise HTTPException(
            status_code=404,
            detail={
                "code": "not_found",
                "message": f"unknown user {body.webex_email!r} — "
                "assign tokens only to existing users",
            },
        )

    # Audit records metadata only — NEVER the raw token or its hash.
    await write_audit(
        request,
        action="mint_api_token",
        result="ok",
        resource=f"user:{minted.webex_email}",
        payload={
            "token_id": minted.id,
            "scopes": minted.scopes,
            "expires_at": _iso(minted.expires_at),
        },
    )
    return JSONResponse(
        {
            "id": minted.id,
            "token": minted.raw,  # shown ONCE; only the hash is stored
            "webex_email": minted.webex_email,
            "scopes": minted.scopes,
            "expires_at": _iso(minted.expires_at),
            "created_at": _iso(minted.created_at),
        },
        status_code=201,
    )


@router.get("/tokens")
async def list_tokens(request: Request) -> JSONResponse:
    # Explicit column list — token_hash is DELIBERATELY never selected, and rows
    # are projected field-by-field so the hash can never leak into the response.
    factory = request.app.state.session_factory
    async with factory() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT id, webex_email, scopes, created_at, expires_at, "
                    "last_used_at FROM app.api_tokens "
                    "ORDER BY created_at DESC, id DESC"
                )
            )
        ).mappings().all()

    items: list[dict[str, Any]] = [
        {
            "id": r["id"],
            "webex_email": r["webex_email"],
            "scopes": list(r["scopes"] or []),
            "created_at": _iso(r["created_at"]),
            "expires_at": _iso(r["expires_at"]),
            "last_used_at": _iso(r["last_used_at"]),
        }
        for r in rows
    ]
    return JSONResponse(items)


@router.delete("/tokens/{token_id}")
async def revoke_token(token_id: int, request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        result = await db.execute(
            text(
                "DELETE FROM app.api_tokens WHERE id = :id RETURNING webex_email"
            ),
            {"id": token_id},
        )
        row = result.first()
        if row is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": f"token {token_id}"},
            )
        await db.commit()
        webex_email = row[0]

    await write_audit(
        request,
        action="revoke_api_token",
        result="ok",
        resource=f"user:{webex_email}",
        payload={"token_id": token_id},
    )
    return JSONResponse({"id": token_id, "revoked": True})
