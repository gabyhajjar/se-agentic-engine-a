"""Tests for CircuitClient (moved from circuit-gateway)."""

from __future__ import annotations

import json
import re

import httpx
import pytest
import respx

from se_engine.circuit.client import CircuitClient
from se_engine.circuit.errors import ModelNotAllowed, RateLimited, Upstream
from se_engine.circuit.schemas import CompleteRequest, Message, Tool, ToolFunction
from se_engine.circuit.tokens import REDIS_KEY


def _okta_route(mock: respx.MockRouter, token: str = "tok-1") -> respx.Route:
    return mock.post(
        re.compile(r"https://okta\.test/.*")
    ).mock(return_value=httpx.Response(
        200, json={"access_token": token, "expires_in": 3600}
    ))


def _circuit_response(
    content: str = "hello",
    tool_calls: list[dict] | None = None,
    session_id: str | None = None,
    finish_reason: str = "stop",
) -> dict:
    msg: dict = {"role": "assistant", "content": content}
    if tool_calls is not None:
        msg["tool_calls"] = tool_calls
    body = {
        "choices": [{"index": 0, "message": msg, "finish_reason": finish_reason}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }
    if session_id is not None:
        body["session_id"] = session_id
    return body


@pytest.mark.asyncio
async def test_unknown_model_rejected(circuit_client: CircuitClient) -> None:
    req = CompleteRequest(
        model="not-on-list",
        messages=[Message(role="user", content="hi")],
    )
    with pytest.raises(ModelNotAllowed):
        await circuit_client.complete(req)


@pytest.mark.asyncio
async def test_happy_path_no_tools(circuit_client: CircuitClient) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _okta_route(mock)
        circuit = mock.post(
            re.compile(r"https://circuit\.test/openai/deployments/.*")
        ).mock(return_value=httpx.Response(200, json=_circuit_response("yes")))

        req = CompleteRequest(
            model="gemini-3.1-flash-lite",
            messages=[Message(role="user", content="hi")],
            session_id="sess-1",
            actor_email="alice@cisco.com",
        )
        resp = await circuit_client.complete(req)

    assert resp.message.content == "yes"
    assert resp.session_id == "sess-1"  # echoed from request
    assert resp.usage.total_tokens == 15

    # Verify the body we sent: user field has appkey + session_id + user.
    sent = circuit.calls.last.request
    sent_body = json.loads(sent.content)
    user_field = json.loads(sent_body["user"])
    assert user_field == {
        "appkey": "test-appkey",
        "session_id": "sess-1",
        "user": "alice@cisco.com",
    }
    assert "tools" not in sent_body


@pytest.mark.asyncio
async def test_happy_path_with_tools(circuit_client: CircuitClient) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _okta_route(mock)
        circuit = mock.post(
            re.compile(r"https://circuit\.test/.*")
        ).mock(return_value=httpx.Response(
            200,
            json=_circuit_response(
                content="",
                tool_calls=[
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "query_table", "arguments": "{}"},
                    }
                ],
                finish_reason="tool_calls",
            ),
        ))

        req = CompleteRequest(
            model="gemini-3.1-flash-lite",
            messages=[Message(role="user", content="hi")],
            tools=[
                Tool(function=ToolFunction(name="query_table", parameters={"type": "object"}))
            ],
        )
        resp = await circuit_client.complete(req)

    assert resp.finish_reason == "tool_calls"
    assert resp.message.tool_calls is not None
    assert resp.message.tool_calls[0]["id"] == "call_1"

    sent_body = json.loads(circuit.calls.last.request.content)
    assert sent_body["tools"][0]["function"]["name"] == "query_table"


@pytest.mark.asyncio
async def test_401_triggers_refresh_and_retry(circuit_client: CircuitClient) -> None:
    with respx.mock(assert_all_called=True) as mock:
        okta = mock.post(
            re.compile(r"https://okta\.test/.*")
        ).mock(side_effect=[
            httpx.Response(200, json={"access_token": "tok-1", "expires_in": 3600}),
            httpx.Response(200, json={"access_token": "tok-2", "expires_in": 3600}),
        ])
        circuit = mock.post(
            re.compile(r"https://circuit\.test/.*")
        ).mock(side_effect=[
            httpx.Response(401, json={"error": "expired"}),
            httpx.Response(200, json=_circuit_response("ok")),
        ])

        req = CompleteRequest(
            model="gemini-3.1-flash-lite",
            messages=[Message(role="user", content="hi")],
        )
        resp = await circuit_client.complete(req)

    assert resp.message.content == "ok"
    assert okta.call_count == 2  # initial prime + forced refresh on 401
    assert circuit.call_count == 2  # original + retry

    # Second circuit call should carry the fresh token.
    assert circuit.calls[1].request.headers["api-key"] == "tok-2"


@pytest.mark.asyncio
async def test_429_propagates_with_retry_after(
    circuit_client: CircuitClient,
) -> None:
    # Disable the in-call backoff schedule so the persistent-429 case
    # propagates immediately instead of really sleeping through ~2 min.
    circuit_client._RATE_LIMIT_BACKOFF = ()
    with respx.mock(assert_all_called=True) as mock:
        _okta_route(mock)
        mock.post(
            re.compile(r"https://circuit\.test/.*")
        ).mock(return_value=httpx.Response(
            429, headers={"Retry-After": "42"}, json={"error": "slow down"}
        ))

        req = CompleteRequest(
            model="gemini-3.1-flash-lite",
            messages=[Message(role="user", content="hi")],
        )
        with pytest.raises(RateLimited) as ei:
            await circuit_client.complete(req)
    assert ei.value.retry_after == 42


