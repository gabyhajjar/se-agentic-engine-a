"""Unit tests for se_engine.dictionary (P8-1).

Loads the REAL dictionary pack from the repo root (structure YAMLs), injects a
fake taxonomy getter (no DB), and checks conformance semantics: taxonomy
membership (single + multi-value), canonical-key patterns, fiscal-quarter
format, None-skips, unknown-table pass-through, and fail-open on an empty
taxonomy set.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from se_engine.dictionary import DictionaryValidator, load_structure

DICT_DIR = Path(__file__).resolve().parents[3] / "dictionary"

pytestmark = pytest.mark.skipif(
    not (DICT_DIR / "dictionary.yaml").is_file(),
    reason="dictionary pack not present",
)

TAXONOMIES = {
    "activity_intent": {"creation", "stage_progress", "learning"},
    "activity_type": {"demo", "workshop", "customer_meeting"},
    "be_tag": {"security", "data_center", "enterprise_networking"},
    "funnel_stage": {"1_prospect", "2_qualification", "3_proposal",
                     "4_negotiation", "5_closed_won", "6_closed_lost"},
    "forecast_category": {"pipeline", "upside", "commit", "closed"},
    "vertical": {"banking_finance", "government"},
}


def make_validator(taxonomies=None):
    structure = load_structure(DICT_DIR)
    assert structure is not None
    tax = TAXONOMIES if taxonomies is None else taxonomies

    async def get_taxonomy(name: str) -> set[str]:
        return tax.get(name, set())

    return DictionaryValidator(structure, get_taxonomy)


def valid_activity_row() -> dict:
    return {
        "activity_id": 27,
        "activity_type": "demo",
        "intent": "creation",
        "sav_id": "204551",
        "account_name": "Al Noor Banking Group",
        "be_tags": "security; data_center",
        "performed_by_email": "rashid.alfarsi@cisco.com",
        "summary": "Demo",
    }


async def test_coverage_and_unknown_table_passes():
    v = make_validator()
    assert v.covers("activities")
    assert v.covers("funnel")
    assert not v.covers("step6_demo")
    assert await v.validate_row("step6_demo", {"anything": "goes"}) == []


async def test_valid_row_is_clean():
    v = make_validator()
    assert await v.validate_row("activities", valid_activity_row()) == []


async def test_bad_single_value_taxonomy():
    v = make_validator()
    row = valid_activity_row() | {"intent": "networking_lunch"}
    violations = await v.validate_row("activities", row)
    assert any(col == "intent" and "activity_intent" in msg for col, msg in violations)


async def test_bad_multi_value_token():
    v = make_validator()
    row = valid_activity_row() | {"be_tags": "security; junk_tag"}
    violations = await v.validate_row("activities", row)
    assert any(col == "be_tags" and "junk_tag" in msg for col, msg in violations)


async def test_key_pattern_sav_id():
    v = make_validator()
    row = valid_activity_row() | {"sav_id": "TBD"}
    violations = await v.validate_row("activities", row)
    assert any(col == "sav_id" and "sav_id pattern" in msg for col, msg in violations)


async def test_email_pattern():
    v = make_validator()
    row = valid_activity_row() | {"performed_by_email": "Not An Email"}
    violations = await v.validate_row("activities", row)
    assert any(col == "performed_by_email" for col, _ in violations)


async def test_fiscal_quarter_format_on_funnel():
    v = make_validator()
    row = {
        "deal_id": "006UAE00101AAK",
        "sav_id": "204551",
        "stage": "3_proposal",
        "forecast_category": "commit",
        "fiscal_quarter": "Q4FY26",  # wrong shape
        "vertical": "banking_finance",
    }
    violations = await v.validate_row("funnel", row)
    assert any(col == "fiscal_quarter" for col, _ in violations)


async def test_none_values_are_skipped():
    v = make_validator()
    row = valid_activity_row() | {"be_tags": None, "asset_id": None}
    assert await v.validate_row("activities", row) == []


async def test_multi_value_key_column_validates_per_token():
    v = make_validator()
    good = {"event_id": "EVT-102", "event_name": "X", "event_type": "conference",
            "start_date": None, "owner_se_email": "a@x.com", "partner_led": True,
            "featured_asset_ids": "AST-101; AST-102", "status": "planned"}
    assert not any(c == "featured_asset_ids"
                   for c, _ in await v.validate_row("events", good))
    bad = good | {"featured_asset_ids": "AST-101; nope"}
    violations = await v.validate_row("events", bad)
    assert any(c == "featured_asset_ids" and "'nope'" in m for c, m in violations)


async def test_empty_taxonomy_set_fails_open():
    # If the store returns an empty set (DB blip / unseeded), taxonomy checks
    # are skipped rather than quarantining every row.
    v = make_validator(taxonomies={})
    row = valid_activity_row() | {"intent": "anything"}
    violations = await v.validate_row("activities", row)
    assert not any(col == "intent" for col, _ in violations)
