"""Tests for the RagaasClient transport + envelope handling (P8-7 R1.1)."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from se_engine.ragaas.client import RagaasClient
from se_engine.ragaas.errors import AuthError, IngestRejected, RateLimited, Upstream
from se_engine.ragaas.schemas import IngestDocument, IngestMetadata, SearchRequest
from se_engine.ragaas.tokens import REDIS_KEYS

OK_ENVELOPE = {"errorCode": "0", "status": "success", "errorMessage": ""}


def make_doc(**over: object) -> IngestDocument:
    base: dict[str, object] = {
        "action": "add",
        "user_id": "tester@cisco.com",
        "id": "se-engine://prevention_patterns/7",
        "url": "https://tenant.sharepoint.invalid/sites/se/wb.xlsx#prevention_patterns/7",
        "text": "Symptom: fictional. Prevention: fictional.",
        "lastupdateddate": "2026-07-15",
        "additional_metadata": IngestMetadata(title="Pattern 7"),
    }
    base.update(over)
    return IngestDocument.model_validate(base)


async def prime_tokens(client: RagaasClient) -> None:
    await client.ingest_tokens.redis.set(REDIS_KEYS["ingest"], "tok-ingest")
    await client.search_tokens.redis.set(REDIS_KEYS["search"], "tok-search")


@pytest.mark.asyncio
async def test_ingest_sends_documented_shape(ragaas_client: RagaasClient) -> None:
    await prime_tokens(ragaas_client)
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json=OK_ENVELOPE)

    with respx.mock() as mock:
        mock.post(ragaas_client.settings.RAGAAS_INGEST_URL).mock(side_effect=handler)
        await ragaas_client.ingest(make_doc())

    body = captured["body"]
    headers = captured["headers"]
    assert body["api_key"] == "test-tenant"
    assert body["action"] == "add"
    assert body["additional_metadata"]["title"] == "Pattern 7"
    assert body["additional_metadata"]["status"] == "active"
    assert headers["authorization"] == "Bearer tok-ingest"
    assert headers["client-id"] == "test-ingest-id"  # A4: documented ingest header


@pytest.mark.asyncio
async def test_ingest_error_envelope_raises_rejected(ragaas_client: RagaasClient) -> None:
    await prime_tokens(ragaas_client)
    with respx.mock() as mock:
        mock.post(ragaas_client.settings.RAGAAS_INGEST_URL).mock(
            return_value=httpx.Response(
                200,
                json={"errorCode": 110, "status": "error",
                      "errorMessage": "Invalid request - check Ingest API Key."},
            )
        )
        with pytest.raises(IngestRejected) as exc:
            await ragaas_client.ingest(make_doc())
    assert exc.value.error_code == "110"


@pytest.mark.asyncio
async def test_401_forces_one_refresh_then_autherror(ragaas_client: RagaasClient) -> None:
    await prime_tokens(ragaas_client)
    with respx.mock() as mock:
        mock.post(ragaas_client.settings.RAGAAS_SSO_TOKEN_URL).mock(
            return_value=httpx.Response(200, json={"access_token": "tok-fresh"})
        )
        mock.post(ragaas_client.settings.RAGAAS_INGEST_URL).mock(
            return_value=httpx.Response(401, json={"fault": "jwt"})
        )
        with pytest.raises(AuthError):
            await ragaas_client.ingest(make_doc())


@pytest.mark.asyncio
async def test_429_maps_to_rate_limited(ragaas_client: RagaasClient) -> None:
    await prime_tokens(ragaas_client)
    with respx.mock() as mock:
        mock.post(ragaas_client.settings.RAGAAS_INGEST_URL).mock(
            return_value=httpx.Response(429, headers={"Retry-After": "7"}, text="slow down")
        )
        with pytest.raises(RateLimited) as exc:
            await ragaas_client.ingest(make_doc())
    assert exc.value.retry_after == 7


@pytest.mark.asyncio
async def test_5xx_retries_once_then_upstream(ragaas_client: RagaasClient) -> None:
    await prime_tokens(ragaas_client)
    with respx.mock() as mock:
        route = mock.post(ragaas_client.settings.RAGAAS_INGEST_URL).mock(
            return_value=httpx.Response(503, text="unavailable")
        )
        with pytest.raises(Upstream):
            await ragaas_client.ingest(make_doc())
    assert route.call_count == 2


@pytest.mark.asyncio
async def test_delete_needs_only_id(ragaas_client: RagaasClient) -> None:
    await prime_tokens(ragaas_client)
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json=OK_ENVELOPE)

    with respx.mock() as mock:
        mock.post(ragaas_client.settings.RAGAAS_INGEST_URL).mock(side_effect=handler)
        await ragaas_client.delete("se-engine://win_stories/9", "worker")

    body = captured["body"]
    assert body == {
        "api_key": "test-tenant",
        "action": "delete",
        "user_id": "worker",
        "id": "se-engine://win_stories/9",
    }


@pytest.mark.asyncio
async def test_ingest_status_parses_ledger(ragaas_client: RagaasClient) -> None:
    await prime_tokens(ragaas_client)
    ledger = [
        {"docid": "se-engine://prevention_patterns/1", "action": "add",
         "error_status": "", "status": "Ingestion_process_started"},
        {"docid": "se-engine://prevention_patterns/2", "action": "add",
         "error_status": "", "status": "update completed"},
    ]
    with respx.mock() as mock:
        mock.post(ragaas_client.settings.status_url).mock(
            return_value=httpx.Response(200, json=ledger)
        )
        docs = await ragaas_client.ingest_status()
    assert [d.docid for d in docs] == [
        "se-engine://prevention_patterns/1",
        "se-engine://prevention_patterns/2",
    ]
    assert docs[1].status == "update completed"


@pytest.mark.asyncio
async def test_search_maps_fields_and_parses_response(ragaas_client: RagaasClient) -> None:
    await prime_tokens(ragaas_client)
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        captured["auth"] = request.headers["authorization"]
        return httpx.Response(200, json={
            "output_text": "The fictional answer.",
            "reference_urls": ["https://tenant.sharepoint.invalid/x#t/1"],
            "chat_request_id": "r1", "chat_session_id": "s1",
            "errorCode": "", "status": "success", "errorMessage": "",
        })

    with respx.mock() as mock:
        mock.post(ragaas_client.settings.RAGAAS_CHAT_URL).mock(side_effect=handler)
        resp = await ragaas_client.search(SearchRequest(
            query="what is fictional?",
            user_id="tester@cisco.com",
            filter_object={"accesslevel": ["se", "se_manager"]},
            trace_id="req-01ABC",
            max_solutions=3,
            custom_system_prompt="You are the prevention-pattern coach.",
        ))

    body = captured["body"]
    assert captured["auth"] == "Bearer tok-search"
    assert body["api_key"] == "test-tenant-key"
    assert body["filter_object"] == {"accesslevel": ["se", "se_manager"]}
    assert body["trace_id"] == "req-01ABC"  # A4: request_id correlation
    assert body["maxSolutionsCount"] == 3
    assert body["custom_system_prompt"] == "You are the prevention-pattern coach."
    assert resp.answer == "The fictional answer."
    assert resp.references == ["https://tenant.sharepoint.invalid/x#t/1"]
    assert resp.chat_session_id == "s1"
