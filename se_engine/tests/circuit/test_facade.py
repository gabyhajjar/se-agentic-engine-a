"""Tests for the module-level CIRCUIT entry points + R4 singleton.

These replace the old circuit-gateway HTTP-route tests: there is no HTTP surface
anymore, so we test the in-process facade (``complete`` / ``complete_internal``)
and the single-client (one Okta refresh loop) guarantee instead.
"""

from __future__ import annotations

import pytest

import se_engine.circuit as se_circuit
from se_engine.circuit import client as circuit_client_mod
from se_engine.circuit.schemas import (
    CompleteRequest,
    CompleteResponse,
    Message,
    Tool,
    ToolFunction,
    Usage,
)


def _canned() -> CompleteResponse:
    return CompleteResponse(
        model="gemini-3.1-flash-lite",
        session_id="server-issued",
        message=Message(role="assistant", content="ok"),
        finish_reason="stop",
        usage=Usage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
    )


class _StubClient:
    def __init__(self) -> None:
        self.last_req: CompleteRequest | None = None

    async def complete(self, req: CompleteRequest) -> CompleteResponse:
        self.last_req = req
        return _canned()


@pytest.mark.asyncio
async def test_complete_forwards_request_as_is(monkeypatch) -> None:
    stub = _StubClient()

    async def _get() -> _StubClient:
        return stub

    monkeypatch.setattr(circuit_client_mod, "get_client", _get)

    req = CompleteRequest(
        messages=[Message(role="user", content="x")],
        session_id="s1",
        actor_email="a@b.test",
        tools=[Tool(function=ToolFunction(name="t"))],
    )
    resp = await se_circuit.complete(req)

    assert resp.message.content == "ok"
    assert stub.last_req is not None
    assert stub.last_req.session_id == "s1"
    assert stub.last_req.actor_email == "a@b.test"
    assert stub.last_req.tools is not None


@pytest.mark.asyncio
async def test_complete_internal_strips_session_actor_and_tools(monkeypatch) -> None:
    stub = _StubClient()

    async def _get() -> _StubClient:
        return stub

    monkeypatch.setattr(circuit_client_mod, "get_client", _get)

    req = CompleteRequest(
        messages=[Message(role="user", content="classify")],
        session_id="s1",
        actor_email="a@b.test",
        tools=[Tool(function=ToolFunction(name="t"))],
        tool_choice="auto",
    )
    await se_circuit.complete_internal(req)

    assert stub.last_req is not None
    assert stub.last_req.session_id is None, "complete_internal must not send a session_id"
    assert stub.last_req.actor_email is None, "complete_internal must not send an actor_email"
    assert stub.last_req.tools is None, "complete_internal must not expose tools"
    assert stub.last_req.tool_choice is None
    # the original request is untouched (we copy, not mutate)
    assert req.session_id == "s1"


@pytest.mark.asyncio
async def test_get_client_is_process_singleton_with_one_refresh_loop(monkeypatch) -> None:
    """R4: exactly one client (and one Okta refresh loop) per process."""
    monkeypatch.setenv("OKTA_CLIENT_ID", "id")
    monkeypatch.setenv("OKTA_CLIENT_SECRET", "secret")
    monkeypatch.setenv("CIRCUIT_APPKEY", "appkey")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")

    await se_circuit.reset_client()
    try:
        c1 = await se_circuit.get_client()
        c2 = await se_circuit.get_client()
        assert c1 is c2  # single instance reused
        # exactly one background refresh loop started (R4)
        assert c1.token_mgr._refresh_task is not None
    finally:
        await se_circuit.reset_client()
