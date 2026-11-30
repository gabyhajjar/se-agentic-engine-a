"""User upsert: auto-register Webex users on first DM (MVP policy)."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass
class User:
    id: int
    webex_email: str
    webex_person_id: str | None
    display_name: str | None
    active: bool


async def upsert_user(
    session: AsyncSession,
    *,
    webex_email: str,
    webex_person_id: str | None,
    display_name: str | None = None,
) -> User:
    """Insert the user if missing; otherwise touch nothing. Returns the row."""
    stmt = text(
        """
        INSERT INTO app.users (webex_email, webex_person_id, display_name)
        VALUES (:email, :person_id, :display)
        ON CONFLICT (webex_email) DO UPDATE
          SET webex_person_id = COALESCE(EXCLUDED.webex_person_id, app.users.webex_person_id),
              display_name    = COALESCE(EXCLUDED.display_name,    app.users.display_name)
        RETURNING id, webex_email, webex_person_id, display_name, active
        """
    )
    res = await session.execute(
        stmt,
        {"email": webex_email, "person_id": webex_person_id, "display": display_name},
    )
    row = res.one()
    await session.commit()
    return User(
        id=row.id,
        webex_email=row.webex_email,
        webex_person_id=row.webex_person_id,
        display_name=row.display_name,
        active=row.active,
    )
