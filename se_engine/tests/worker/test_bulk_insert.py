"""POST /internal/bulk-insert (Lane L): batch validated inserts, all-or-nothing.

Pure route tests on a bare FastAPI app (the test_routes.py pattern): the DB is a
fake session factory that records every executed statement — including the
advisory-lock SQL ``next_surrogate_pk`` runs — and simulates read-your-own-writes
for the in-transaction ``max(pk)`` reads, so surrogate ids stay dense across the
batch exactly like the chat inserter's locking contract.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import fakeredis.aioredis
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.sql.dml import Insert as SAInsert

from se_engine.secure_query import RegistryEntry, TableColumnSpec, TableRegistry
from se_engine.worker.routes import router


# ── fakes ────────────────────────────────────────────────────────────────────


class _FakeAudit:
    """The fire-and-forget breadcrumb writer (denials / error summaries)."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def write(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)

    def actions(self) -> list[str]:
        return [c["action"] for c in self.calls]


class _FakeAuthz:
    def __init__(self, allow: bool = True) -> None:
        self.allow = allow
        self.calls: list[tuple[str, str, str]] = []

    async def allows(self, email: str, verb: str, resource: str) -> bool:
        self.calls.append((email, verb, resource))
        return self.allow


class _StubRegistry(TableRegistry):
    """Real TableRegistry (so reflect_table/build_insert work) with seeded
    entries and a no-op refresh (no DB)."""

    def __init__(self, entries: dict[str, RegistryEntry]) -> None:
        super().__init__()
        self._by_internal = dict(entries)
        self.refreshes = 0

    async def refresh(self, db: Any) -> None:  # type: ignore[override]
        self.refreshes += 1


