"""search_knowledge: retrieval Q&A over the RAGaaS knowledge collections (P8-7 R3).

Two gates in front of the vendor call, both fail-closed:

1. ``features.ragaas_search_enabled`` (runtime, default OFF) — while off the
   action answers gracefully that knowledge search is unavailable, so prompts
   referencing it degrade instead of erroring (plan R3.3/R3.7).
2. **Role-intersection enforcement (invariant 6):** the actor's role names
   (``authz.roles_for``) are intersected with the collection's ``accesslevel``
   list from ``app.ragaas_flags`` — the LIVE source, deliberately not
   mirrored into ``app.permissions`` (invariant 7: one derivation, no drift).
   An empty intersection returns an empty result; the vendor is never called
   with an unfiltered query. The actor's roles also ride the request as
   ``filter_object.accesslevel`` (defense in depth — caller-side filtering is
   the documented vendor model).

Collections are a CLOSED SET (the flags rows), the secure-query philosophy
applied to retrieval. Session mapping per the vendor docs: constant
``chat_session_id``/``chat_conversation_id`` per Webex thread gives server-side
conversation memory; ``chat_request_id``/``trace_id`` carry the orchestrator
``request_id`` for cross-system correlation (A4/A7).

dispatch() additionally checks ``table:{collection}:read`` before the handler
runs — you may not search what you may not read. v1 collections are named
after their tables (the seed default), which is what makes that template
meaningful; the portal note in dictionary/README.md records the constraint.
"""

from __future__ import annotations

import structlog
from pydantic import BaseModel, ConfigDict, Field

from se_engine.ragaas import loaders as ragaas_loaders
from se_engine.ragaas.client import get_client as get_ragaas_client
from se_engine.ragaas.errors import RagaasError
from se_engine.ragaas.schemas import SearchRequest

from .registry import ActionContext, ActionMeta, register_action

log = structlog.get_logger(__name__)

UNAVAILABLE_MSG = (
    "Knowledge search is not available right now. Answer from the structured "
    "tables instead (query_table/aggregate), or tell the user the knowledge "
    "base cannot be reached."
)
NO_ACCESS_MSG = "No knowledge-base results are accessible for this user."

PROMPT_INSTRUCTIONS = (
    "Answer concisely in Webex-compatible markdown. Cite only facts found in "
    "the retrieved documents."
)


class SearchKnowledgeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=3, max_length=1000)
    collection: str  # closed set: an opted-in collection (see flags rows)
    top_k: int | None = Field(default=None, ge=1, le=10)


class SearchKnowledgeOutput(BaseModel):
    available: bool
    collection: str
    answer: str = ""
    references: list[str] = []
    message: str | None = None


@register_action(
    ActionMeta(
        name="search_knowledge",
        description=(
            "Semantic Q&A over the team's curated knowledge collections "
            "(e.g. prevention_patterns: 'have we seen this failure before?'). "
            "Use for narrative/how-to questions over knowledge content — "
            "NEVER for exact numbers, live status, or aggregations (use "
            "query_table/aggregate for those). Returns a grounded answer "
            "plus source references."
        ),
        permission_template="table:{collection}:read",
        input_model=SearchKnowledgeInput,
        output_model=SearchKnowledgeOutput,
    )
)
async def search_knowledge_handler(
    ctx: ActionContext, input: SearchKnowledgeInput
) -> SearchKnowledgeOutput:
    # Gate 1: the feature switch (default OFF → closed on any store error).
    enabled = False
    if ctx.runtime is not None:
        try:
            enabled = bool(await ctx.runtime.get("features.ragaas_search_enabled"))
        except Exception as e:  # noqa: BLE001 — off-by-default ⇒ fail closed
            log.warning("search_knowledge_gate_failed", error=str(e)[:160])
    if not enabled:
        return SearchKnowledgeOutput(
            available=False, collection=input.collection, message=UNAVAILABLE_MSG
        )

    # Closed-set collection resolution (flags rows are the registry).
    spec = None
    for table in await ragaas_loaders.list_flagged_tables(ctx.session_factory):
        candidate = await ragaas_loaders.load_spec(ctx.session_factory, table)
        if candidate is not None and candidate.collection == input.collection:
            spec = candidate
            break
    if spec is None or not spec.opt_in:
        known = await ragaas_loaders.list_flagged_tables(ctx.session_factory)
        return SearchKnowledgeOutput(
            available=False, collection=input.collection,
            message=(
                f"Unknown or inactive collection {input.collection!r}. "
                f"Available collections: {', '.join(known) or 'none'}."
            ),
        )

    # Gate 2 (invariant 6): actor roles ∩ collection accesslevel, live.
    roles = await ctx.authz.roles_for(ctx.actor_email)
    granted = sorted(set(roles) & set(spec.accesslevel))
    if not granted:
        log.info(
            "search_knowledge_no_access",
            actor=ctx.actor_email, collection=input.collection,
        )
        return SearchKnowledgeOutput(
            available=True, collection=input.collection,
            answer="", references=[], message=NO_ACCESS_MSG,
        )

    try:
        client = await get_ragaas_client()
        resp = await client.search(
            SearchRequest(
                query=input.query,
                user_id=ctx.actor_email,
                filter_object={
                    "accesslevel": granted,
                    "doctype": [spec.doctype or spec.collection],
                },
                chat_session_id=ctx.session_id,
                chat_conversation_id=ctx.session_id,
                chat_request_id=ctx.request_id,
                trace_id=ctx.request_id,
                max_solutions=input.top_k,
                prompt_instructions=PROMPT_INSTRUCTIONS,
            )
        )
    except RagaasError as e:
        # R3.7: the knowledge base being down must never break the chat turn.
        log.warning(
            "search_knowledge_unavailable",
            collection=input.collection, error=str(e)[:200],
        )
        return SearchKnowledgeOutput(
            available=False, collection=input.collection, message=UNAVAILABLE_MSG
        )
    except Exception as e:  # noqa: BLE001 — same graceful contract
        log.exception("search_knowledge_failed", error=str(e)[:200])
        return SearchKnowledgeOutput(
            available=False, collection=input.collection, message=UNAVAILABLE_MSG
        )

    return SearchKnowledgeOutput(
        available=True,
        collection=input.collection,
        answer=resp.answer,
        references=resp.references,
    )
