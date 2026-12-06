"""WebexRooms helper + the adapter's /internal/webex/rooms routes.

The helper is exercised against a fake HTTP layer (scripted per method+path);
the routes against a bare FastAPI app with stubbed ``app.state`` — no real
Webex, no lifespan.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from se_engine.adapter.config import Settings
from se_engine.adapter.errors import WebexSendError
from se_engine.adapter.routes import router
from se_engine.adapter.webex_rooms import WebexRooms


def _settings() -> Settings:
    return Settings(_env_file=None, WEBEX_BOT_TOKEN="t", WEBEX_BOT_ID="BOT")


class _FakeResponse:
    def __init__(self, status_code: int, body: dict[str, Any] | None = None) -> None:
        self.status_code = status_code
        self._body = body or {}
        self.text = str(self._body)

    def json(self) -> dict[str, Any]:
        return self._body


class _FakeHttp:
    """Scripted responses keyed on (method, path). A list value is consumed
    one response per call (for retry tests); a single response repeats."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], Any] = {}
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []

    async def request(self, method: str, url: str, json: dict[str, Any] | None = None):
        self.calls.append((method, url, json))
        scripted = self.routes[(method, url)]
        if isinstance(scripted, list):
            resp = scripted.pop(0)
        else:
            resp = scripted
        if isinstance(resp, Exception):
            raise resp
        return resp

    async def aclose(self) -> None:
        pass


@pytest.fixture
def http() -> _FakeHttp:
    return _FakeHttp()


@pytest.fixture
def rooms(http: _FakeHttp) -> WebexRooms:
    r = WebexRooms(_settings())
    r._http = http  # type: ignore[assignment]
    return r


# ────────── create_room ──────────


async def test_create_room_happy_path(rooms, http) -> None:
    http.routes[("POST", "/rooms")] = _FakeResponse(200, {"id": "R1", "title": "War room"})
    http.routes[("POST", "/memberships")] = _FakeResponse(200, {"id": "M1"})
    out = await rooms.create_room("War room", ["a@x.test", "b@x.test", "a@x.test"])
    assert out == {
        "room_id": "R1",
        "title": "War room",
        "added": ["a@x.test", "b@x.test"],  # deduped, order preserved
        "failed": [],
    }
    membership_calls = [c for c in http.calls if c[1] == "/memberships"]
    assert [c[2]["personEmail"] for c in membership_calls] == ["a@x.test", "b@x.test"]
    assert all(c[2]["roomId"] == "R1" for c in membership_calls)


async def test_membership_4xx_skipped_not_fatal(rooms, http) -> None:
    """The fictional pilot cast has no Webex accounts — a 4xx on a membership
    must be recorded and skipped, never abort the room."""
    http.routes[("POST", "/rooms")] = _FakeResponse(200, {"id": "R1"})
    http.routes[("POST", "/memberships")] = [
        _FakeResponse(200, {}),
        _FakeResponse(404, {"message": "Failed to lookup person"}),
        _FakeResponse(200, {}),
    ]
    out = await rooms.create_room("T", ["real@x.test", "ghost@x.test", "also@x.test"])
    assert out["added"] == ["real@x.test", "also@x.test"]
    assert out["failed"] == [
        {"email": "ghost@x.test", "status": 404, "reason": "Failed to lookup person"}
    ]


async def test_membership_409_counts_as_added(rooms, http) -> None:
    http.routes[("POST", "/rooms")] = _FakeResponse(200, {"id": "R1"})
    http.routes[("POST", "/memberships")] = _FakeResponse(409, {"message": "already a member"})
    out = await rooms.create_room("T", ["dup@x.test"])
    assert out["added"] == ["dup@x.test"]
    assert out["failed"] == []


async def test_room_creation_failure_raises(rooms, http) -> None:
    http.routes[("POST", "/rooms")] = _FakeResponse(400, {"message": "bad title"})
    with pytest.raises(WebexSendError):
        await rooms.create_room("T", ["a@x.test"])
    assert not any(c[1] == "/memberships" for c in http.calls)


async def test_room_creation_5xx_not_retried(rooms, http) -> None:
    """Room creation is NON-idempotent: a retry after a lost response would
    mint a second, orphaned room — so 5xx raises on the first attempt."""
    http.routes[("POST", "/rooms")] = [
        _FakeResponse(503, {}),
        _FakeResponse(200, {"id": "R1"}),
    ]
    with pytest.raises(WebexSendError):
        await rooms.create_room("T", [])
    assert len([c for c in http.calls if c[1] == "/rooms"]) == 1


