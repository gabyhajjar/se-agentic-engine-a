"""The worker's internal HTTP surface: health, metrics, /internal/sharepoint/*,
prompt-reload, authz-flush.

The router is mounted on a bare FastAPI app (no lifespan), so these are pure
route tests: the ``/internal/sharepoint/*`` handlers are exercised by patching the
``se_engine.sharepoint`` module functions (the SOLE Graph caller) and asserting the
handlers return that module's data / propagate its error mapping.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import fakeredis.aioredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from se_engine import sharepoint as sp
from se_engine.sharepoint import AddColumnResponse, FileInfo
from se_engine.sync.detector.poller import PollReport, RegistryRow
from se_engine.worker.routes import router


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    return app


# ── fakes for the app.state-backed routes ────────────────────────────────────


class _FakeAudit:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def write(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)

    async def aclose(self) -> None:
        return None


class _FakeAuthz:
    def __init__(self) -> None:
        self.invalidated: list[str | None] = []

    async def invalidate(self, email: str | None = None) -> None:
        self.invalidated.append(email)


# ── health / metrics ─────────────────────────────────────────────────────────


def test_healthz_returns_ok() -> None:
    client = TestClient(_app())
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_metrics_exposition() -> None:
    client = TestClient(_app())
    r = client.get("/metrics")
    assert r.status_code == 200
    assert "text/plain" in r.headers["content-type"]


# ── /internal/sharepoint/* → se_engine.sharepoint ────────────────────────────


def test_sharepoint_list_files(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_list_files(request_id: str | None = None) -> list[FileInfo]:
        return [
            FileInfo(id="f1", name="Projects.xlsx", path="/sites/x/Projects.xlsx", etag="e1"),
            FileInfo(id="f2", name="People.xlsx", path="/sites/x/People.xlsx"),
        ]

    monkeypatch.setattr(sp, "list_files", fake_list_files)
    client = TestClient(_app())
    r = client.post("/internal/sharepoint/list-files")
    assert r.status_code == 200
    body = r.json()
    assert [f["id"] for f in body["files"]] == ["f1", "f2"]
    assert body["files"][0]["etag"] == "e1"
    assert "X-Request-ID" in r.headers


def test_sharepoint_content_streams_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    async def fake_stream(file_id: str, request_id: str | None = None):
        seen["file_id"] = file_id
        yield b"PK\x03\x04"
        yield b"workbook-bytes"

    monkeypatch.setattr(sp, "stream_content", fake_stream)
    client = TestClient(_app())
    r = client.post("/internal/sharepoint/content", json={"file_id": "abc"})
    assert r.status_code == 200
    assert r.content == b"PK\x03\x04workbook-bytes"
    assert r.headers["content-type"] == "application/octet-stream"
    assert seen["file_id"] == "abc"


def test_sharepoint_add_column(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    async def fake_add_column(file_id: str, req: Any, request_id: str | None = None):
        captured["file_id"] = file_id
        captured["column_name"] = req.column_name
        captured["fill"] = req.fill
        return AddColumnResponse(column_name=req.column_name, rows_filled=7, etag="e9")

    monkeypatch.setattr(sp, "add_column", fake_add_column)
    client = TestClient(_app())
    r = client.post(
        "/internal/sharepoint/add-column",
        json={"file_id": "fid", "column_name": "ProjectID", "fill": "sequential_int"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["column_name"] == "ProjectID"
    assert body["rows_filled"] == 7
    assert captured == {"file_id": "fid", "column_name": "ProjectID", "fill": "sequential_int"}


def test_sharepoint_throttled_maps_to_429(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_list_files(request_id: str | None = None):
        raise sp.Throttled(30)

    monkeypatch.setattr(sp, "list_files", fake_list_files)
    client = TestClient(_app())
    r = client.post("/internal/sharepoint/list-files")
    assert r.status_code == 429
    assert r.headers.get("Retry-After") == "30"


def test_sharepoint_not_found_maps_to_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_stream(file_id: str, request_id: str | None = None):
        raise sp.NotFound("gone")
        yield b""  # pragma: no cover  (make it an async generator)

    monkeypatch.setattr(sp, "stream_content", fake_stream)
    client = TestClient(_app())
    r = client.post("/internal/sharepoint/content", json={"file_id": "x"})
    assert r.status_code == 404


# ── prompt-reload / authz-flush (worker-hosted) ──────────────────────────────


def test_prompts_reload_reads_file_and_audits(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from se_engine.prompt_store import reset_prompt_store

    reset_prompt_store()
    f = tmp_path / "system_prompt.txt"
    f.write_text("Reloaded prompt body.", encoding="utf-8")
    app = _app()
    app.state.audit = _FakeAudit()
    app.state.settings = SimpleNamespace(
        SYSTEM_PROMPT_PATH=str(f), DEFAULT_SYSTEM_PROMPT="fallback"
    )
    client = TestClient(app)
    r = client.post("/internal/prompts/reload", json={"actor_email": "ops@x.com"})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "reloaded"
    assert body["source"] == "file"
    assert body["chars"] == len("Reloaded prompt body.")
    assert app.state.audit.calls[0]["action"] == "prompt_reload"
    assert app.state.audit.calls[0]["actor_email"] == "ops@x.com"
    reset_prompt_store()


def test_authz_flush_one_user() -> None:
    app = _app()
    app.state.audit = _FakeAudit()
    app.state.authz = _FakeAuthz()
    client = TestClient(app)
    r = client.post("/internal/authz/flush", json={"email": "alice@x.com"})
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "target": "alice@x.com"}
    assert app.state.authz.invalidated == ["alice@x.com"]
    assert app.state.audit.calls[0]["action"] == "authz_flush"


def test_authz_flush_all() -> None:
    app = _app()
    app.state.audit = _FakeAudit()
    app.state.authz = _FakeAuthz()
    client = TestClient(app)
    r = client.post("/internal/authz/flush", json={"all": True})
    assert r.status_code == 200
    assert r.json()["target"] == "*all*"
    assert app.state.authz.invalidated == [None]


def test_authz_flush_requires_target() -> None:
    app = _app()
    app.state.audit = _FakeAudit()
    app.state.authz = _FakeAuthz()
    client = TestClient(app)
    r = client.post("/internal/authz/flush", json={})
    assert r.status_code == 400
    assert app.state.authz.invalidated == []


# ── /internal/sync/* (poll-now / reingest / dlq-replay) ──────────────────────


class _FakePoller:
    """Stands in for the supervisor's running detector Poller."""

    def __init__(self, *, report: PollReport | None = None,
                 live: dict[str, RegistryRow] | None = None) -> None:
        self._report = report or PollReport(
            started_at="2026-07-01T00:00:00+00:00", duration_seconds=0.01,
            tables_polled=0, changes_emitted=0,
        )
        self._live = live or {}
        self.run_once_calls: list[str | None] = []
        self.settings = SimpleNamespace(
            SYNC_STREAM="queue:sync", REDIS_STREAM_SYNC_MAXLEN=10_000
        )

    async def run_once(self, internal_name: str | None = None) -> PollReport:
        self.run_once_calls.append(internal_name)
        return self._report

    async def _load_live(self, internal_name: str) -> list[RegistryRow]:
        row = self._live.get(internal_name)
        return [row] if row is not None else []


