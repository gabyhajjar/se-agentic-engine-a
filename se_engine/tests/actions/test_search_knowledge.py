"""Tests for search_knowledge (P8-7 R3): feature gate, closed-set collections,
role-intersection enforcement (invariant 6), vendor-call shape, graceful
failure (R3.7)."""

from __future__ import annotations

from typing import Any

import pytest

import se_engine.actions.search_knowledge as sk
from se_engine.actions.search_knowledge import (
    SearchKnowledgeInput,
    search_knowledge_handler,
)
from se_engine.ragaas.errors import Upstream
from se_engine.ragaas.renderer import CollectionSpec
from se_engine.ragaas.schemas import SearchResponse

pytestmark = pytest.mark.asyncio

SPEC = CollectionSpec(
    table="prevention_patterns",
    collection="prevention_patterns",
    pk_column="pattern_id",
    title_template="{title}",
    doc_template="{title}",
    accesslevel=["se", "se_manager"],
    doctype="prevention_pattern",
)


class FakeRuntime:
    def __init__(self, enabled: bool | Exception = True) -> None:
        self.enabled = enabled

    async def get(self, key: str) -> Any:
        if isinstance(self.enabled, Exception):
            raise self.enabled
        return self.enabled


class FakeAuthz:
    def __init__(self, roles: list[str]) -> None:
        self.roles = roles

    async def roles_for(self, email: str) -> list[str]:
        return self.roles


class FakeRagaasClient:
    def __init__(self, response: SearchResponse | Exception) -> None:
        self.response = response
        self.requests: list[Any] = []

    async def search(self, req: Any) -> SearchResponse:
        self.requests.append(req)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class Ctx:
    """Minimal ActionContext stand-in (handler touches these fields only)."""

    actor_email = "rashid.alfarsi@cisco.com"
    request_id = "req-777"
    session_id = "thread-42"
    session_factory = object()

    def __init__(self, runtime: Any, authz: Any) -> None:
        self.runtime = runtime
        self.authz = authz


@pytest.fixture
def patched(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {
        "spec": SPEC,
        "tables": ["prevention_patterns"],
        "client": FakeRagaasClient(
            SearchResponse(
                answer="Verify the staging VLAN before cutover.",
                references=["https://tenant.sharepoint.invalid/x#prevention_patterns/7"],
            )
        ),
    }

    async def load_spec(factory: Any, table: str) -> CollectionSpec | None:
        return state["spec"]

    async def list_flagged(factory: Any) -> list[str]:
        return state["tables"]

    async def get_client() -> FakeRagaasClient:
        return state["client"]

    monkeypatch.setattr(sk.ragaas_loaders, "load_spec", load_spec)
    monkeypatch.setattr(sk.ragaas_loaders, "list_flagged_tables", list_flagged)
    monkeypatch.setattr(sk, "get_ragaas_client", get_client)
    return state


INPUT = SearchKnowledgeInput(
    query="stack crash loop after upgrade — seen before?",
    collection="prevention_patterns",
)


async def test_flag_off_answers_gracefully(patched: dict[str, Any]) -> None:
    out = await search_knowledge_handler(
        Ctx(FakeRuntime(False), FakeAuthz(["se"])), INPUT  # type: ignore[arg-type]
    )
    assert out.available is False
    assert "not available" in (out.message or "")
    assert patched["client"].requests == []  # vendor never called


async def test_broken_settings_store_fails_closed(patched: dict[str, Any]) -> None:
    out = await search_knowledge_handler(
        Ctx(FakeRuntime(RuntimeError("store down")), FakeAuthz(["se"])), INPUT  # type: ignore[arg-type]
    )
    assert out.available is False
    assert patched["client"].requests == []


async def test_unknown_collection_reports_closed_set(patched: dict[str, Any]) -> None:
    patched["spec"] = None
    out = await search_knowledge_handler(
        Ctx(FakeRuntime(True), FakeAuthz(["se"])),  # type: ignore[arg-type]
        SearchKnowledgeInput(query="anything at all", collection="nope"),
    )
    assert out.available is False
    assert "Unknown or inactive collection" in (out.message or "")
    assert patched["client"].requests == []


async def test_empty_role_intersection_never_calls_vendor(patched: dict[str, Any]) -> None:
    # Invariant 6: zero matching roles → empty result, no unfiltered query.
    out = await search_knowledge_handler(
        Ctx(FakeRuntime(True), FakeAuthz(["am"])), INPUT  # type: ignore[arg-type]
    )
    assert out.available is True
    assert out.answer == "" and out.references == []
    assert patched["client"].requests == []


async def test_search_carries_filter_sessions_and_trace(patched: dict[str, Any]) -> None:
    out = await search_knowledge_handler(
        Ctx(FakeRuntime(True), FakeAuthz(["se", "be_lead"])), INPUT  # type: ignore[arg-type]
    )
    assert out.available is True
    assert out.answer.startswith("Verify the staging VLAN")
    assert out.references == ["https://tenant.sharepoint.invalid/x#prevention_patterns/7"]
    req = patched["client"].requests[0]
    # Only the INTERSECTED roles ride the filter (se ∈ accesslevel, be_lead ∉).
    assert req.filter_object == {
        "accesslevel": ["se"],
        "doctype": ["prevention_pattern"],
    }
    assert req.chat_session_id == "thread-42"
    assert req.chat_conversation_id == "thread-42"
    assert req.chat_request_id == "req-777"
    assert req.trace_id == "req-777"
    assert req.user_id == "rashid.alfarsi@cisco.com"


async def test_vendor_failure_is_graceful(patched: dict[str, Any]) -> None:
    patched["client"] = FakeRagaasClient(Upstream(503, "down"))
    out = await search_knowledge_handler(
        Ctx(FakeRuntime(True), FakeAuthz(["se"])), INPUT  # type: ignore[arg-type]
    )
    assert out.available is False
    assert "not available" in (out.message or "")