class _FakeValidator:
    """Runtime dictionary validator stand-in: flags stage='bad'."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def validate_row(
        self, table: str, values: dict[str, Any]
    ) -> list[tuple[str, str]]:
        self.calls.append((table, dict(values)))
        if values.get("stage") == "bad":
            return [("stage", "'bad' not in taxonomy funnel_stage")]
        return []


class _Result:
    def __init__(self, scalar: Any = None) -> None:
        self._scalar = scalar

    def scalar_one(self) -> Any:
        return self._scalar


class _TxStore:
    """Shared across sessions from one factory: records the whole transaction."""

    def __init__(self, base_max: int = 0) -> None:
        self.base_max = base_max
        self.sql: list[str] = []
        self.lock_keys: list[str] = []
        self.insert_values: list[dict[str, Any]] = []
        self.audit_rows: list[dict[str, Any]] = []
        self.commits = 0


class _FakeSession:
    def __init__(self, store: _TxStore) -> None:
        self.s = store

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *a: Any) -> None:
        return None

    async def commit(self) -> None:
        self.s.commits += 1

    async def execute(self, stmt: Any, params: Any = None) -> _Result:
        sql = str(stmt)
        self.s.sql.append(sql)
        if "pg_advisory_xact_lock" in sql:
            self.s.lock_keys.append(params["key"])
            return _Result()
        if "audit.events" in sql:
            self.s.audit_rows.append(dict(params))
            return _Result()
        if isinstance(stmt, SAInsert):
            self.s.insert_values.append(dict(stmt.compile().params))
            return _Result()
        if "max(" in sql:
            # Read-your-own-writes: uncommitted inserts ARE visible in-tx.
            return _Result(self.s.base_max + len(self.s.insert_values))
        return _Result()


class _FakeFactory:
    def __init__(self, store: _TxStore) -> None:
        self.store = store

    def __call__(self) -> _FakeSession:
        return _FakeSession(self.store)


# ── registry entries ─────────────────────────────────────────────────────────


def _entry(
    name: str, pk: str, columns: list[TableColumnSpec], pk_strategy: str = "natural"
) -> RegistryEntry:
    return RegistryEntry(
        id=1, internal_name=name, pk_column=pk, columns=columns,
        sharepoint_file_id=f"file-{name}", sharepoint_path=f"/x/{name}.xlsx",
        sheet_name="Sheet1", last_seen_etag=None, last_synced_at=None,
        status="live", pk_strategy=pk_strategy,
    )


MEMBERS = _entry(
    "members", "member_id",
    [
        TableColumnSpec(name="member_id", sql_type="TEXT", nullable=False),
        TableColumnSpec(name="stage", sql_type="TEXT", nullable=True),
    ],
)

IDEAS = _entry(
    "ideas", "idea_id",
    [
        TableColumnSpec(name="idea_id", sql_type="BIGINT", nullable=False),
        TableColumnSpec(name="title", sql_type="TEXT", nullable=False),
    ],
    pk_strategy="surrogate_seq",
)


# ── app wiring ───────────────────────────────────────────────────────────────


def _bulk_app(
    *,
    store: _TxStore | None = None,
    redis: Any = None,
    allow: bool = True,
) -> tuple[FastAPI, _TxStore, _FakeAudit, _FakeAuthz, _StubRegistry]:
    app = FastAPI()
    app.include_router(router)
    store = store or _TxStore(base_max=5)
    audit = _FakeAudit()
    authz = _FakeAuthz(allow=allow)
    registry = _StubRegistry({"members": MEMBERS, "ideas": IDEAS})
    app.state.session_factory = _FakeFactory(store)
    app.state.table_registry = registry
    app.state.authz = authz
    app.state.audit = audit
    app.state.redis = redis
    app.state.settings = SimpleNamespace(REDIS_STREAM_WRITEBACK_MAXLEN=10_000)
    app.state.dictionary_validator = _FakeValidator()
    return app, store, audit, authz, registry


async def _apost(app: FastAPI, json: dict[str, Any]):  # type: ignore[no-untyped-def]
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        return await c.post("/internal/bulk-insert", json=json)


async def _writeback_entries(redis: Any) -> list[dict[str, str]]:
    out = []
    for _eid, raw in await redis.xrange("queue:writeback"):
        out.append({k.decode(): v.decode() for k, v in raw.items()})
    return out


# ── happy path: pks assigned, per-row writeback, ONE audit row ───────────────


async def test_bulk_insert_happy_path_surrogate() -> None:
    redis = fakeredis.aioredis.FakeRedis()
    app, store, audit, authz, registry = _bulk_app(redis=redis)
    try:
        r = await _apost(app, {
            "table": "ideas",
            "rows": [{"title": "A"}, {"title": "B"}, {"title": "C"}],
            "actor_email": "gaby@cisco.com",
            "request_id": "req-bulk-1",
        })
        assert r.status_code == 200
        body = r.json()
        # Dense surrogate ids continuing from max=5, assigned in-transaction.
        assert body == {"result": "ok", "rows": 3, "pks": [6, 7, 8]}

        # Registry refreshed; authz re-checked processor-style (verb-suffixed).
        assert registry.refreshes == 1
        assert authz.calls == [("gaby@cisco.com", "write", "table:ideas:write")]

        # Three INSERTs + ONE audit row, committed together (single commit).
        assert len(store.insert_values) == 3
        assert [v["idea_id"] for v in store.insert_values] == [6, 7, 8]
        assert all("_row_hash" in v for v in store.insert_values)
        assert store.commits == 1
        assert len(store.audit_rows) == 1
        a = store.audit_rows[0]
        assert a["action"] == "bulk_insert"
        assert a["result"] == "ok"
        assert a["request_id"] == "req-bulk-1"
        assert '"pks": [6, 7, 8]' in a["payload"]
        # No extra fire-and-forget breadcrumb on success — the tx row is THE row.
        assert audit.actions() == []

        # One writeback event PER ROW, after commit, carrying the assigned pk.
        events = await _writeback_entries(redis)
        assert len(events) == 3
        assert {e["op"] for e in events} == {"insert"}
        assert {e["table"] for e in events} == {"ideas"}
        assert ['"idea_id": 6' in events[0]["row"],
                '"idea_id": 7' in events[1]["row"],
                '"idea_id": 8' in events[2]["row"]] == [True, True, True]
        assert {e["request_id"] for e in events} == {"req-bulk-1"}
    finally:
        await redis.aclose()


async def test_bulk_insert_reuses_chat_inserter_advisory_lock() -> None:
    redis = fakeredis.aioredis.FakeRedis()
    app, store, _audit, _authz, _reg = _bulk_app(redis=redis)
    try:
        r = await _apost(app, {
            "table": "ideas",
            "rows": [{"title": "A"}, {"title": "B"}],
            "actor_email": "gaby@cisco.com",
        })
        assert r.status_code == 200
        # The SAME advisory-lock SQL + key the chat inserter
        # (secure_query.next_surrogate_pk) takes — once per assigned pk.
        lock_sql = [s for s in store.sql if "pg_advisory_xact_lock" in s]
        assert len(lock_sql) == 2
        assert all("hashtext" in s for s in lock_sql)
        assert store.lock_keys == ["data.ideas:pk", "data.ideas:pk"]
    finally:
        await redis.aclose()


async def test_bulk_insert_natural_pk_uses_caller_keys_no_lock() -> None:
    redis = fakeredis.aioredis.FakeRedis()
    app, store, _audit, _authz, _reg = _bulk_app(redis=redis)
    try:
        r = await _apost(app, {
            "table": "members",
            "rows": [{"member_id": "M1"}, {"member_id": "M2", "stage": "active"}],
            "actor_email": "gaby@cisco.com",
        })
        assert r.status_code == 200
        assert r.json()["pks"] == ["M1", "M2"]
        assert store.lock_keys == []  # natural keys: no surrogate assignment
        assert len(await _writeback_entries(redis)) == 2
    finally:
        await redis.aclose()


# ── dry_run: validate everything, write NOTHING ──────────────────────────────


async def test_bulk_insert_dry_run_writes_nothing() -> None:
    redis = fakeredis.aioredis.FakeRedis()
    app, store, audit, _authz, _reg = _bulk_app(redis=redis)
    try:
        r = await _apost(app, {
            "table": "ideas",
            "rows": [{"title": "A"}, {"title": "B"}],
            "dry_run": True,
        })
        assert r.status_code == 200
        assert r.json() == {"result": "dry_run", "rows": 2, "valid": 2, "errors": []}
        assert store.insert_values == []
        assert store.commits == 0
        assert store.audit_rows == []
        assert audit.actions() == []
        assert await redis.xlen("queue:writeback") == 0
    finally:
        await redis.aclose()


async def test_bulk_insert_dry_run_reports_per_row_errors() -> None:
    app, store, _audit, _authz, _reg = _bulk_app()
    r = await _apost(app, {
        "table": "members",
        "rows": [
            {"member_id": "M1"},                 # ok
            {"member_id": "M2", "bogus": 1},     # unknown column
            {"stage": "active"},                 # missing required pk
            {"member_id": "M4", "stage": "bad"}, # dictionary violation
        ],
        "dry_run": True,
    })
    assert r.status_code == 200
    body = r.json()
    assert body["result"] == "dry_run"
    assert body["rows"] == 4
    assert body["valid"] == 1
    assert [e["row"] for e in body["errors"]] == [1, 2, 3]
    assert "unknown columns" in body["errors"][0]["message"]
    assert "missing required column member_id" in body["errors"][1]["message"]
    assert body["errors"][2]["column"] == "stage"
    assert body["errors"][2]["message"].startswith("dictionary:")
    assert store.insert_values == [] and store.commits == 0


# ── caps / authz / unknown table ─────────────────────────────────────────────


async def test_bulk_insert_caps_rows_at_200() -> None:
    app, store, _audit, _authz, _reg = _bulk_app()
    r = await _apost(app, {
        "table": "members",
        "rows": [{"member_id": f"M{i}"} for i in range(201)],
    })
    assert r.status_code == 400
    assert r.json()["code"] == "validation"
    assert "200" in r.json()["message"]
    assert store.sql == []  # rejected before any DB access


async def test_bulk_insert_requires_rows() -> None:
    app, _store, _audit, _authz, _reg = _bulk_app()
    r = await _apost(app, {"table": "members", "rows": []})
    assert r.status_code == 400
    assert r.json()["code"] == "validation"


async def test_bulk_insert_unknown_table_404() -> None:
    app, store, _audit, _authz, _reg = _bulk_app()
    r = await _apost(app, {"table": "nope", "rows": [{"x": 1}]})
    assert r.status_code == 404
    assert r.json()["code"] == "not_found"
    assert store.insert_values == []


async def test_bulk_insert_authz_denied_403_nothing_written() -> None:
    redis = fakeredis.aioredis.FakeRedis()
    app, store, audit, authz, _reg = _bulk_app(redis=redis, allow=False)
    try:
        r = await _apost(app, {
            "table": "members",
            "rows": [{"member_id": "M1"}],
            "actor_email": "mallory@cisco.com",
        })
        assert r.status_code == 403
        assert r.json()["code"] == "denied"
        assert authz.calls == [("mallory@cisco.com", "write", "table:members:write")]
        # Denial breadcrumb, nothing inserted, no writeback.
        assert audit.actions() == ["bulk_insert_denied"]
        assert audit.calls[0]["result"] == "denied"
        assert store.insert_values == [] and store.commits == 0
        assert await redis.xlen("queue:writeback") == 0
    finally:
        await redis.aclose()


# ── per-row failures: 422, all-or-nothing ────────────────────────────────────


async def test_bulk_insert_row_errors_422_nothing_written() -> None:
    redis = fakeredis.aioredis.FakeRedis()
    app, store, audit, _authz, _reg = _bulk_app(redis=redis)
    try:
        r = await _apost(app, {
            "table": "members",
            "rows": [
                {"member_id": "M1", "stage": "active"},  # valid
                {"member_id": "M2", "stage": "bad"},     # dictionary violation
                {"member_id": "M1"},                     # duplicate pk in batch
            ],
            "actor_email": "gaby@cisco.com",
        })
        assert r.status_code == 422
        body = r.json()
        assert body["result"] == "error"
        assert body["rows"] == 3
        assert body["valid"] == 1
        errs = {e["row"]: e for e in body["errors"]}
        assert errs[1]["column"] == "stage"
        assert errs[1]["message"] == "dictionary: 'bad' not in taxonomy funnel_stage"
        assert errs[2]["column"] == "member_id"
        assert "duplicate" in errs[2]["message"]
        # ALL-OR-NOTHING: the valid row was not written either.
        assert store.insert_values == []
        assert store.commits == 0
        assert store.audit_rows == []  # no in-tx audit — nothing mutated
        assert await redis.xlen("queue:writeback") == 0
        # Fire-and-forget error breadcrumb carries the summary.
        assert audit.actions() == ["bulk_insert"]
        assert audit.calls[0]["result"] == "error"
        assert audit.calls[0]["payload"]["error_count"] == 2
    finally:
        await redis.aclose()


async def test_bulk_insert_coercion_error_reported_with_row_index() -> None:
    app, _store, _audit, _authz, _reg = _bulk_app()
    r = await _apost(app, {
        "table": "ideas",
        # BIGINT surrogate pk supplied explicitly but uncoercible title type is
        # fine — break idea_id instead.
        "rows": [{"idea_id": "not-a-number", "title": "T"}],
    })
    assert r.status_code == 422
    (err,) = r.json()["errors"]
    assert err["row"] == 0
    assert "idea_id" in err["message"]