def _sync_app(*, poller: _FakePoller, redis: Any = None, audit: Any = None) -> FastAPI:
    app = _app()
    app.state.supervisor = SimpleNamespace(sync_detector=poller)
    app.state.redis = redis
    app.state.audit = audit or _FakeAudit()
    return app


async def _apost(app: FastAPI, path: str, **kwargs: Any):  # type: ignore[no-untyped-def]
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        return await c.post(path, **kwargs)


async def test_sync_poll_now_all_tables() -> None:
    poller = _FakePoller(report=PollReport(
        started_at="2026-07-01T00:00:00+00:00", duration_seconds=0.02,
        tables_polled=3, changes_emitted=1,
    ))
    app = _sync_app(poller=poller)
    r = await _apost(app, "/internal/sync/poll-now")
    assert r.status_code == 200
    body = r.json()
    assert body["tables_polled"] == 3
    assert body["changes_emitted"] == 1
    assert poller.run_once_calls == [None]
    assert app.state.audit.calls[0]["action"] == "sync_poll_now"
    assert app.state.audit.calls[0]["resource"] == "table:*"


async def test_sync_poll_now_one_table() -> None:
    poller = _FakePoller()
    app = _sync_app(poller=poller)
    r = await _apost(app, "/internal/sync/poll-now", json={"table": "projects"})
    assert r.status_code == 200
    assert poller.run_once_calls == ["projects"]
    assert app.state.audit.calls[0]["resource"] == "table:projects"


