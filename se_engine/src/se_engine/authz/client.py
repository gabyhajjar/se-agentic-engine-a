"""Re-check authorization at writeback time. No cache — we expect low volume.

Same permission logic as ``Authz`` but deliberately *uncached*: ``sync-writeback``
re-checks every deferred write fresh, so a permission revoked between the
originating action and the writeback is honoured immediately (a 5-min cache
would not be). Shares the one ``Permission`` definition with ``authz.module``.
"""

from __future__ import annotations

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from se_engine.authz.module import Permission

log = structlog.get_logger(__name__)


class AuthzClient:
    def __init__(self, session_factory: async_sessionmaker) -> None:
        self.factory = session_factory

    async def permissions_for(self, email: str) -> list[Permission]:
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
        return [Permission(action=r.action, resource_pattern=r.resource_pattern) for r in rows]

    async def allows(self, email: str, verb: str, resource: str) -> bool:
        for p in await self.permissions_for(email):
            if p.matches(verb, resource):
                return True
        return False
