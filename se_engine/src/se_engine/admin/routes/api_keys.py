"""Cross-engine /v1 API-key management (P8-12) — Identity → API Keys.

Extends the MCP token plane (routes/tokens.py + se_engine.mcp.mint) with the
/v1 key model: every key carries a human ``name``, an owning portfolio
``engine`` tag (closed set — the canonical ten in ``se_engine.engines``), and
``api:read`` / ``api:write`` scopes. RBAC is per-PRINCIPAL, reusing
``app.roles``/``app.permissions`` verbatim: a key acts AS an ``app.users`` row,
so the portal can mint keys either for an existing (human) user or for a
per-engine SERVICE ACCOUNT it provisions on the fly
(``svc-<engine>@se-engine.internal``) with exactly the roles assigned here.
Default deny: a service account with no roles can call /v1 but reach nothing.

Role edits through this screen are restricted to service accounts — a key
bound to a human user shares that user's chat permissions, and humans are
managed in Identity → Users (guard, not convenience).

Every mutation writes exactly one ``audit.events`` row; list responses NEVER
include ``token_hash`` or the raw key (shown once at mint, tokens.py-style).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from se_engine.engines import ENGINE_TENANTS, is_engine_slug
from se_engine.mcp.mint import UnknownUserError, mint_api_token_row

from ..downstream import DownstreamError
from ..route_helpers import actor_email, request_id as get_request_id, write_audit

router = APIRouter(prefix="/api")

_READ_SCOPE = "api:read"
_WRITE_SCOPE = "api:write"
# api:side-effects gates the two actions that create real Webex rooms / messages
# (escalate_tac_case, create_case_space) — an admin grants it deliberately, on
# top of api:write + the table role. Off unless explicitly selected.
_SIDE_EFFECT_SCOPE = "api:side-effects"
_ALLOWED_SCOPES = {_READ_SCOPE, _WRITE_SCOPE, _SIDE_EFFECT_SCOPE}
_SVC_DOMAIN = "se-engine.internal"


class CreateApiKeyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    engine: str = Field(min_length=1)
    # Principal: an existing user's email, OR service_account=True to mint the
    # key for the engine's provisioned service account.
    webex_email: str | None = None
    service_account: bool = False
    roles: list[str] = Field(default_factory=list)
    scopes: list[str] | None = None  # default: ["api:read"]
    expires_days: int | None = None


class SetKeyRolesBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    roles: list[str]


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _svc_email(engine: str) -> str:
    return f"svc-{engine}@{_SVC_DOMAIN}"


def _is_service_email(email: str) -> bool:
    return email.startswith("svc-") and email.endswith(f"@{_SVC_DOMAIN}")


def _validation(message: str) -> HTTPException:
    return HTTPException(
        status_code=400, detail={"code": "validation", "message": message}
    )


def _validate_scopes(scopes: list[str] | None) -> list[str]:
    if not scopes:
        return [_READ_SCOPE]
    bad = [s for s in scopes if s not in _ALLOWED_SCOPES]
    if bad:
        raise _validation(
            f"scopes must be a subset of {sorted(_ALLOWED_SCOPES)}; invalid: {bad}"
        )
    return sorted(set(scopes))


async def _validate_roles(db: Any, roles: list[str]) -> None:
    for role in roles:
        exists = (
            await db.execute(
                text("SELECT 1 FROM app.roles WHERE name = :r"), {"r": role}
            )
        ).scalar_one_or_none()
        if exists is None:
            raise _validation(f"unknown role: {role!r} — create it in Identity first")


async def _flush_authz(request: Request, email: str) -> None:
    """Bust the worker's 5-min authz cache so role changes bind immediately.
    Best-effort: a downstream failure must not undo a committed mint/edit —
    the cache TTL self-heals within 5 minutes."""
    try:
        await request.app.state.downstream.worker_flush_authz(
            email=email,
            all_users=False,
            request_id=get_request_id(request),
            actor_email=actor_email(request),
        )
    except DownstreamError:
        pass


@router.get("/api-keys")
async def list_api_keys(request: Request) -> JSONResponse:
    """Every key with its principal's roles. Explicit column list —
    ``token_hash`` is DELIBERATELY never selected."""
    factory = request.app.state.session_factory
    async with factory() as db:
        rows = (
            await db.execute(
                text(
                    """
                    SELECT t.id, t.name, t.engine, t.webex_email, t.scopes,
                           t.created_at, t.expires_at, t.last_used_at,
                           u.active AS user_active,
                           COALESCE(
                               ARRAY_AGG(ur.role_name ORDER BY ur.role_name)
                               FILTER (WHERE ur.role_name IS NOT NULL),
                               '{}'
                           ) AS roles
                    FROM app.api_tokens t
                    JOIN app.users u ON u.webex_email = t.webex_email
                    LEFT JOIN app.user_roles ur ON ur.user_id = u.id
                    GROUP BY t.id, t.name, t.engine, t.webex_email, t.scopes,
                             t.created_at, t.expires_at, t.last_used_at, u.active
                    ORDER BY t.created_at DESC, t.id DESC
                    """
                )
            )
        ).mappings().all()

    items: list[dict[str, Any]] = [
        {
            "id": r["id"],
            "name": r["name"],
            "engine": r["engine"],
            "webex_email": r["webex_email"],
            "service_account": _is_service_email(r["webex_email"]),
            "scopes": list(r["scopes"] or []),
            "roles": list(r["roles"] or []),
            "user_active": r["user_active"],
            "created_at": _iso(r["created_at"]),
            "expires_at": _iso(r["expires_at"]),
            "last_used_at": _iso(r["last_used_at"]),
        }
        for r in rows
    ]
    return JSONResponse({"keys": items, "engines": ENGINE_TENANTS})


@router.post("/api-keys", status_code=201)
async def create_api_key(body: CreateApiKeyBody, request: Request) -> JSONResponse:
    if not is_engine_slug(body.engine):
        raise _validation(
            f"engine must be one of the canonical portfolio tenant slugs: "
            f"{sorted(ENGINE_TENANTS)}"
        )
    if body.expires_days is not None and body.expires_days < 1:
        raise _validation("expires_days must be >= 1")
    if not body.service_account and not body.webex_email:
        raise _validation("provide webex_email or set service_account=true")
    if body.service_account and body.webex_email:
        raise _validation("webex_email and service_account are mutually exclusive")
    # A key bound to a HUMAN shares that person's platform-wide permissions —
    # granting roles here would silently widen their chat/portal access far
    # beyond the key (and revoking the key would NOT undo it). Roles for human
    # principals are managed in Identity → Users; only service accounts get
    # their roles set through this screen (mirrors the PUT /roles guard).
    if not body.service_account and body.roles:
        raise _validation(
            "roles cannot be assigned to a human-bound key here — the key "
            "shares that user's existing permissions; manage human roles in "
            "Identity → Users, or use a service account"
        )
    scopes = _validate_scopes(body.scopes)
    expires_at = (
        datetime.now(timezone.utc) + timedelta(days=body.expires_days)
        if body.expires_days is not None
        else None
    )

    factory = request.app.state.session_factory
    try:
        async with factory() as db:
            await _validate_roles(db, body.roles)

            if body.service_account:
                email = _svc_email(body.engine)
                # Provision (or reactivate) the engine's service-account user.
                # ON CONFLICT keeps an existing account's identity; the key acts
                # as this principal, so its access = the roles assigned below.
                await db.execute(
                    text(
                        """
                        INSERT INTO app.users (webex_email, display_name, active)
                        VALUES (:email, :display_name, true)
                        ON CONFLICT (webex_email)
                        DO UPDATE SET active = true
                        """
                    ),
                    {
                        "email": email,
                        "display_name": (
                            f"API service account — "
                            f"{ENGINE_TENANTS.get(body.engine, body.engine)}"
                        ),
                    },
                )
            else:
                email = body.webex_email or ""

            for role in body.roles:
                await db.execute(
                    text(
                        """
                        INSERT INTO app.user_roles (user_id, role_name)
                        SELECT u.id, :r FROM app.users u
                        WHERE u.webex_email = :email
                        ON CONFLICT DO NOTHING
                        """
                    ),
                    {"r": role, "email": email},
                )

            minted = await mint_api_token_row(
                db,
                webex_email=email,
                scopes=scopes,
                expires_at=expires_at,
                name=body.name,
                engine=body.engine,
            )
            await db.commit()
    except UnknownUserError:
        await write_audit(
            request,
            action="mint_api_key",
            result="error",
            resource=f"user:{body.webex_email}",
            payload={"name": body.name, "engine": body.engine, "scopes": scopes},
            error="unknown user",
        )
        raise HTTPException(
            status_code=404,
            detail={
                "code": "not_found",
                "message": f"unknown user {body.webex_email!r} — keys can only "
                "act as existing users (or use a service account)",
            },
        )

    if body.roles:
        await _flush_authz(request, email)

    # Audit records metadata only — NEVER the raw key or its hash.
    await write_audit(
        request,
        action="mint_api_key",
        result="ok",
        resource=f"apikey:{minted.id}",
        payload={
            "key_id": minted.id,
            "name": body.name,
            "engine": body.engine,
            "acts_as": email,
            "service_account": body.service_account,
            "roles": body.roles,
            "scopes": scopes,
            "expires_at": _iso(minted.expires_at),
        },
    )
    return JSONResponse(
        {
            "id": minted.id,
            "key": minted.raw,  # shown ONCE; only the hash is stored
            "name": body.name,
            "engine": body.engine,
            "webex_email": email,
            "service_account": body.service_account,
            "roles": body.roles,
            "scopes": scopes,
            "expires_at": _iso(minted.expires_at),
            "created_at": _iso(minted.created_at),
        },
        status_code=201,
    )


@router.put("/api-keys/{key_id}/roles")
async def set_api_key_roles(
    key_id: int, body: SetKeyRolesBody, request: Request
) -> JSONResponse:
    """REPLACE the bound service account's role set. Guarded to service
    accounts: a key bound to a human shares that human's chat permissions —
    edit those in Identity → Users, deliberately not here."""
    factory = request.app.state.session_factory
    async with factory() as db:
        row = (
            await db.execute(
                text("SELECT webex_email FROM app.api_tokens WHERE id = :id"),
                {"id": key_id},
            )
        ).first()
        if row is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": f"key {key_id}"},
            )
        email = row[0]
        if not _is_service_email(email):
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "conflict",
                    "message": "this key acts as a human user — manage their "
                    "roles in Identity → Users",
                },
            )
        await _validate_roles(db, body.roles)
        await db.execute(
            text(
                "DELETE FROM app.user_roles WHERE user_id = "
                "(SELECT id FROM app.users WHERE webex_email = :email)"
            ),
            {"email": email},
        )
        for role in body.roles:
            await db.execute(
                text(
                    """
                    INSERT INTO app.user_roles (user_id, role_name)
                    SELECT u.id, :r FROM app.users u WHERE u.webex_email = :email
                    ON CONFLICT DO NOTHING
                    """
                ),
                {"r": role, "email": email},
            )
        await db.commit()

    await _flush_authz(request, email)
    await write_audit(
        request,
        action="api_key_roles_set",
        result="ok",
        resource=f"apikey:{key_id}",
        payload={"acts_as": email, "roles": body.roles},
    )
    return JSONResponse({"id": key_id, "webex_email": email, "roles": body.roles})


@router.delete("/api-keys/{key_id}")
async def revoke_api_key(key_id: int, request: Request) -> JSONResponse:
    """Revoke (delete) the key. The bound principal and its roles are KEPT —
    other keys may act as the same service account; deactivate the user in
    Identity → Users to kill every key at once."""
    factory = request.app.state.session_factory
    async with factory() as db:
        result = await db.execute(
            text("DELETE FROM app.api_tokens WHERE id = :id RETURNING webex_email, name"),
            {"id": key_id},
        )
        row = result.first()
        if row is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": f"key {key_id}"},
            )
        await db.commit()

    await write_audit(
        request,
        action="revoke_api_key",
        result="ok",
        resource=f"apikey:{key_id}",
        payload={"key_id": key_id, "acts_as": row[0], "name": row[1]},
    )
    return JSONResponse({"id": key_id, "revoked": True})
