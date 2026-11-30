"""Authorization module: allows(email, verb, resource).

Permissions are an OR-set: a user has multiple roles, each role has multiple
(action, resource_pattern) rows. A request is allowed if ANY row matches both
the action verb and (via glob) the resource string.

Resource patterns use glob via `fnmatch.fnmatchcase`. Example matches:
- "table:projects:read"  ←  "table:projects:read"
- "table:*:read"         ←  "table:any_table:read"
- "table:projects:*"     ←  "table:projects:write"
- "dashboard:*:*"        ←  "dashboard:abc:read"
"""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase

import structlog
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from .cache import AuthzCache

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Permission:
    action: str
    resource_pattern: str

    def matches(self, verb: str, resource: str) -> bool:
        if self.action != verb and self.action != "admin":
            return False
        return fnmatchcase(resource, self.resource_pattern)


class Authz:
    def __init__(
        self,
        redis: Redis,
        session_factory: async_sessionmaker,
        cache_ttl_seconds: int = 300,
    ) -> None:
        self.factory = session_factory
        self.cache = AuthzCache(redis, ttl_seconds=cache_ttl_seconds)

    async def permissions_for(self, email: str) -> list[Permission]:
        cached = await self.cache.get(email)
        if cached is not None:
            return [Permission(**p) for p in cached]

        async with self.factory() as db:
            rows = (
                await db.execute(
                    text(
                        """
                        SELECT p.action, p.resource_pattern
                        FROM app.users u
                        JOIN app.user_roles ur ON ur.user_id = u.id
                        JOIN app.permissions p ON p.role_name = ur.role_name
                        WHERE u.webex_email = :email AND u.active = true
                        """
                    ),
                    {"email": email},
                )
            ).all()
        perms = [
            {"action": r.action, "resource_pattern": r.resource_pattern} for r in rows
        ]
        await self.cache.set(email, perms)
        return [Permission(**p) for p in perms]

    async def allows(self, email: str, verb: str, resource: str) -> bool:
        for p in await self.permissions_for(email):
            if p.matches(verb, resource):
                return True
        return False

    async def roles_for(self, email: str) -> list[str]:
        """The actor's role NAMES (P8-7 invariant 6: the search_knowledge
        action intersects these with a collection's accesslevel list at call
        time). Deliberately uncached — role and accesslevel edits must take
        effect on the next query, and knowledge searches are seconds-scale
        calls where one indexed lookup is noise. Fails CLOSED (no roles)."""
        try:
            async with self.factory() as db:
                rows = (
                    await db.execute(
                        text(
                            """
                            SELECT DISTINCT ur.role_name
                            FROM app.users u
                            JOIN app.user_roles ur ON ur.user_id = u.id
                            WHERE u.webex_email = :email AND u.active = true
                            """
                        ),
                        {"email": email},
                    )
                ).all()
            return sorted(r.role_name for r in rows)
        except Exception as e:
            log.warning("authz_roles_lookup_failed", email=email, error=str(e)[:160])
            return []

    async def has_any(self, email: str, specs: list[str]) -> bool:
        """`specs` is a list of `verb:resource` permission specs (e.g.
        `table:projects:write`). Used for prompt-level permission gating."""
        for spec in specs:
            parts = spec.split(":")
            # Convention: last segment is the verb, rest is the resource.
            if len(parts) < 2:
                continue
            verb = parts[-1]
            resource = ":".join(parts[:-1])
            if await self.allows(email, verb, resource):
                return True
        return False

    async def invalidate(self, email: str | None = None) -> None:
        await self.cache.invalidate(email)
