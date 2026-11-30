"""Webex room create/delete for the adapter's internal HTTP surface.

The adapter owns the bot token, so room management for actions like
``create_case_space`` goes through here — the worker never calls Webex
directly. Volume is a handful of calls per demo run, so unlike
``webex_send`` there is no token bucket: just one retry on 5xx/transport,
keeping the retry *spirit* without the machinery.
"""

from __future__ import annotations

from typing import Any

import httpx
import structlog

from .config import Settings
from .errors import WebexSendError

log = structlog.get_logger(__name__)


def _failure_reason(resp: httpx.Response) -> str:
    """Best-effort human reason from a Webex error body."""
    try:
        body = resp.json()
        if isinstance(body, dict) and body.get("message"):
            return str(body["message"])[:200]
    except Exception:  # noqa: BLE001 — body may not be JSON
        pass
    return resp.text[:200]


class WebexRooms:
    def __init__(self, settings: Settings) -> None:
        self._http = httpx.AsyncClient(
            base_url=settings.WEBEX_API_BASE,
            headers={"Authorization": f"Bearer {settings.WEBEX_BOT_TOKEN}"},
            timeout=20.0,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _request(
        self, method: str, url: str, *, retry: bool = True, **kwargs: Any
    ) -> httpx.Response:
        """One request with a single retry on 5xx or transport failure.

        ``retry=False`` for NON-IDEMPOTENT calls (room creation): a timeout
        after Webex processed the create would otherwise mint a second room —
        the first becoming an invisible orphan the cleanup sweep can't find.
        Memberships (409 = already added) and DELETE (404 = already gone) are
        idempotent and keep the retry."""
        try:
            resp = await self._http.request(method, url, **kwargs)
        except httpx.HTTPError as e:
            if not retry:
                raise
            log.warning("webex_rooms_transport_retry", method=method, url=url, error=str(e))
            return await self._http.request(method, url, **kwargs)
        if retry and 500 <= resp.status_code < 600:
            log.warning(
                "webex_rooms_5xx_retry", method=method, url=url, status=resp.status_code
            )
            return await self._http.request(method, url, **kwargs)
        return resp

    async def create_room(self, title: str, member_emails: list[str]) -> dict[str, Any]:
        """Create a room, then add each unique member.

        Membership failures are skip-and-report, never fatal: the pilot cast
        is fictional, so 4xx "no such Webex user" is EXPECTED. 409 (already a
        member — e.g. the bot itself) counts as added. Room-creation failure
        itself raises.
        """
        resp = await self._request("POST", "/rooms", retry=False, json={"title": title})
        if resp.status_code >= 400:
            raise WebexSendError(resp.status_code, resp.text)
        room_id = str(resp.json()["id"])

        added: list[str] = []
        failed: list[dict[str, Any]] = []
        for email in dict.fromkeys(e.strip() for e in member_emails if e.strip()):
            try:
                m = await self._request(
                    "POST", "/memberships", json={"roomId": room_id, "personEmail": email}
                )
            except httpx.HTTPError as e:
                # Transport failure after the retry: report, don't abort — the
                # room already exists and the caller needs its id either way.
                failed.append({"email": email, "status": 0, "reason": f"transport: {e}"})
                continue
            if m.status_code < 300 or m.status_code == 409:
                added.append(email)
            else:
                failed.append(
                    {"email": email, "status": m.status_code, "reason": _failure_reason(m)}
                )
        log.info(
            "webex_room_created",
            room_id=room_id,
            title=title,
            added=len(added),
            failed=len(failed),
        )
        return {"room_id": room_id, "title": title, "added": added, "failed": failed}

    async def delete_room(self, room_id: str) -> bool:
        """Delete a room. 404 → False (already gone, idempotent), 2xx → True."""
        resp = await self._request("DELETE", f"/rooms/{room_id}")
        if resp.status_code == 404:
            return False
        if resp.status_code >= 400:
            raise WebexSendError(resp.status_code, resp.text)
        log.info("webex_room_deleted", room_id=room_id)
        return True