@pytest.mark.asyncio
async def test_5xx_retries_once_then_surfaces(circuit_client: CircuitClient) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _okta_route(mock)
        circuit = mock.post(
            re.compile(r"https://circuit\.test/.*")
        ).mock(side_effect=[
            httpx.Response(503, text="boom"),
            httpx.Response(503, text="boom-again"),
        ])

        req = CompleteRequest(
            model="gemini-3.1-flash-lite",
            messages=[Message(role="user", content="hi")],
        )
        with pytest.raises(Upstream):
            await circuit_client.complete(req)
    assert circuit.call_count == 2  # original + one retry


@pytest.mark.asyncio
async def test_5xx_recovers_on_retry(circuit_client: CircuitClient) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _okta_route(mock)
        mock.post(
            re.compile(r"https://circuit\.test/.*")
        ).mock(side_effect=[
            httpx.Response(502, text="bad gw"),
            httpx.Response(200, json=_circuit_response("recovered")),
        ])
        req = CompleteRequest(
            model="gemini-3.1-flash-lite",
            messages=[Message(role="user", content="hi")],
        )
        resp = await circuit_client.complete(req)
    assert resp.message.content == "recovered"


@pytest.mark.asyncio
async def test_default_model_used_when_omitted(circuit_client: CircuitClient) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _okta_route(mock)
        circuit = mock.post(
            re.compile(r"https://circuit\.test/.*")
        ).mock(return_value=httpx.Response(200, json=_circuit_response("ok")))
        req = CompleteRequest(messages=[Message(role="user", content="hi")])
        await circuit_client.complete(req)
    assert "/deployments/gemini-3.1-flash-lite/" in str(circuit.calls.last.request.url)


@pytest.mark.asyncio
async def test_session_id_echoed_from_response(circuit_client: CircuitClient) -> None:
    """If CIRCUIT returns a session_id at top level, that wins over the request value."""
    with respx.mock(assert_all_called=True) as mock:
        _okta_route(mock)
        mock.post(
            re.compile(r"https://circuit\.test/.*")
        ).mock(return_value=httpx.Response(
            200, json=_circuit_response("ok", session_id="server-issued")
        ))
        req = CompleteRequest(
            messages=[Message(role="user", content="hi")],
            session_id="client-supplied",
        )
        resp = await circuit_client.complete(req)
    assert resp.session_id == "server-issued"


@pytest.mark.asyncio
async def test_session_id_extracted_from_user_field_jsonstring(
    circuit_client: CircuitClient,
) -> None:
    """CIRCUIT's real behavior: echo session_id nested inside the `user` field
    as a JSON-encoded string. Our extractor must look there, not just at the
    top level."""
    body = _circuit_response("ok")  # no top-level session_id
    body["user"] = json.dumps(
        {
            "appkey": "test-appkey",
            "session_id": "circuit-issued-uuid-xyz",
            "user": "",
            "prompt_truncate": "yes",
        }
    )
    with respx.mock(assert_all_called=True) as mock:
        _okta_route(mock)
        mock.post(
            re.compile(r"https://circuit\.test/.*")
        ).mock(return_value=httpx.Response(200, json=body))
        req = CompleteRequest(
            messages=[Message(role="user", content="hi")],
            session_id=None,  # we send nothing
        )
        resp = await circuit_client.complete(req)
    assert resp.session_id == "circuit-issued-uuid-xyz"


@pytest.mark.asyncio
async def test_user_field_takes_precedence_over_request_session_id(
    circuit_client: CircuitClient,
) -> None:
    """If a caller supplied session_id AND CIRCUIT echoed a different one in
    the user field, the echoed (server-canonical) value wins."""
    body = _circuit_response("ok")
    body["user"] = json.dumps(
        {"appkey": "test-appkey", "session_id": "server-canonical"}
    )
    with respx.mock(assert_all_called=True) as mock:
        _okta_route(mock)
        mock.post(
            re.compile(r"https://circuit\.test/.*")
        ).mock(return_value=httpx.Response(200, json=body))
        req = CompleteRequest(
            messages=[Message(role="user", content="hi")],
            session_id="caller-supplied",
        )
        resp = await circuit_client.complete(req)
    assert resp.session_id == "server-canonical"


@pytest.mark.asyncio
async def test_malformed_user_field_falls_through_safely(
    circuit_client: CircuitClient,
) -> None:
    """If `user` is not valid JSON, we don't crash — we fall back."""
    body = _circuit_response("ok")
    body["user"] = "this-is-not-json{"
    with respx.mock(assert_all_called=True) as mock:
        _okta_route(mock)
        mock.post(
            re.compile(r"https://circuit\.test/.*")
        ).mock(return_value=httpx.Response(200, json=body))
        req = CompleteRequest(
            messages=[Message(role="user", content="hi")],
            session_id="caller-fallback",
        )
        resp = await circuit_client.complete(req)
    # Falls through to request value.
    assert resp.session_id == "caller-fallback"


@pytest.mark.asyncio
async def test_user_field_omits_none_keys(circuit_client: CircuitClient) -> None:
    """When session_id and actor_email aren't provided, the user field has only appkey."""
    await circuit_client.token_mgr.redis.set(REDIS_KEY, "tok-1")
    with respx.mock(assert_all_called=True) as mock:
        circuit = mock.post(
            re.compile(r"https://circuit\.test/.*")
        ).mock(return_value=httpx.Response(200, json=_circuit_response("ok")))
        req = CompleteRequest(messages=[Message(role="user", content="hi")])
        await circuit_client.complete(req)

    sent_body = json.loads(circuit.calls.last.request.content)
    assert json.loads(sent_body["user"]) == {"appkey": "test-appkey"}
