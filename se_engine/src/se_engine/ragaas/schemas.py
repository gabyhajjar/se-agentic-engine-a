"""Call contracts for the RAGaaS client (P8-7 R1.1).

The ingest document shape follows the vendor user guide exactly, with the
required-fields rule verified live in R0b: for ``action: add``, either
``text`` or ``content_url`` plus ``user_id``/``id``/``url``/
``lastupdateddate`` and ``additional_metadata.title`` must be present; for
``action: delete`` only ``id`` (+``user_id``) matters.

``api_key`` is NOT part of these models — the client injects it at call time
so payload objects can be logged and audited without carrying a credential.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator


class IngestMetadata(BaseModel):
    """``additional_metadata`` — free-form beyond the documented keys."""

    model_config = ConfigDict(extra="allow")

    title: str
    description: str = ""
    source: str = ""
    status: Literal["active", "inactive"] = "active"
    locale: list[str] = ["en_US"]
    accesslevel: list[str] = []
    docversion: int = 1
    doctype: str = ""


class IngestDocument(BaseModel):
    action: Literal["add", "delete"]
    user_id: str
    id: str
    url: str = ""
    text: str | None = None
    content_url: str | None = None
    lastupdateddate: str = ""  # YYYY-MM-DD (one of the 7 accepted formats)
    additional_metadata: IngestMetadata | None = None

    @model_validator(mode="after")
    def _validate_shape(self) -> IngestDocument:
        if self.action == "add":
            if (self.text is None) == (self.content_url is None):
                raise ValueError("add requires exactly one of text / content_url")
            if self.additional_metadata is None:
                raise ValueError("add requires additional_metadata (title is required)")
            if not self.additional_metadata.title:
                # The vendor pipeline silently drops untitled docs (R0b) — an
                # empty render (e.g. missing template column) must fail loudly.
                raise ValueError("additional_metadata.title must be non-empty")
            if not self.url:
                raise ValueError("add requires url")
            if not self.lastupdateddate:
                raise ValueError("add requires lastupdateddate")
        return self

    def payload(self, api_key: str) -> dict[str, Any]:
        """The wire shape, with the tenant key injected."""
        body: dict[str, Any] = {"api_key": api_key, "action": self.action,
                                "user_id": self.user_id, "id": self.id}
        if self.action == "add":
            body["url"] = self.url
            body["lastupdateddate"] = self.lastupdateddate
            if self.text is not None:
                body["text"] = self.text
            else:
                body["content_url"] = self.content_url
            assert self.additional_metadata is not None  # guaranteed by validator
            body["additional_metadata"] = self.additional_metadata.model_dump()
        return body


class DocStatus(BaseModel):
    """One entry of the ``ragaas_ingest_status`` ledger."""

    model_config = ConfigDict(extra="allow")

    docid: str
    action: str = ""
    status: str = ""
    error_status: str = ""


class SearchRequest(BaseModel):
    query: str
    user_id: str
    # Caller-side entitlement filter (build-plan invariant 6): the
    # search_knowledge action resolves the actor's roles and sets
    # filter_object["accesslevel"]; free-form metadata filters ride along.
    filter_object: dict[str, Any] | None = None
    chat_session_id: str | None = None
    chat_conversation_id: str | None = None
    chat_request_id: str | None = None
    trace_id: str | None = None  # carries the orchestrator request_id (A4)
    max_solutions: int | None = None
    custom_system_prompt: str | None = None  # additive persona (A7)
    prompt_instructions: str | None = None  # per-query output formatting (A7)


class SearchResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    answer: str
    references: list[str] = []
    chat_session_id: str | None = None
    chat_conversation_id: str | None = None
    chat_request_id: str | None = None
    status: str = ""
