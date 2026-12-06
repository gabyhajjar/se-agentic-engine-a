"""_json_body must read the actual body, not trust Content-Length.

A client that streams the request body (chunked Transfer-Encoding) sends a real
body with NO Content-Length header; the old gate discarded it and proceeded as
`{}` (near-blank insert / errored update). Real code: extapi.routes._json_body.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from starlette.requests import Request

from se_engine.extapi.routes import _json_body

pytestmark = pytest.mark.asyncio


def _request(body: bytes, *, content_length: bool) -> Request:
    """A Starlette Request that delivers ``body`` via the receive channel.

    ``content_length=False`` omits the Content-Length header entirely — exactly
    what a chunked/streamed client sends."""
    headers = [(b"content-type", b"application/json")]
    if content_length:
        headers.append((b"content-length", str(len(body)).encode()))
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/v1/tables/t/rows",
        "headers": headers,
        "query_string": b"",
    }
    delivered = False

    async def receive() -> dict[str, Any]:
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    return Request(scope, receive)


async def test_body_without_content_length_is_parsed() -> None:
    payload = {"case_id": "1234567", "status": "open"}
    body = json.dumps(payload).encode()
    result = await _json_body(_request(body, content_length=False))
    assert result == payload  # NOT dropped to {}


async def test_body_with_content_length_still_parses() -> None:
    payload = {"a": 1}
    result = await _json_body(_request(json.dumps(payload).encode(), content_length=True))
    assert result == payload


async def test_genuinely_empty_body_is_empty_dict() -> None:
    assert await _json_body(_request(b"", content_length=False)) == {}
    assert await _json_body(_request(b"   ", content_length=False)) == {}


async def test_malformed_body_is_400() -> None:
    resp = await _json_body(_request(b"{not json", content_length=False))
    # Not a dict → an error JSONResponse
    assert not isinstance(resp, dict)
    assert resp.status_code == 400


async def test_non_object_body_is_400() -> None:
    resp = await _json_body(_request(b"[1,2,3]", content_length=False))
    assert not isinstance(resp, dict)
    assert resp.status_code == 400
