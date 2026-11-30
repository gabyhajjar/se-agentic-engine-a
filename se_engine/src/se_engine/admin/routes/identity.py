"""Users, roles, permissions, role assignment, authz flush.

Reads/writes app.{users,user_roles,roles,permissions} via app_admin role.
The "effective permissions" endpoint resolves each user's roles to a
permission list (the union of their roles' permissions).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from ..downstream import DownstreamError
from ..route_helpers import request_id as get_request_id, write_audit
from ..schemas import (
    CreatePermissionBody,
    CreateRoleBody,
    PatchUserBody,
)

router = APIRouter(prefix="/api")


# ────────── users ──────────


@router.get("/users")
async def list_users(request: Request) -> JSONResponse:
    active = request.query_params.get("active")
    email_like = request.query_params.get("email~")

    where: list[str] = []
    params: dict[str, Any] = {}
    if active in ("true", "false"):
        where.append("u.active = :active")
        params["active"] = (active == "true")
    if email_like:
        where.append("u.webex_email ILIKE :em")
        params["em"] = f"%{email_like}%"

    where_clause = f"WHERE {' AND '.join(where)}" if where else ""
    sql = f"""
        SELECT u.id, u.webex_email, u.webex_person_id, u.display_name, u.active,
               COALESCE(
                 array_agg(ur.role_name) FILTER (WHERE ur.role_name IS NOT NULL),
                 ARRAY[]::text[]
               ) AS roles
          FROM app.users u
          LEFT JOIN app.user_roles ur ON ur.user_id = u.id
          {where_clause}
         GROUP BY u.id, u.webex_email, u.webex_person_id, u.display_name, u.active
         ORDER BY u.webex_email
    """
    factory = request.app.state.session_factory
    async with factory() as db:
        rows = (await db.execute(text(sql), params)).mappings().all()
    return JSONResponse({"users": [dict(r) for r in rows]})


@router.patch("/users/{email}")
async def patch_user(email: str, body: PatchUserBody, request: Request) -> JSONResponse:
    sets: list[str] = []
    params: dict[str, Any] = {"em": email}
    if body.active is not None:
        sets.append("active = :active")
        params["active"] = body.active
    if body.display_name is not None:
        sets.append("display_name = :dn")
        params["dn"] = body.display_name
    if not sets:
        raise HTTPException(
            status_code=400,
            detail={"code": "validation", "message": "no fields to update"},
        )

    factory = request.app.state.session_factory
    async with factory() as db:
        result = await db.execute(
            text(
                f"UPDATE app.users SET {', '.join(sets)} "
                "WHERE webex_email = :em RETURNING id"
            ),
            params,
        )
        if result.first() is None:
            raise HTTPException(
                status_code=404, detail={"code": "not_found", "message": email}
            )
        await db.commit()

    await write_audit(
        request, action="update_user", result="ok",
        resource=f"user:{email}",
        payload={k: getattr(body, k) for k in ("active", "display_name")
                 if getattr(body, k) is not None},
    )
    return JSONResponse({"webex_email": email, **{k: getattr(body, k) for k in ("active", "display_name") if getattr(body, k) is not None}})


@router.get("/users/{email}/effective-permissions")
async def effective_permissions(email: str, request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        rows = (
            await db.execute(
                text(
                    """
                    SELECT DISTINCT p.action, p.resource_pattern, r.name AS role_name
                      FROM app.users u
                      JOIN app.user_roles ur ON ur.user_id = u.id
                      JOIN app.roles r ON r.name = ur.role_name
                      JOIN app.permissions p ON p.role_name = r.name
                     WHERE u.webex_email = :em
                     ORDER BY p.resource_pattern, p.action
                    """
                ),
                {"em": email},
            )
        ).mappings().all()

    return JSONResponse({
        "email": email,
        "permissions": [dict(r) for r in rows],
    })


@router.post("/users/{email}/roles/{role_name}")
async def assign_role(email: str, role_name: str, request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        user_id = (
            await db.execute(
                text("SELECT id FROM app.users WHERE webex_email = :em"),
                {"em": email},
            )
        ).scalar_one_or_none()
        if user_id is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": f"user {email}"},
            )
        role_exists = (
            await db.execute(
                text("SELECT 1 FROM app.roles WHERE name = :r"),
                {"r": role_name},
            )
        ).scalar_one_or_none()
        if role_exists is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": f"role {role_name}"},
            )
        await db.execute(
            text(
                "INSERT INTO app.user_roles (user_id, role_name) "
                "VALUES (:u, :r) ON CONFLICT DO NOTHING"
            ),
            {"u": user_id, "r": role_name},
        )
        await db.commit()

    await write_audit(
        request, action="assign_role", result="ok",
        resource=f"user:{email}",
        payload={"role": role_name},
    )
    return JSONResponse({"email": email, "role": role_name, "assigned": True})


@router.delete("/users/{email}/roles/{role_name}")
async def revoke_role(email: str, role_name: str, request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        result = await db.execute(
            text(
                """
                DELETE FROM app.user_roles
                 WHERE user_id = (SELECT id FROM app.users WHERE webex_email = :em)
                   AND role_name = :r
                """
            ),
            {"em": email, "r": role_name},
        )
        await db.commit()
        removed = result.rowcount or 0

    await write_audit(
        request, action="revoke_role", result="ok",
        resource=f"user:{email}",
        payload={"role": role_name, "removed_rows": removed},
    )
    return JSONResponse({"email": email, "role": role_name, "revoked": removed > 0})


# ────────── roles ──────────


@router.get("/roles")
async def list_roles(request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        rows = (
            await db.execute(text("SELECT name, description FROM app.roles ORDER BY name"))
        ).mappings().all()
    return JSONResponse({"roles": [dict(r) for r in rows]})


@router.post("/roles", status_code=201)
async def create_role(body: CreateRoleBody, request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        try:
            await db.execute(
                text("INSERT INTO app.roles (name, description) VALUES (:n, :d)"),
                {"n": body.name, "d": body.description},
            )
            await db.commit()
        except Exception:
            await db.rollback()
            raise HTTPException(
                status_code=409,
                detail={"code": "conflict",
                        "message": f"role {body.name!r} already exists"},
            )

    await write_audit(
        request, action="create_role", result="ok",
        resource=f"role:{body.name}",
    )
    return JSONResponse({"name": body.name, "description": body.description}, status_code=201)


@router.delete("/roles/{name}")
async def delete_role(name: str, request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        result = await db.execute(
            text("DELETE FROM app.roles WHERE name = :n RETURNING name"),
            {"n": name},
        )
        if result.first() is None:
            raise HTTPException(
                status_code=404, detail={"code": "not_found", "message": name}
            )
        await db.commit()

    await write_audit(
        request, action="delete_role", result="ok",
        resource=f"role:{name}",
    )
    return JSONResponse({"name": name, "deleted": True})


# ────────── permissions ──────────


@router.get("/permissions")
async def list_permissions(request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT id, role_name, action, resource_pattern FROM app.permissions "
                    "ORDER BY role_name, resource_pattern, action"
                )
            )
        ).mappings().all()
    return JSONResponse({"permissions": [dict(r) for r in rows]})


def _table_name_in_pattern(resource_pattern: str) -> str | None:
    """Return the table segment of a `table:<name>:...` pattern, or None if
    the pattern doesn't reference a concrete table name. Wildcarded names
    (containing `*` or `?`) return None — they're not validated against the
    registry because they intentionally span tables."""
    parts = resource_pattern.split(":")
    if len(parts) < 2 or parts[0] != "table":
        return None
    name = parts[1]
    if not name or "*" in name or "?" in name:
        return None
    return name


@router.post("/permissions", status_code=201)
async def create_permission(
    body: CreatePermissionBody, request: Request
) -> JSONResponse:
    # Verify the role exists for a friendlier error than the FK violation.
    factory = request.app.state.session_factory
    async with factory() as db:
        role_exists = (
            await db.execute(
                text("SELECT 1 FROM app.roles WHERE name = :n"),
                {"n": body.role_name},
            )
        ).scalar_one_or_none()
        if role_exists is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found",
                        "message": f"role {body.role_name!r}"},
            )

        # A concrete `table:<name>:...` pattern must point at a real table,
        # otherwise the permission row is dead weight — ai-engine builds
        # resources like `table:<name>:<verb>` only for registered tables.
        table_name = _table_name_in_pattern(body.resource_pattern)
        if table_name is not None:
            known = (
                await db.execute(
                    text("SELECT 1 FROM app.table_registry "
                         "WHERE internal_name = :n"),
                    {"n": table_name},
                )
            ).scalar_one_or_none()
            if known is None:
                await write_audit(
                    request, action="create_permission", result="error",
                    resource=f"role:{body.role_name}",
                    payload={"action": body.action,
                             "resource_pattern": body.resource_pattern},
                    error=f"unknown table {table_name!r}",
                )
                raise HTTPException(
                    status_code=400,
                    detail={"code": "validation",
                            "message": f"unknown table {table_name!r} — "
                                       "register it first or use table:*"},
                )

        try:
            result = await db.execute(
                text(
                    """
                    INSERT INTO app.permissions (role_name, action, resource_pattern)
                    VALUES (:r, :a, :rp)
                    RETURNING id
                    """
                ),
                {"r": body.role_name, "a": body.action, "rp": body.resource_pattern},
            )
            new_id = result.scalar_one()
            await db.commit()
        except Exception:
            await db.rollback()
            raise HTTPException(
                status_code=409,
                detail={"code": "conflict",
                        "message": "permission already exists for this role"},
            )

    await write_audit(
        request, action="create_permission", result="ok",
        resource=f"role:{body.role_name}",
        payload={"action": body.action, "resource_pattern": body.resource_pattern},
    )
    return JSONResponse(
        {"id": new_id, "role_name": body.role_name, "action": body.action,
         "resource_pattern": body.resource_pattern},
        status_code=201,
    )


@router.delete("/permissions/{id}")
async def delete_permission(id: int, request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        result = await db.execute(
            text("DELETE FROM app.permissions WHERE id = :id RETURNING role_name"),
            {"id": id},
        )
        row = result.first()
        if row is None:
            raise HTTPException(
                status_code=404, detail={"code": "not_found", "message": str(id)}
            )
        await db.commit()

    await write_audit(
        request, action="delete_permission", result="ok",
        resource=f"role:{row[0]}",
        payload={"permission_id": id},
    )
    return JSONResponse({"id": id, "deleted": True})


# ────────── authz cache flush (proxy to worker) ──────────


@router.post("/authz/flush")
async def flush_authz(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        body = {}
    email = body.get("email") if isinstance(body, dict) else None
    all_users = bool(body.get("all")) if isinstance(body, dict) else False

    if not email and not all_users:
        raise HTTPException(
            status_code=400,
            detail={"code": "validation", "message": "supply email or all=true"},
        )

    downstream = request.app.state.downstream
    try:
        result = await downstream.worker_flush_authz(
            email=email, all_users=all_users,
            request_id=get_request_id(request),
            actor_email=request.state.actor_email,
        )
    except DownstreamError as e:
        await write_audit(
            request, action="authz_flush", result="error",
            payload={"email": email, "all": all_users}, error=str(e),
        )
        raise

    await write_audit(
        request, action="authz_flush", result="ok",
        resource=f"authz:{email or '*all*'}",
        payload={"downstream_response": result},
    )
    return JSONResponse(result)
