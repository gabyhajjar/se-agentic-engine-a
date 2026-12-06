"""Route tests for GET /api/dictionary/fabric: per-key usages from the live
registry scan, minted_in resolution (natural-pk minting table vs external
minters), is_pk / multi_value flags, engine-null usages under "other", the
engines list, and the read-only/no-audit contract."""

from __future__ import annotations

import json
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

pytestmark = pytest.mark.asyncio


async def _client(env: dict[str, Any], auth: bool = True) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=env["app"]),
        base_url="http://t",
        cookies=env["auth_cookies"] if auth else None,
    )


KEY_ROWS = [
    {"name": "internal_deal_id", "pattern": r"^\d+$", "sql_type": "BIGINT",
     "minted_by": "platform", "description": "Platform-minted internal deal id."},
    {"name": "partner_id", "pattern": r"^PTR-\d{3,}$", "sql_type": "TEXT",
     "minted_by": "engine2", "description": "Partner identity."},
    {"name": "sav_id", "pattern": r"^\d{5,12}$", "sql_type": "TEXT",
     "minted_by": "sfdc", "description": "Account join key."},
    {"name": "unused_id", "pattern": r"^U-\d+$", "sql_type": "TEXT",
     "minted_by": "platform", "description": None},
]

REG_ROWS = [
    # Natural pk carrying partner_id -> the minting registry for that key.
    {"internal_name": "partners", "engine": "2-partner-acceleration",
     "pk_column": "partner_id", "pk_strategy": "natural",
     "columns": [{"name": "partner_id", "key": "partner_id"},
                 {"name": "sav_ids", "key": "sav_id", "multi_value": True}]},
    # String JSONB must be decoded defensively.
    {"internal_name": "funnel", "engine": "1-pipeline-activities-be",
     "pk_column": "deal_id", "pk_strategy": "natural",
     "columns": json.dumps([{"name": "sav_id", "key": "sav_id"},
                            {"name": "account_name", "sql_type": "TEXT"}])},
    # Surrogate pk: is_pk is true but it does NOT mint (pk_strategy != natural).
    {"internal_name": "internal_funnel", "engine": "1-pipeline-activities-be",
     "pk_column": "internal_deal_id", "pk_strategy": "surrogate_seq",
     "columns": [{"name": "internal_deal_id", "key": "internal_deal_id"}]},
    # Engine-less table: usage lands under engine "other".
    {"internal_name": "legacy", "engine": None,
     "pk_column": "row_id", "pk_strategy": "natural",
     "columns": [{"name": "sav_id", "key": "sav_id"}]},
]


async def test_fabric_requires_auth(env):
    async with await _client(env, auth=False) as c:
        resp = await c.get("/api/dictionary/fabric")
    assert resp.status_code == 401


async def test_fabric_shape(env):
    env["session_factory"].enqueue(KEY_ROWS, REG_ROWS)
    async with await _client(env) as c:
        resp = await c.get("/api/dictionary/fabric")
    assert resp.status_code == 200
    body = resp.json()
    # engines: sorted distinct non-null tags across LIVE rows (null excluded).
    assert body["engines"] == [
        "1-pipeline-activities-be", "2-partner-acceleration"
    ]
    keys = {k["name"]: k for k in body["keys"]}
    assert set(keys) == {"internal_deal_id", "partner_id", "sav_id", "unused_id"}

    partner = keys["partner_id"]
    assert partner["pattern"] == r"^PTR-\d{3,}$"
    assert partner["sql_type"] == "TEXT"
    assert partner["minted_by"] == "engine2"
    assert partner["description"] == "Partner identity."
    # Natural pk usage -> the minting registry table.
    assert partner["minted_in"] == {"table": "partners",
                                    "engine": "2-partner-acceleration"}
    assert partner["usages"] == [
        {"engine": "2-partner-acceleration", "table": "partners",
         "column": "partner_id", "multi_value": False, "is_pk": True},
    ]

    sav = keys["sav_id"]
    # Never a natural pk anywhere -> external minter, minted_in null.
    assert sav["minted_in"] is None
    assert sav["usages"] == [
        {"engine": "2-partner-acceleration", "table": "partners",
         "column": "sav_ids", "multi_value": True, "is_pk": False},
        {"engine": "1-pipeline-activities-be", "table": "funnel",
         "column": "sav_id", "multi_value": False, "is_pk": False},
        # engine null -> reported under "other".
        {"engine": "other", "table": "legacy",
         "column": "sav_id", "multi_value": False, "is_pk": False},
    ]

    internal = keys["internal_deal_id"]
    # Surrogate pk: is_pk true, but not a minting registry.
    assert internal["minted_in"] is None
    assert internal["usages"] == [
        {"engine": "1-pipeline-activities-be", "table": "internal_funnel",
         "column": "internal_deal_id", "multi_value": False, "is_pk": True},
    ]

    assert keys["unused_id"]["usages"] == []
    assert keys["unused_id"]["minted_in"] is None


async def test_fabric_empty_registry(env):
    env["session_factory"].enqueue([KEY_ROWS[1]], [])
    async with await _client(env) as c:
        resp = await c.get("/api/dictionary/fabric")
    assert resp.status_code == 200
    body = resp.json()
    assert body["engines"] == []
    assert body["keys"][0]["usages"] == []
    assert body["keys"][0]["minted_in"] is None


async def test_fabric_does_not_audit(env):
    env["session_factory"].enqueue([], [])
    async with await _client(env) as c:
        resp = await c.get("/api/dictionary/fabric",
                           headers={"X-Request-ID": "01FABRIC_GET"})
    assert resp.status_code == 200
    assert [r for r in env["audit"].rows
            if r.get("request_id") == "01FABRIC_GET"] == []
