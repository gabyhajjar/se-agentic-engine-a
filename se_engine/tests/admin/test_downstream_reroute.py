"""P2.C1 Graph re-route (the P1 fix): every downstream call that used the
DELETED sharepoint-gateway / ai-engine now targets the ``worker`` internal
surface instead. httpx is mocked with respx so no real worker is needed; the
tests assert the exact URL + method + body and that NOTHING is sent to a
sharepoint-gateway / ai-engine / Microsoft-Graph host (hard-rule 7).
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
import respx

from se_engine.admin.downstream import Downstream, DownstreamError

WORKER = "http://worker:8000"


def _client() -> Downstream:
    settings = SimpleNamespace(GIT_SHA="test", WORKER_INTERNAL_URL=WORKER)
    return Downstream(settings)  # type: ignore[arg-type]


@pytest.mark.asyncio
@respx.mock
async def test_list_files_hits_worker() -> None:
    route = respx.post(f"{WORKER}/internal/sharepoint/list-files").mock(
        return_value=httpx.Response(200, json={"files": [{"id": "f1", "name": "P.xlsx"}]})
    )
    d = _client()
    try:
        out = await d.sharepoint_list_files(request_id="01RID")
    finally:
        await d.aclose()
    assert out == {"files": [{"id": "f1", "name": "P.xlsx"}]}
    assert route.called
    assert route.calls.last.request.headers["X-Request-ID"] == "01RID"


@pytest.mark.asyncio
@respx.mock
async def test_get_content_hits_worker_returns_bytes() -> None:
    payload = b"PK\x03\x04 workbook bytes"
    route = respx.post(f"{WORKER}/internal/sharepoint/content").mock(
        return_value=httpx.Response(200, content=payload)
    )
    d = _client()
    try:
        out = await d.sharepoint_get_content("file-123", request_id="01RID")
    finally:
        await d.aclose()
    assert out == payload
    assert route.called
    import json

    body = json.loads(route.calls.last.request.content)
    assert body["file_id"] == "file-123"


@pytest.mark.asyncio
@respx.mock
async def test_get_content_over_cap_raises() -> None:
    respx.post(f"{WORKER}/internal/sharepoint/content").mock(
        return_value=httpx.Response(200, content=b"x" * (32 * 1024 * 1024 + 1))
    )
    d = _client()
    try:
        with pytest.raises(DownstreamError) as ei:
            await d.sharepoint_get_content("big", request_id="01RID")
    finally:
        await d.aclose()
    assert ei.value.status == 413
    assert ei.value.service == "worker"


@pytest.mark.asyncio
@respx.mock
async def test_add_column_hits_worker() -> None:
    route = respx.post(f"{WORKER}/internal/sharepoint/add-column").mock(
        return_value=httpx.Response(200, json={"column_name": "ProjectID", "rows_filled": 7})
    )
    d = _client()
    try:
        out = await d.sharepoint_add_column(
            "file-9", sheet="Sheet1", column_name="ProjectID",
            fill="sequential_int", request_id="01RID", actor_email="a@b.com",
        )
    finally:
        await d.aclose()
    assert out == {"column_name": "ProjectID", "rows_filled": 7}
    import json

    body = json.loads(route.calls.last.request.content)
    assert body == {
        "file_id": "file-9", "sheet": "Sheet1",
        "column_name": "ProjectID", "fill": "sequential_int",
    }
    assert route.calls.last.request.headers["X-Actor-Email"] == "a@b.com"


@pytest.mark.asyncio
@respx.mock
async def test_reload_prompts_hits_worker() -> None:
    route = respx.post(f"{WORKER}/internal/prompts/reload").mock(
        return_value=httpx.Response(200, json={"status": "noop"})
    )
    d = _client()
    try:
        out = await d.worker_reload_prompts(request_id="01RID", actor_email="a@b.com")
    finally:
        await d.aclose()
    assert out == {"status": "noop"}
    assert route.called


@pytest.mark.asyncio
@respx.mock
async def test_flush_authz_hits_worker_with_body() -> None:
    route = respx.post(f"{WORKER}/internal/authz/flush").mock(
        return_value=httpx.Response(200, json={"status": "ok", "target": "a@b.com"})
    )
    d = _client()
    try:
        out = await d.worker_flush_authz(
            email="a@b.com", all_users=False, request_id="01RID", actor_email="admin@x",
        )
    finally:
        await d.aclose()
    assert out["status"] == "ok"
    import json

    body = json.loads(route.calls.last.request.content)
    assert body == {"actor_email": "admin@x", "email": "a@b.com"}


# ── FU-B: sync controls re-routed to the worker /internal/sync/* surface ─────


@pytest.mark.asyncio
@respx.mock
async def test_poll_now_hits_worker() -> None:
    route = respx.post(f"{WORKER}/internal/sync/poll-now").mock(
        return_value=httpx.Response(200, json={"tables_polled": 1, "changes_emitted": 0})
    )
    d = _client()
    try:
        out = await d.sync_detector_poll_now(
            "projects", request_id="01RID", actor_email="a@b.com"
        )
    finally:
        await d.aclose()
    assert out == {"tables_polled": 1, "changes_emitted": 0}
    import json

    body = json.loads(route.calls.last.request.content)
    assert body == {"table": "projects"}
    assert route.calls.last.request.headers["X-Actor-Email"] == "a@b.com"


@pytest.mark.asyncio
@respx.mock
async def test_poll_all_hits_worker_with_empty_body() -> None:
    route = respx.post(f"{WORKER}/internal/sync/poll-now").mock(
        return_value=httpx.Response(200, json={"tables_polled": 4})
    )
    d = _client()
    try:
        out = await d.sync_detector_poll_all(request_id="01RID", actor_email="a@b.com")
    finally:
        await d.aclose()
    assert out == {"tables_polled": 4}
    import json

    body = json.loads(route.calls.last.request.content)
    assert body == {}


@pytest.mark.asyncio
@respx.mock
async def test_reingest_hits_worker() -> None:
    route = respx.post(f"{WORKER}/internal/sync/reingest").mock(
        return_value=httpx.Response(200, json={"status": "queued", "table": "projects"})
    )
    d = _client()
    try:
        out = await d.sync_ingester_reingest(
            "projects", request_id="01RID", actor_email="a@b.com"
        )
    finally:
        await d.aclose()
    assert out["status"] == "queued"
    import json

    body = json.loads(route.calls.last.request.content)
    assert body == {"table": "projects"}


@pytest.mark.asyncio
@respx.mock
async def test_dlq_replay_hits_worker_defaults_to_writeback() -> None:
    route = respx.post(f"{WORKER}/internal/sync/dlq-replay").mock(
        return_value=httpx.Response(200, json={"status": "replayed"})
    )
    d = _client()
    try:
        out = await d.sync_writeback_dlq_replay(request_id="01RID", actor_email="a@b.com")
    finally:
        await d.aclose()
    assert out["status"] == "replayed"
    import json

    body = json.loads(route.calls.last.request.content)
    assert body == {"stream": "queue:writeback"}


@pytest.mark.asyncio
@respx.mock
async def test_dlq_replay_forwards_explicit_stream_and_id() -> None:
    route = respx.post(f"{WORKER}/internal/sync/dlq-replay").mock(
        return_value=httpx.Response(200, json={"status": "replayed"})
    )
    d = _client()
    try:
        await d.sync_writeback_dlq_replay(
            request_id="01RID", actor_email="a@b.com",
            stream="queue:sync", entry_id="1-0",
        )
    finally:
        await d.aclose()
    import json

    body = json.loads(route.calls.last.request.content)
    assert body == {"stream": "queue:sync", "id": "1-0"}


# ── wave-2 (v0.3): structure editor / rules / imports / taxonomy propagate ───


@pytest.mark.asyncio
@respx.mock
async def test_schema_add_column_hits_worker() -> None:
    route = respx.post(f"{WORKER}/internal/schema/add-column").mock(
        return_value=httpx.Response(200, json={"status": "ok", "added": True})
    )
    d = _client()
    try:
        out = await d.schema_add_column(
            "enablement_sessions", name="status", sql_type="TEXT",
            nullable=True, request_id="01RID", actor_email="a@b.com",
        )
    finally:
        await d.aclose()
    assert out["added"] is True
    import json

    body = json.loads(route.calls.last.request.content)
    assert body == {"table": "enablement_sessions", "name": "status",
                    "sql_type": "TEXT", "nullable": True}
    assert route.calls.last.request.headers["X-Actor-Email"] == "a@b.com"


@pytest.mark.asyncio
@respx.mock
async def test_sheets_create_hits_worker() -> None:
    route = respx.post(f"{WORKER}/internal/sheets/create").mock(
        return_value=httpx.Response(200, json={"status": "ok", "sheet": "Captures"})
    )
    d = _client()
    try:
        out = await d.sheets_create(
            "f9", sheet_name="Captures", headers=["Capture ID", "Status"],
            dropdowns={"Status": "capture_status"},
            request_id="01RID", actor_email="a@b.com",
        )
    finally:
        await d.aclose()
    assert out["sheet"] == "Captures"
    import json

    body = json.loads(route.calls.last.request.content)
    assert body == {"file_id": "f9", "sheet_name": "Captures",
                    "headers": ["Capture ID", "Status"],
                    "dropdowns": {"Status": "capture_status"}}


@pytest.mark.asyncio
@respx.mock
async def test_sheets_rename_header_hits_worker() -> None:
    route = respx.post(f"{WORKER}/internal/sheets/rename-header").mock(
        return_value=httpx.Response(200, json={"status": "ok"})
    )
    d = _client()
    try:
        await d.sheets_rename_header(
            "f1", sheet="Deals", old="Stage", new="Funnel Stage",
            request_id="01RID", actor_email="a@b.com",
        )
    finally:
        await d.aclose()
    import json

    body = json.loads(route.calls.last.request.content)
    assert body == {"file_id": "f1", "sheet": "Deals",
                    "old": "Stage", "new": "Funnel Stage"}


@pytest.mark.asyncio
@respx.mock
async def test_taxonomies_propagate_hits_worker() -> None:
    route = respx.post(f"{WORKER}/internal/taxonomies/propagate").mock(
        return_value=httpx.Response(200, json={"taxonomy": "be_tag", "files": []})
    )
    d = _client()
    try:
        out = await d.taxonomies_propagate(
            "be_tag", request_id="01RID", actor_email="a@b.com"
        )
    finally:
        await d.aclose()
    assert out["taxonomy"] == "be_tag"
    import json

    body = json.loads(route.calls.last.request.content)
    assert body == {"taxonomy": "be_tag"}


@pytest.mark.asyncio
@respx.mock
async def test_rules_preview_hits_worker() -> None:
    route = respx.post(f"{WORKER}/internal/rules/preview").mock(
        return_value=httpx.Response(200, json={"rule": "r1", "findings": []})
    )
    d = _client()
    try:
        out = await d.rules_preview("r1", request_id="01RID", actor_email="a@b")
    finally:
        await d.aclose()
    assert out == {"rule": "r1", "findings": []}
    import json

    body = json.loads(route.calls.last.request.content)
    assert body == {"rule": "r1"}


@pytest.mark.asyncio
@respx.mock
async def test_rules_scan_now_hits_worker() -> None:
    route = respx.post(f"{WORKER}/internal/rules/scan-now").mock(
        return_value=httpx.Response(200, json={"rules_run": 5})
    )
    d = _client()
    try:
        out = await d.rules_scan_now(request_id="01RID", actor_email="a@b")
    finally:
        await d.aclose()
    assert out == {"rules_run": 5}
    assert route.called


@pytest.mark.asyncio
@respx.mock
async def test_import_run_hits_worker_with_dry_run_flag() -> None:
    route = respx.post(f"{WORKER}/internal/import/run").mock(
        return_value=httpx.Response(200, json={"result": "ok"})
    )
    d = _client()
    try:
        await d.import_run("sfdc_funnel", dry_run=True,
                           request_id="01RID", actor_email="a@b")
    finally:
        await d.aclose()
    import json

    body = json.loads(route.calls.last.request.content)
    assert body == {"map": "sfdc_funnel", "dry_run": True}


@pytest.mark.asyncio
@respx.mock
async def test_worker_error_status_maps_to_downstream_error() -> None:
    respx.post(f"{WORKER}/internal/sharepoint/add-column").mock(
        return_value=httpx.Response(429, json={"code": "throttled", "message": "slow down"})
    )
    d = _client()
    try:
        with pytest.raises(DownstreamError) as ei:
            await d.sharepoint_add_column(
                "f", sheet="Sheet1", column_name="c", fill="sequential_int",
                request_id="01RID", actor_email="a@b.com",
            )
    finally:
        await d.aclose()
    assert ei.value.status == 429
    assert ei.value.service == "worker"


@pytest.mark.asyncio
@respx.mock
async def test_no_call_ever_reaches_deleted_hosts() -> None:
    """Hard-rule 7 + P1 fix: assert the client only ever contacts the worker.
    Only worker routes are registered; respx raises on any other host, so a
    regression that re-pointed at sharepoint-gateway/ai-engine/graph would fail
    here instead of silently 404-ing in production."""
    respx.post(f"{WORKER}/internal/sharepoint/list-files").mock(
        return_value=httpx.Response(200, json={"files": []})
    )
    respx.post(f"{WORKER}/internal/prompts/reload").mock(
        return_value=httpx.Response(200, json={"status": "noop"})
    )
    respx.post(f"{WORKER}/internal/sync/poll-now").mock(
        return_value=httpx.Response(200, json={"tables_polled": 0})
    )
    respx.post(f"{WORKER}/internal/sync/reingest").mock(
        return_value=httpx.Response(200, json={"status": "queued"})
    )
    respx.post(f"{WORKER}/internal/sync/dlq-replay").mock(
        return_value=httpx.Response(200, json={"status": "empty"})
    )
    d = _client()
    try:
        await d.sharepoint_list_files(request_id="01RID")
        await d.worker_reload_prompts(request_id="01RID", actor_email="a@b.com")
        await d.sync_detector_poll_now("t", request_id="01RID", actor_email="a@b.com")
        await d.sync_ingester_reingest("t", request_id="01RID", actor_email="a@b.com")
        await d.sync_writeback_dlq_replay(request_id="01RID", actor_email="a@b.com")
    finally:
        await d.aclose()
    hosts = {call.request.url.host for call in respx.calls}
    assert hosts == {"worker"}
    assert "graph.microsoft.com" not in hosts
    assert "sharepoint-gateway" not in hosts
    assert "ai-engine" not in hosts
    assert "sync-detector" not in hosts
    assert "sync-ingester" not in hosts
    assert "sync-writeback" not in hosts


@pytest.mark.asyncio
@respx.mock
async def test_health_redirect_counts_as_alive_only_when_opted_in() -> None:
    """The edge proxy answers unmatched-Host HTTP with its HTTPS redirect; a
    Caddy that 308s is up. ok_redirects=True (used for edge-proxy by
    /api/health) accepts 3xx; the default stays strict 2xx."""
    respx.get("http://edge-proxy/healthz").mock(
        return_value=httpx.Response(308, headers={"Location": "https://x/healthz"})
    )
    d = _client()
    try:
        tolerant = await d.health("edge-proxy", "http://edge-proxy", ok_redirects=True)
        strict = await d.health("edge-proxy", "http://edge-proxy")
    finally:
        await d.aclose()
    assert tolerant["healthy"] is True
    assert strict["healthy"] is False