# ────────── delete_room ──────────


async def test_delete_room_true_on_2xx(rooms, http) -> None:
    http.routes[("DELETE", "/rooms/R1")] = _FakeResponse(204)
    assert await rooms.delete_room("R1") is True


async def test_delete_room_404_is_idempotent_false(rooms, http) -> None:
    http.routes[("DELETE", "/rooms/GONE")] = _FakeResponse(404)
    assert await rooms.delete_room("GONE") is False


async def test_delete_room_other_4xx_raises(rooms, http) -> None:
    http.routes[("DELETE", "/rooms/R1")] = _FakeResponse(403, {"message": "not yours"})
    with pytest.raises(WebexSendError):
        await rooms.delete_room("R1")


# ────────── routes ──────────


class _RecordingAudit:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def write(self, **kw: Any) -> None:
        self.rows.append(kw)

    async def aclose(self) -> None:
        pass


class _StubRooms:
    def __init__(self) -> None:
        self.create_result: dict[str, Any] = {
            "room_id": "R1",
            "title": "T",
            "added": ["a@x.test"],
            "failed": [{"email": "ghost@x.test", "status": 404, "reason": "no user"}],
        }
        self.create_error: Exception | None = None
        self.deleted = True
        self.calls: list[tuple[str, Any]] = []

    async def create_room(self, title: str, member_emails: list[str]) -> dict[str, Any]:
        self.calls.append(("create", (title, member_emails)))
        if self.create_error is not None:
            raise self.create_error
        return self.create_result

    async def delete_room(self, room_id: str) -> bool:
        self.calls.append(("delete", room_id))
        return self.deleted


@pytest.fixture
def client_state() -> tuple[TestClient, _StubRooms, _RecordingAudit]:
    app = FastAPI()
    app.include_router(router)
    stub = _StubRooms()
    audit = _RecordingAudit()
    app.state.rooms = stub
    app.state.audit = audit
    return TestClient(app, raise_server_exceptions=False), stub, audit


def test_create_route_returns_room_dict_and_audits(client_state) -> None:
    client, stub, audit = client_state
    resp = client.post(
        "/internal/webex/rooms",
        json={"title": "T", "member_emails": ["a@x.test", "ghost@x.test"]},
    )
    assert resp.status_code == 200
    assert resp.json() == stub.create_result
    assert stub.calls == [("create", ("T", ["a@x.test", "ghost@x.test"]))]
    [row] = audit.rows
    assert row["action"] == "webex_room_created"
    assert row["result"] == "ok"
    assert row["payload"]["room_id"] == "R1"
    assert row["payload"]["added"] == ["a@x.test"]
    assert row["payload"]["failed"][0]["email"] == "ghost@x.test"


def test_create_route_rejects_empty_title(client_state) -> None:
    client, stub, audit = client_state
    resp = client.post("/internal/webex/rooms", json={"title": "   ", "member_emails": []})
    assert resp.status_code == 400
    assert stub.calls == []
    assert audit.rows == []


def test_create_route_rejects_unknown_fields(client_state) -> None:
    client, _, _ = client_state
    resp = client.post("/internal/webex/rooms", json={"title": "T", "bogus": 1})
    assert resp.status_code == 422


def test_create_route_webex_failure_is_502_with_error_audit(client_state) -> None:
    client, stub, audit = client_state
    stub.create_error = WebexSendError(400, "bad title")
    resp = client.post("/internal/webex/rooms", json={"title": "T", "member_emails": []})
    assert resp.status_code == 502
    [row] = audit.rows
    assert row["action"] == "webex_room_created"
    assert row["result"] == "error"


def test_delete_route_true_and_false(client_state) -> None:
    client, stub, audit = client_state
    resp = client.delete("/internal/webex/rooms/R1")
    assert resp.status_code == 200
    assert resp.json() == {"deleted": True}

    stub.deleted = False
    resp = client.delete("/internal/webex/rooms/GONE")
    assert resp.status_code == 200
    assert resp.json() == {"deleted": False}

    assert [r["action"] for r in audit.rows] == ["webex_room_deleted", "webex_room_deleted"]
    assert [r["payload"]["deleted"] for r in audit.rows] == [True, False]
