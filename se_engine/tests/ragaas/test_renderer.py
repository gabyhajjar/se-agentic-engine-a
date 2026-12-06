"""Tests for row → document rendering (P8-7 R1.1/R2.1)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from se_engine.ragaas.renderer import CollectionSpec, doc_id, render_document
from se_engine.ragaas.schemas import IngestDocument, IngestMetadata

SPEC = CollectionSpec(
    table="prevention_patterns",
    collection="prevention_patterns",
    pk_column="pattern_id",
    title_template="{title}",
    doc_template="# {title}\n\nSymptom: {symptom}\nDetect early: {early_signal}\nPrevention: {prevention_note}",
    description_template="Prevention pattern {pattern_id} ({category})",
    accesslevel=["se", "am", "be_lead", "cx_lead", "se_manager"],
    doctype="prevention_pattern",
    workbook_url="https://tenant.sharepoint.invalid/sites/se/CX_TAC_Governance.xlsx",
)

ROW = {
    "pattern_id": 7,
    "title": "Staging VLAN mismatch",
    "symptom": "cutover fails on first packet",
    "early_signal": "trunk config drift in staging",
    "prevention_note": "verify staging VLAN before cutover",
    "category": "configuration",
    "_ingested_at": datetime(2026, 7, 15, 9, 30, tzinfo=timezone.utc),
}


def test_render_produces_documented_shape() -> None:
    doc = render_document(SPEC, ROW, "worker")
    assert doc.action == "add"
    assert doc.id == "se-engine://prevention_patterns/7"
    assert doc.url == (
        "https://tenant.sharepoint.invalid/sites/se/CX_TAC_Governance.xlsx"
        "#prevention_patterns/7"
    )
    assert doc.lastupdateddate == "2026-07-15"
    assert "verify staging VLAN" in (doc.text or "")
    md = doc.additional_metadata
    assert md is not None
    assert md.title == "Staging VLAN mismatch"  # title REQUIRED (R0b)
    assert md.source == doc.url
    assert md.status == "active"
    assert md.accesslevel == ["se", "am", "be_lead", "cx_lead", "se_manager"]
    assert md.doctype == "prevention_pattern"
    assert md.description == "Prevention pattern 7 (configuration)"


def test_missing_template_column_renders_empty_not_crash() -> None:
    spec = SPEC.model_copy(update={"doc_template": "X: {no_such_column}!"})
    doc = render_document(spec, ROW, "worker")
    assert doc.text == "X: !"


def test_doc_id_is_deterministic() -> None:
    assert doc_id("t", 42) == "se-engine://t/42"
    assert doc_id("t", 42) == doc_id("t", 42)


def test_add_with_blank_title_is_rejected_at_schema_level() -> None:
    # The vendor pipeline silently drops untitled docs (R0/R0b lesson) — a
    # title_template that renders empty must fail the publish loudly.
    with pytest.raises(ValidationError):
        IngestDocument(
            action="add",
            user_id="w",
            id="se-engine://t/1",
            url="https://tenant.sharepoint.invalid/x",
            text="body",
            lastupdateddate="2026-07-15",
            additional_metadata=IngestMetadata(title=""),
        )


def test_add_requires_exactly_one_of_text_or_content_url() -> None:
    with pytest.raises(ValidationError):
        IngestDocument(
            action="add", user_id="w", id="x", url="https://c/",
            lastupdateddate="2026-07-15",
            additional_metadata=IngestMetadata(title="t"),
        )
    with pytest.raises(ValidationError):
        IngestDocument(
            action="add", user_id="w", id="x", url="https://c/",
            text="body", content_url="gs://b/f",
            lastupdateddate="2026-07-15",
            additional_metadata=IngestMetadata(title="t"),
        )


def test_citation_url_prefixes_relative_paths(monkeypatch) -> None:
    # Vendor rule: non-cisco.com reference links are suppressed (live-verified
    # as reference_urls=[]) — relative registry paths must gain the base.
    from se_engine.ragaas import loaders

    monkeypatch.setenv("RAGAAS_INGEST_API_KEY", "k")
    monkeypatch.setenv("RAGAAS_INGEST_CLIENT_ID", "i")
    monkeypatch.setenv("RAGAAS_INGEST_CLIENT_SECRET", "s")
    monkeypatch.setenv("RAGAAS_SEARCH_API_KEY", "k2")
    monkeypatch.setenv("RAGAAS_SEARCH_CLIENT_ID", "i2")
    monkeypatch.setenv("RAGAAS_SEARCH_CLIENT_SECRET", "s2")
    monkeypatch.setenv(
        "RAGAAS_CITATION_BASE_URL",
        "https://tenant.sharepoint.invalid/sites/TestSite/Shared%20Documents/",
    )
    assert loaders.citation_url("/CX_TAC_Governance.xlsx") == (
        "https://tenant.sharepoint.invalid/sites/TestSite/Shared%20Documents"
        "/CX_TAC_Governance.xlsx"
    )
    assert loaders.citation_url("https://already.full/url.xlsx") == "https://already.full/url.xlsx"
    assert loaders.citation_url("") == ""
