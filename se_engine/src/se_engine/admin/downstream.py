"""Typed HTTP wrappers for downstream services.

The portal calls other services over the internal docker network. Every
call carries the propagated ``X-Request-ID`` and the basic-auth subject as
``X-Actor-Email`` so the downstream service can stamp it onto its own
audit row.

Failures map to ``DownstreamError``; the route handler decides whether to
return 502 to the SPA.
"""

from __future__ import annotations

from typing import Any

import httpx
import structlog

from se_engine.internal_auth import internal_headers

from . import metrics
from .config import Settings

log = structlog.get_logger(__name__)


class DownstreamError(Exception):
    def __init__(self, service: str, status: int, message: str) -> None:
        self.service = service
        self.status = status
        self.message = message
        super().__init__(f"{service}: {status} {message}")


class Downstream:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=2.0),
            headers={
                "User-Agent": f"admin-portal/{settings.GIT_SHA}",
                **internal_headers(),
            },
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    # ────────── per-service typed calls ──────────

    # ────────── sync controls → the worker (FU-B re-route) ──────────
    #
    # The sync-detector / sync-ingester / sync-writeback containers are folded
    # into ``worker`` (P2), so poll-now / reingest / DLQ-replay POST to the
    # worker's /internal/sync/* surface — mirroring the P1/P2 Graph re-route —
    # instead of the deleted per-service /admin/* routes.

    async def sync_detector_poll_now(
        self, internal_name: str, *, request_id: str, actor_email: str
    ) -> dict[str, Any]:
        return await self._post(
            "worker",
            f"{self.settings.WORKER_INTERNAL_URL}/internal/sync/poll-now",
            request_id=request_id,
            actor_email=actor_email,
            json={"table": internal_name},
        )

    async def sync_detector_poll_all(
        self, *, request_id: str, actor_email: str
    ) -> dict[str, Any]:
        return await self._post(
            "worker",
            f"{self.settings.WORKER_INTERNAL_URL}/internal/sync/poll-now",
            request_id=request_id,
            actor_email=actor_email,
            json={},
        )

    async def sync_ingester_reingest(
        self, internal_name: str, *, request_id: str, actor_email: str
    ) -> dict[str, Any]:
        return await self._post(
            "worker",
            f"{self.settings.WORKER_INTERNAL_URL}/internal/sync/reingest",
            request_id=request_id,
            actor_email=actor_email,
            json={"table": internal_name},
        )

    async def sync_writeback_dlq_replay(
        self,
        *,
        request_id: str,
        actor_email: str,
        stream: str = "queue:writeback",
        entry_id: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"stream": stream}
        if entry_id is not None:
            body["id"] = entry_id
        return await self._post(
            "worker",
            f"{self.settings.WORKER_INTERNAL_URL}/internal/sync/dlq-replay",
            request_id=request_id,
            actor_email=actor_email,
            json=body,
        )

    # ────────── worker internal endpoints ──────────
    #
    # HARD-RULE 7: admin never reaches Microsoft Graph / CIRCUIT directly. The
    # old sharepoint-gateway + ai-engine containers are deleted; their surfaces
    # now live in the single ``worker`` process (se_engine.sharepoint /
    # orchestrator, called in-process there) and are exposed to admin over the
    # docker network. The former Graph-backed registration trio is now
    # POST /internal/sharepoint/{list-files,content,add-column}; prompt-reload
    # and authz-flush are POST /internal/{prompts/reload,authz/flush}.

    async def worker_reload_prompts(
        self, *, request_id: str, actor_email: str
    ) -> dict[str, Any]:
        return await self._post(
            "worker",
            f"{self.settings.WORKER_INTERNAL_URL}/internal/prompts/reload",
            request_id=request_id,
            actor_email=actor_email,
        )

    async def worker_flush_authz(
        self,
        *,
        email: str | None,
        all_users: bool,
        request_id: str,
        actor_email: str,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"actor_email": actor_email}
        if email is not None:
            body["email"] = email
        if all_users:
            body["all"] = True
        return await self._post(
            "worker",
            f"{self.settings.WORKER_INTERNAL_URL}/internal/authz/flush",
            request_id=request_id,
            actor_email=actor_email,
            json=body,
        )

    async def sharepoint_list_files(self, *, request_id: str) -> dict[str, Any]:
        # POST (not GET): the worker endpoint mirrors the old gateway's
        # {"files": [...]} shape but takes an optional JSON body + X-Request-ID.
        return await self._post(
            "worker",
            f"{self.settings.WORKER_INTERNAL_URL}/internal/sharepoint/list-files",
            request_id=request_id,
            actor_email="admin@local",
        )

    async def sharepoint_get_content(
        self, file_id: str, *, request_id: str
    ) -> bytes:
        """Fetch raw workbook bytes from the worker's
        POST /internal/sharepoint/content (octet-stream body).

        Used by the inference endpoint to parse a small sample with openpyxl.
        Capped at 32 MiB so a misconfigured big-file pick can't exhaust memory.
        """
        url = f"{self.settings.WORKER_INTERNAL_URL}/internal/sharepoint/content"
        try:
            resp = await self._http.post(
                url,
                headers={"X-Request-ID": request_id},
                json={"file_id": file_id, "request_id": request_id},
                timeout=httpx.Timeout(30.0, connect=2.0),
            )
        except httpx.HTTPError as e:
            metrics.downstream_call_total.labels(
                service="worker", result="error"
            ).inc()
            raise DownstreamError("worker", 0, f"transport: {e}") from e
        if resp.status_code >= 400:
            metrics.downstream_call_total.labels(
                service="worker", result="error"
            ).inc()
            try:
                payload = resp.json()
                msg = payload.get("message", str(payload))
            except Exception:
                msg = resp.text[:200]
            raise DownstreamError("worker", resp.status_code, msg)
        metrics.downstream_call_total.labels(service="worker", result="ok").inc()
        if len(resp.content) > 32 * 1024 * 1024:
            raise DownstreamError(
                "worker", 413, "workbook exceeds 32 MiB inference cap"
            )
        return resp.content

    async def sharepoint_add_column(
        self,
        file_id: str,
        *,
        sheet: str,
        column_name: str,
        fill: str,
        request_id: str,
        actor_email: str,
    ) -> dict[str, Any]:
        return await self._post(
            "worker",
            f"{self.settings.WORKER_INTERNAL_URL}/internal/sharepoint/add-column",
            request_id=request_id,
            actor_email=actor_email,
            json={
                "file_id": file_id,
                "sheet": sheet,
                "column_name": column_name,
                "fill": fill,
            },
        )

    # ────────── wave-2 worker internal endpoints (v0.3 portal build) ──────────
    #
    # Same hard-rule-7 pattern: the structure editor, taxonomy propagation,
    # rules preview/scan, and import runs all go through the worker — the sole
    # Graph caller and the owner of the app_owner DDL engine + running engines.

    async def schema_add_column(
        self,
        table: str,
        *,
        name: str,
        sql_type: str,
        nullable: bool = True,
        request_id: str,
        actor_email: str,
    ) -> dict[str, Any]:
        return await self._post(
            "worker",
            f"{self.settings.WORKER_INTERNAL_URL}/internal/schema/add-column",
            request_id=request_id,
            actor_email=actor_email,
            json={"table": table, "name": name, "sql_type": sql_type,
                  "nullable": nullable},
        )

    async def sheets_create(
        self,
        file_id: str,
        *,
        sheet_name: str,
        headers: list[str],
        dropdowns: dict[str, str] | None = None,
        request_id: str,
        actor_email: str,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "file_id": file_id,
            "sheet_name": sheet_name,
            "headers": headers,
        }
        if dropdowns:
            body["dropdowns"] = dropdowns
        return await self._post(
            "worker",
            f"{self.settings.WORKER_INTERNAL_URL}/internal/sheets/create",
            request_id=request_id,
            actor_email=actor_email,
            json=body,
        )

    async def sheets_rename_header(
        self,
        file_id: str,
        *,
        sheet: str,
        old: str,
        new: str,
        request_id: str,
        actor_email: str,
    ) -> dict[str, Any]:
        return await self._post(
            "worker",
            f"{self.settings.WORKER_INTERNAL_URL}/internal/sheets/rename-header",
            request_id=request_id,
            actor_email=actor_email,
            json={"file_id": file_id, "sheet": sheet, "old": old, "new": new},
        )

    async def taxonomies_propagate(
        self, taxonomy: str, *, request_id: str, actor_email: str
    ) -> dict[str, Any]:
        return await self._post(
            "worker",
            f"{self.settings.WORKER_INTERNAL_URL}/internal/taxonomies/propagate",
            request_id=request_id,
            actor_email=actor_email,
            json={"taxonomy": taxonomy},
        )

    async def rules_preview(
        self, rule: str, *, request_id: str, actor_email: str
    ) -> dict[str, Any]:
        return await self._post(
            "worker",
            f"{self.settings.WORKER_INTERNAL_URL}/internal/rules/preview",
            request_id=request_id,
            actor_email=actor_email,
            json={"rule": rule},
        )

    async def rules_scan_now(
        self, *, request_id: str, actor_email: str
    ) -> dict[str, Any]:
        return await self._post(
            "worker",
            f"{self.settings.WORKER_INTERNAL_URL}/internal/rules/scan-now",
            request_id=request_id,
            actor_email=actor_email,
        )

    async def interactions_scan_now(
        self, leg: str, *, request_id: str, actor_email: str
    ) -> dict[str, Any]:
        """Run ONE InteractionsScanner leg NOW (Lane N) via the worker's
        ``POST /internal/interactions/scan-now`` — kill switches are ignored
        there because a portal-triggered run is explicit human intent."""
        return await self._post(
            "worker",
            f"{self.settings.WORKER_INTERNAL_URL}/internal/interactions/scan-now",
            request_id=request_id,
            actor_email=actor_email,
            json={"leg": leg},
        )

    async def import_run(
        self,
        map_name: str,
        *,
        dry_run: bool = False,
        request_id: str,
        actor_email: str,
    ) -> dict[str, Any]:
        return await self._post(
            "worker",
            f"{self.settings.WORKER_INTERNAL_URL}/internal/import/run",
            request_id=request_id,
            actor_email=actor_email,
            json={"map": map_name, "dry_run": dry_run},
        )

    async def mbr_run(
        self,
        *,
        dry_run: bool = False,
        request_id: str,
        actor_email: str,
    ) -> dict[str, Any]:
        return await self._post(
            "worker",
            f"{self.settings.WORKER_INTERNAL_URL}/internal/mbr/run",
            request_id=request_id,
            actor_email=actor_email,
            json={"dry_run": dry_run},
        )

    async def demo_prepare(
        self,
        *,
        recreate_dashboard: bool = False,
        request_id: str,
        actor_email: str,
    ) -> dict[str, Any]:
        """Daily Brief demo reset via the worker's
        ``POST /internal/demo/prepare``: regenerate + upload 9 workbooks,
        force a poll, re-arm nudges, delete demo spaces, seed the dashboard.
        The upload+poll leg dominates, so this is the portal's one
        deliberately long call — 600 s read timeout instead of the client
        default 10 s (same override pattern as sharepoint_get_content)."""
        return await self._post(
            "worker",
            f"{self.settings.WORKER_INTERNAL_URL}/internal/demo/prepare",
            request_id=request_id,
            actor_email=actor_email,
            json={"recreate_dashboard": recreate_dashboard},
            timeout=httpx.Timeout(600.0, connect=2.0),
        )

    async def health(
        self, service: str, url: str, *, ok_redirects: bool = False
    ) -> dict[str, Any]:
        """Best-effort /healthz probe. Never raises — failures return
        {healthy: False, error: "..."} so /api/health can render even when
        one or more downstreams are down.

        ``ok_redirects`` treats a 3xx as alive: the edge proxy answers
        unmatched-Host HTTP with its HTTPS redirect, and a Caddy that issues a
        308 is a Caddy that is up and routing — belt-and-suspenders for a
        future Caddyfile that forgets the http://edge-proxy healthz alias."""
        try:
            resp = await self._http.get(f"{url}/healthz", timeout=2.0)
            ok = 200 <= resp.status_code < 300 or (
                ok_redirects and 300 <= resp.status_code < 400
            )
            metrics.downstream_call_total.labels(service=service, result="ok" if ok else "error").inc()
            try:
                extra = resp.json()
            except Exception:
                extra = {}
            return {"healthy": ok, "extra": extra}
        except Exception as e:
            metrics.downstream_call_total.labels(service=service, result="error").inc()
            return {"healthy": False, "extra": {"error": str(e)}}

    # ────────── internal helpers ──────────

    async def _post(
        self,
        service: str,
        url: str,
        *,
        request_id: str,
        actor_email: str,
        json: dict[str, Any] | None = None,
        timeout: httpx.Timeout | None = None,
    ) -> dict[str, Any]:
        headers = {
            "X-Request-ID": request_id,
            "X-Actor-Email": actor_email,
        }
        try:
            resp = await self._http.post(
                url,
                headers=headers,
                json=json or {},
                timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT,
            )
        except httpx.HTTPError as e:
            metrics.downstream_call_total.labels(service=service, result="error").inc()
            raise DownstreamError(service, 0, f"transport: {e}") from e
        return self._parse(service, resp)

    async def _get(
        self, service: str, url: str, *, request_id: str
    ) -> dict[str, Any]:
        try:
            resp = await self._http.get(url, headers={"X-Request-ID": request_id})
        except httpx.HTTPError as e:
            metrics.downstream_call_total.labels(service=service, result="error").inc()
            raise DownstreamError(service, 0, f"transport: {e}") from e
        return self._parse(service, resp)

    @staticmethod
    def _parse(service: str, resp: httpx.Response) -> dict[str, Any]:
        if resp.status_code >= 400:
            metrics.downstream_call_total.labels(service=service, result="error").inc()
            try:
                payload = resp.json()
            except Exception:
                payload = {"message": resp.text[:200]}
            raise DownstreamError(
                service, resp.status_code, payload.get("message", str(payload))
            )
        metrics.downstream_call_total.labels(service=service, result="ok").inc()
        try:
            return resp.json()
        except Exception:
            return {}