async def test_sync_reingest_enqueues_forced_event() -> None:
    redis = fakeredis.aioredis.FakeRedis()
    poller = _FakePoller(live={"projects": RegistryRow("projects", "file-9", "etagABC")})
    app = _sync_app(poller=poller, redis=redis)
    try:
        r = await _apost(app, "/internal/sync/reingest", json={"table": "projects"})
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "queued"
        assert body["file_id"] == "file-9"
        assert body["stream"] == "queue:sync"
        # Exactly one queue:sync event, carrying the file_id and an EMPTY (forced)
        # eTag so the ingester never short-circuits it as "no change".
        entries = await redis.xrange("queue:sync")
        assert len(entries) == 1
        _eid, raw = entries[0]
        fields = {k.decode(): v.decode() for k, v in raw.items()}
        assert fields["file_id"] == "file-9"
        assert fields["internal_name"] == "projects"
        assert fields["etag"] == ""
        assert app.state.audit.calls[0]["action"] == "sync_reingest"
    finally:
        await redis.aclose()


async def test_sync_reingest_unknown_table_404() -> None:
    redis = fakeredis.aioredis.FakeRedis()
    app = _sync_app(poller=_FakePoller(live={}), redis=redis)
    try:
        r = await _apost(app, "/internal/sync/reingest", json={"table": "nope"})
        assert r.status_code == 404
        assert r.json()["code"] == "not_found"
        assert (await redis.xlen("queue:sync")) == 0
        assert app.state.audit.calls[0]["result"] == "error"
    finally:
        await redis.aclose()


async def test_sync_reingest_requires_table() -> None:
    app = _sync_app(poller=_FakePoller(), redis=None)
    r = await _apost(app, "/internal/sync/reingest", json={})
    assert r.status_code == 400
    assert r.json()["code"] == "validation"


async def test_sync_dlq_replay_moves_oldest() -> None:
    redis = fakeredis.aioredis.FakeRedis()
    await redis.xadd("dlq:queue:writeback", {
        "request_id": "r1", "table": "projects", "op": "insert",
        "error": "boom", "attempts": "3",
    })
    app = _sync_app(poller=_FakePoller(), redis=redis)
    try:
        r = await _apost(app, "/internal/sync/dlq-replay",
                         json={"stream": "queue:writeback"})
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "replayed"
        assert body["stream"] == "queue:writeback"
        # DLQ drained, parent got the entry, DLQ-only fields stripped.
        assert (await redis.xlen("dlq:queue:writeback")) == 0
        parent = await redis.xrange("queue:writeback")
        assert len(parent) == 1
        _eid, raw = parent[0]
        fields = {k.decode(): v.decode() for k, v in raw.items()}
        assert "error" not in fields and "attempts" not in fields
        assert fields["request_id"] == "r1"
        assert app.state.audit.calls[0]["action"] == "dlq_replay"
    finally:
        await redis.aclose()


async def test_sync_dlq_replay_empty_is_noop() -> None:
    redis = fakeredis.aioredis.FakeRedis()
    app = _sync_app(poller=_FakePoller(), redis=redis)
    try:
        r = await _apost(app, "/internal/sync/dlq-replay", json={"stream": "queue:sync"})
        assert r.status_code == 200
        assert r.json()["status"] == "empty"
    finally:
        await redis.aclose()


async def test_sync_dlq_replay_rejects_unknown_stream() -> None:
    app = _sync_app(poller=_FakePoller(), redis=None)
    r = await _apost(app, "/internal/sync/dlq-replay", json={"stream": "queue:bogus"})
    assert r.status_code == 400
    assert r.json()["code"] == "validation"


async def test_sync_dlq_replay_requires_stream() -> None:
    app = _sync_app(poller=_FakePoller(), redis=None)
    r = await _apost(app, "/internal/sync/dlq-replay", json={})
    assert r.status_code == 400
    assert r.json()["code"] == "validation"
