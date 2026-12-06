"""Tests for the module-level MS Graph entry points + R4 singleton.

These replace the old sharepoint-gateway HTTP-route tests: there is no HTTP
surface anymore, so we test the in-process facade delegation and the
single-limiter / single-token-loop (R4) guarantee instead.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import se_engine.sharepoint as se_sp
from se_engine.sharepoint import facade as sp_facade
from se_engine.sharepoint.schemas import (
    AppendRowRequest,
    AppendRowResponse,
    FileInfo,
)


@pytest.mark.asyncio
async def test_module_fns_delegate_to_facade(monkeypatch) -> None:
    captured: dict[str, object] = {}

    class _Reads:
        async def get_metadata(self, file_id: str, request_id: str | None = None) -> FileInfo:
            captured["meta"] = (file_id, request_id)
            return FileInfo(id=file_id, name="X.xlsx", path="/X.xlsx", etag="e1")

    class _Writes:
        async def append_row(self, file_id, req, request_id=None) -> AppendRowResponse:
            captured["append"] = (file_id, req, request_id)
            return AppendRowResponse(ok=True, row_number=7)

    stub = SimpleNamespace(reads=_Reads(), writes=_Writes())

    async def _get() -> SimpleNamespace:
        return stub

    monkeypatch.setattr(sp_facade, "get_facade", _get)

    info = await se_sp.get_metadata("F1", request_id="r1")
    assert info.id == "F1" and info.etag == "e1"
    assert captured["meta"] == ("F1", "r1")

    resp = await se_sp.append_row("F1", AppendRowRequest(sheet="Sheet1", row={"a": 1}), request_id="r2")
    assert resp.row_number == 7
    file_id, req, request_id = captured["append"]  # type: ignore[misc]
    assert file_id == "F1" and request_id == "r2" and req.row == {"a": 1}


@pytest.mark.asyncio
async def test_get_facade_is_process_singleton(monkeypatch) -> None:
    """R4: exactly one GraphLimiter + one Graph token refresh loop per process."""
    monkeypatch.setenv("GRAPH_TENANT_ID", "t")
    monkeypatch.setenv("GRAPH_CLIENT_ID", "c")
    monkeypatch.setenv("GRAPH_CLIENT_SECRET", "s")
    monkeypatch.setenv("SHAREPOINT_SITE_ID", "site-1")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")

    await se_sp.reset_facade()
    try:
        f1 = await se_sp.get_facade()
        f2 = await se_sp.get_facade()
        assert f1 is f2  # single facade reused
        assert f1.limiter is f2.limiter  # one global limiter (R4)
        assert f1.token_mgr._refresh_task is not None  # one refresh loop (R4)
    finally:
        await se_sp.reset_facade()
