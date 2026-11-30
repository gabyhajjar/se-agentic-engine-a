"""Per-message pipeline: router → scoped sub-task agent loops.

A cheap **router** (`complete_internal`) classifies the message into an intent
(`read` | `write` | `dashboard` | `chitchat`) plus an ordered sub-task **plan**
for compound asks. `chitchat` short-circuits with a direct reply (no loop). Each
remaining sub-task runs as its own bounded tool loop scoped to that toolset's
actions only — out-of-intent tools are never exposed — with its own
`MAX_TURNS` and model tier, sharing one conversation thread.

Guardrails in the loop: an **anti-loop** dedup rejects an identical repeated tool
call; the **write** agent may not give a final answer until it has observed a
mutation result. The HARD security backstop remains `dispatch()`-level authz on
validated input, which runs regardless of tool scoping.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from typing import Any

import structlog
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker

from . import metrics
from se_engine.actions import (
    REGISTRY,
    ActionContext,
    PermissionDenied,
    UnknownAction,
    action_enabled,
    dispatch,
)
from se_engine.audit import AuditWriter
from se_engine.authz import Authz
from .circuit_client import CircuitClient
from se_engine.config import Settings
from se_engine.prompt_store import get_prompt_store
from .errors import CircuitGatewayError, CircuitRateLimited
from se_engine.secure_query.registry import TableRegistry
from se_engine import telemetry
from se_engine.telemetry import genai
from .sessions import SessionStore
from .users import upsert_user

log = structlog.get_logger(__name__)


# ── Tool scoping ───────────────────────────────────────────────────────────────
# `_build_tools(toolset)` emits ONLY the named toolset's action schemas. The read
# set is the shared base; write/dashboard extend it. Write/delete/create tools are
# simply ABSENT from a read sub-task's `tools` array, so the model cannot see them.
# This is defense-in-depth, NOT the security boundary — dispatch() authz is.
_READ_TOOLS = [
    "list_tables",
    "describe_table",
    "query_table",
    "aggregate",
    "list_dashboards",
    "get_dashboard",
    # P8-7 R3: retrieval Q&A over the knowledge collections. Doubly gated —
    # features.ragaas_search_enabled (default off) + role∩accesslevel — so its
    # presence in the toolset is safe before rollout; while gated it answers
    # "knowledge search unavailable" and the model falls back to the tables.
    "search_knowledge",
    # Daily Brief (2026-07-20): one deterministic server-side gather of the
    # SE's day — funnel sums, open follow-ups, TAC attention list, deals at
    # risk, while-you-were-gone items, and the Daily Brief dashboard URL.
    "daily_brief",
]
TOOLSETS: dict[str, list[str]] = {
    "read": _READ_TOOLS,
    "write": [
        *_READ_TOOLS,
        "insert_row",
        "update_row",
        "delete_row",
        "approve_invite_drafts",
        # Daily Brief demo (2026-07-20): imperative TAC governance moves.
        "escalate_tac_case",
        "create_case_space",
    ],
    "dashboard": [*_READ_TOOLS, "create_dashboard"],
}
_VALID_TOOLSETS = frozenset({"read", "write", "dashboard"})

# Per-toolset turn budgets (replacing the old single global MAX_TURNS = 6).
# write=12 (was 8): a compound governance ask (escalate a case + space+cc a
# second case + partner suggestion + activity update, all in one message)
# legitimately chains 8-10 tool calls before the confirmation reply.
MAX_TURNS_BY_TOOLSET: dict[str, int] = {"read": 6, "write": 12, "dashboard": 8}

# Mutating actions: the write agent must OBSERVE one of these results (ok or error)
# before it is allowed to emit a final answer — anti "I added it!" hallucination.
_MUTATING_ACTIONS = frozenset(
    {
        "insert_row",
        "update_row",
        "delete_row",
        "approve_invite_drafts",
        "escalate_tac_case",
        "create_case_space",
    }
)

# Model tiers are selected per role via the request's `model` field (we NEVER read
# the model id off the response). Per-role model names come from env
# (CIRCUIT_MODEL_<ROLE>); config.py is outside P3's edit scope, so we read env
# directly and fall back to the client's default model when unset.
# router = cheap/fast · read + dashboard = mid · write = strong.
_ROLE_MODEL_ENV: dict[str, str] = {
    "router": "CIRCUIT_MODEL_ROUTER",
    "read": "CIRCUIT_MODEL_READ",
    "write": "CIRCUIT_MODEL_WRITE",
    "dashboard": "CIRCUIT_MODEL_DASHBOARD",
}

_ROUTER_SYSTEM_PROMPT = (
    "You are the intent router for the SE Engine assistant — the SE team's chat "
    "agent over its shared pilot tables (pipeline & activities, partners & gaps, "
    "TAC & CX governance, enablement assets & win stories, events & invites, "
    "market insights, vertical packs, operational-AI backlog, ecosystem "
    "communities). Read the user's latest message and reply with ONLY a JSON "
    "object — no prose, no code fence — of the form:\n"
    '{"intent": "read"|"write"|"dashboard"|"chitchat", '
    '"plan": ["read"|"write"|"dashboard", ...], '
    '"reply": "<short reply, ONLY when intent is chitchat, else null>"}\n'
    "Definitions: read = look up / list / filter / aggregate / explain existing "
    "rows, including staffing and bench questions ('who can run this PoV?', "
    "'who knows OT security?') which are answered from the partner/member "
    "tables; write = record, log, add, update, promote, accept, reject, link, "
    "book, approve, or save something — including the platform's reply phrases "
    "('log activity …', 'log influence: …', 'save win story for …', 'accept "
    "handoff …', 'new idea from insight …', 'link gap … to session …', 'book "
    "enablement for gap …', 'accept risk on gap …', 'swap partner on …', "
    "'approve invites for …'); dashboard = build a chart or dashboard; "
    "chitchat = ONLY pure greetings, thanks, small talk, or 'what can you do?' "
    "— when in doubt between chitchat and read, choose read. A request for a "
    "brief / daily brief / 'where do we stand' / 'catch me up on my day' is "
    "read (the daily_brief tool covers it), NOT chitchat and NOT dashboard. "
    "For a COMPOUND "
    "request, 'plan' lists each sub-task in execution order — e.g. a request to "
    "add a row and then chart it returns "
    '{"intent": "write", "plan": ["write", "dashboard"]}. IMPORTANT: several '
    "write/record/escalate operations in ONE message are still ONE 'write' "
    "entry — the write agent performs them all in a single pass; never emit "
    "consecutive duplicate toolsets in 'plan' (plan entries exist only to "
    "SWITCH toolsets, e.g. write then dashboard). For a SIMPLE request, "
    "'plan' is the single intent, e.g. [\"read\"]. For chitchat, 'plan' is [] and "
    "the reply text goes in 'reply' — write that reply in the first person AS "
    "the SE Engine assistant: friendly and brief, offering what you can do "
    "(answer questions over the team's pilot data, log activities and updates, "
    "build dashboards)."
)

_DEFAULT_CHITCHAT_REPLY = (
    "Hi! I'm the SE Engine assistant. Ask me anything about the team's pilot "
    "data — pipeline, activities, TAC cases, partners, events — or tell me what "
    "to record (an activity, an idea, a case update) and I'll log it."
)

_WRITE_MUST_ACT_NUDGE = (
    "You have not performed the requested change yet. Either call the "
    "appropriate write tool (insert_row / update_row / delete_row / "
    "approve_invite_drafts) and base your reply on its result, or — if required "
    "information is missing or you need the user's confirmation first — reply "
    "with that question. Never claim a change was made before a write tool has "
    "returned a result."
)

_MAX_TURNS_REPLY = (
    "I made several internal steps but couldn't finish. Could you ask in a "
    "simpler way?"
)


def _extract_json_object(text: str) -> dict[str, Any]:
    """Parse a JSON object from router output, tolerating code fences / prose by
    falling back to the first ``{...}`` span."""
    s = (text or "").strip()
    try:
        obj = json.loads(s)
    except json.JSONDecodeError:
        start, end = s.find("{"), s.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("no JSON object in router output")
        obj = json.loads(s[start : end + 1])
    if not isinstance(obj, dict):
        raise ValueError("router output is not a JSON object")
    return obj


def _parse_router_output(text: str) -> tuple[str, list[str], str | None]:
    """→ (intent, ordered plan, chitchat reply). On ANY malformation fall back to a
    single READ sub-task: least privilege — a misfired/unparseable classification
    can never escalate to a mutation, and dispatch() authz is still the backstop."""
    try:
        obj = _extract_json_object(text)
        intent = obj.get("intent")
        if intent not in {"read", "write", "dashboard", "chitchat"}:
            raise ValueError(f"bad intent {intent!r}")
        if intent == "chitchat":
            reply = obj.get("reply")
            reply = reply if isinstance(reply, str) and reply.strip() else None
            return "chitchat", [], reply
        raw_plan = obj.get("plan")
        plan = (
            [p for p in raw_plan if p in _VALID_TOOLSETS]
            if isinstance(raw_plan, list)
            else []
        )
        # Collapse consecutive duplicates: ["write","write","read","write"] →
        # ["write","read","write"]. One toolset entry = one agent pass over
        # ALL its operations; duplicate entries only multiply LLM calls (a
        # compound governance ask once quadrupled them into a rate limit).
        plan = [p for i, p in enumerate(plan) if i == 0 or p != plan[i - 1]]
        if not plan:
            plan = [intent]
        return intent, plan, None
    except Exception as e:
        log.warning("router_parse_failed", error=str(e))
        return "read", ["read"], None


def _compact_tool_traffic(messages: list[dict[str, Any]]) -> None:
    """Rewrite tool-call wire messages into plain text, in place.

    Assistant messages carrying ``tool_calls`` and the ``tool``-role results
    that follow them become one assistant text message summarizing the calls
    and (trimmed) results. Later completions keep the FACTS without replaying
    a model-specific functionCall format (Gemini 3 rejects foreign/unsigned
    functionCall parts) and without unbounded context growth."""
    compacted: list[dict[str, Any]] = []
    i = 0
    while i < len(messages):
        msg = messages[i]
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            lines = [msg.get("content") or ""]
            by_id = {}
            for tc in msg["tool_calls"]:
                fn = tc.get("function") or {}
                by_id[tc.get("id") or fn.get("name", "?")] = fn
            j = i + 1
            while j < len(messages) and messages[j].get("role") == "tool":
                t = messages[j]
                fn = by_id.get(t.get("tool_call_id"), {})
                result = str(t.get("content") or "")[:600]
                lines.append(
                    f"[executed {fn.get('name', '?')}"
                    f"({str(fn.get('arguments') or '')[:200]}) -> {result}]"
                )
                j += 1
            compacted.append(
                {"role": "assistant", "content": "\n".join(l for l in lines if l)}
            )
            i = j
        else:
            compacted.append(msg)
            i += 1
    messages[:] = compacted


def _poisoned_session_error(e: Exception) -> bool:
    """A 400 invalid_request_error about the replayed messages array is the
    signature of a corrupt/overgrown CIRCUIT server-side session — retrying
    on the same session can never succeed."""
    s = str(e)
    return "400" in s and ("messages[" in s or "invalid_request_error" in s)


def _canonical_args(name: str, args: dict[str, Any]) -> str:
    """Canonical dedup key for anti-loop: validate against the action's input model
    so default-equivalent calls collapse to one key; fall back to raw args when the
    action/validation is unavailable."""
    handler = REGISTRY.get(name)
    if handler is not None:
        try:
            validated = handler.meta.input_model.model_validate(args)
            return json.dumps(validated.model_dump(), sort_keys=True, default=str)
        except Exception:
            pass
    return json.dumps(args, sort_keys=True, default=str)


class Orchestrator:
    def __init__(
        self,
        settings: Settings,
        redis: Redis,
        session_factory: async_sessionmaker,
        circuit: CircuitClient,
        sessions: SessionStore,
        audit: AuditWriter,
        authz: Authz,
        table_registry: TableRegistry,
        runtime: Any = None,
    ) -> None:
        self.settings = settings
        self.redis = redis
        self.factory = session_factory
        self.circuit = circuit
        self.sessions = sessions
        self.audit = audit
        self.authz = authz
        self.table_registry = table_registry
        # Optional RuntimeSettings client: drives the per-action kill switches
        # (actions.<name>.enabled) in _build_tools and dispatch(). None = every
        # action enabled (fail open) — existing construction sites keep working.
        self.runtime = runtime
        # Active system prompt is loaded from a file and hot-reloadable via the
        # admin portal (see se_engine.prompt_store); DEFAULT_SYSTEM_PROMPT is the
        # bundled fallback used when the file is absent.
        self.prompt_store = get_prompt_store(
            settings.SYSTEM_PROMPT_PATH, settings.DEFAULT_SYSTEM_PROMPT
        )

    # ────────── public entry ──────────

    async def handle(self, entry: dict[str, str]) -> None:
        """One agent run per user message, traced as ``invoke_agent se-engine``
        (agentic-AI observability: every CIRCUIT call and tool call made while
        handling this message is a child span, and the span carries the turn's
        token totals)."""
        with genai.agent_span(
            request_id=entry.get("request_id") or None,
            conversation_id=entry.get("webex_thread_id") or None,
            actor_email=entry.get("person_email") or None,
            user_text=entry.get("text"),
        ) as (span, _usage):
            await self._handle(entry, span)

    async def _handle(self, entry: dict[str, str], span: telemetry.Span) -> None:
        start = time.perf_counter()
        request_id = entry.get("request_id") or ""
        person_email = entry.get("person_email") or ""
        person_id = entry.get("person_id") or None
        thread_id = entry.get("webex_thread_id") or ""
        text_body = entry.get("text") or ""

        if not person_email or not thread_id:
            telemetry.mark_error(span, "missing person_email or webex_thread_id", error_type="bad_entry")
            metrics.message_processed_total.labels(result="error").inc()
            await self.audit.write(
                request_id=request_id,
                action="message_handle",
                result="error",
                error="missing person_email or webex_thread_id",
                payload={"entry": _redact_text(entry)},
            )
            return

        try:
            async with self.factory() as db:
                user = await upsert_user(
                    db,
                    webex_email=person_email,
                    webex_person_id=person_id,
                    display_name=None,
                )

            if not user.active:
                span.set_attribute("se.authz", "deny")
                await self._reply(
                    request_id, person_email,
                    "Sorry, your account is disabled. Contact admin.",
                )
                metrics.message_processed_total.labels(result="denied").inc()
                await self.audit.write(
                    request_id=request_id, action="message_handle",
                    result="denied", actor_email=person_email,
                    resource=thread_id, error="user inactive",
                )
                return

            session = await self.sessions.load_or_create(
                thread_id=thread_id,
                actor_email=person_email,
                actor_user_id=user.id,
            )

            ctx = ActionContext(
                actor_email=person_email,
                actor_user_id=user.id,
                request_id=request_id,
                session_id=thread_id,
                prompt_id=None,
                session_factory=self.factory,
                redis=self.redis,
                audit=self.audit,
                authz=self.authz,
                table_registry=self.table_registry,
                writeback_maxlen=self.settings.REDIS_STREAM_WRITEBACK_MAXLEN,
                outgoing_maxlen=self.settings.REDIS_STREAM_OUTGOING_MAXLEN,
                runtime=self.runtime,
            )

            reply = await self._run_pipeline(
                request_id, session, ctx, text_body, person_email,
                display_name=user.display_name,
            )
            genai.record_agent_answer(span, reply)
            await self._reply(request_id, person_email, reply)

            metrics.message_processed_total.labels(result="ok").inc()
            await self.audit.write(
                request_id=request_id,
                action="message_handle",
                result="ok",
                actor_email=person_email,
                resource=thread_id,
                payload={
                    "text_length_in": len(text_body),
                    "text_length_out": len(reply),
                },
            )
        except CircuitRateLimited as e:
            telemetry.mark_error(span, e, error_type="rate_limited")
            metrics.message_processed_total.labels(result="error").inc()
            await self.audit.write(
                request_id=request_id, action="message_handle",
                result="error", actor_email=person_email, resource=thread_id,
                error=f"circuit rate-limited: retry_after={e.retry_after_seconds}",
            )
            await self._reply(
                request_id, person_email,
                "I'm being rate-limited right now. Please try again shortly.",
            )
        except CircuitGatewayError as e:
            telemetry.mark_error(span, e)
            metrics.message_processed_total.labels(result="error").inc()
            await self.audit.write(
                request_id=request_id, action="message_handle",
                result="error", actor_email=person_email, resource=thread_id,
                error=str(e),
            )
            await self._reply(
                request_id, person_email,
                "I can't reach the AI right now, try again shortly.",
            )
        except Exception as e:
            telemetry.mark_error(span, e)
            metrics.message_processed_total.labels(result="error").inc()
            log.exception("message_handle_unhandled", error=str(e))
            await self.audit.write(
                request_id=request_id, action="message_handle",
                result="error", actor_email=person_email, resource=thread_id,
                error=str(e),
            )
            await self._reply(
                request_id, person_email,
                "Sorry, something went wrong handling your message.",
            )
        finally:
            metrics.message_latency_seconds.observe(time.perf_counter() - start)

    # ────────── tool scoping + model tiers ──────────

    async def _build_tools(self, toolset: str) -> list[dict[str, Any]]:
        """Emit ONLY the named toolset's action JSON schemas. Out-of-scope tools
        (e.g. insert_row for a read sub-task) are simply absent from the array.
        Actions whose ``actions.<name>.enabled`` kill switch is off are filtered
        too, so the LLM never sees a disabled tool (fail-open: no runtime client
        or a lookup error = enabled). dispatch() re-checks the flag regardless —
        this is UX hygiene, not the enforcement point."""
        names = TOOLSETS.get(toolset, TOOLSETS["read"])
        tools: list[dict[str, Any]] = []
        for name in names:
            handler = REGISTRY.get(name)
            if handler is None:
                continue  # defensive: action not registered
            if not await action_enabled(self.runtime, name):
                continue  # runtime kill switch off — hidden from the model
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": handler.meta.name,
                        "description": handler.meta.description,
                        "parameters": handler.meta.input_model.model_json_schema(),
                    },
                }
            )
        return tools

    def _model_for(self, role: str) -> str | None:
        """Resolve the model alias for a role from env (CIRCUIT_MODEL_<ROLE>).
        None falls back to the client's default model. The request's `model` field
        is the ONLY tier selector — we never read the model id off the response."""
        key = _ROLE_MODEL_ENV.get(role)
        return os.getenv(key) if key else None

    # ────────── router ──────────

    async def _route(
        self, request_id: str, user_text: str
    ) -> tuple[str, list[str], str | None]:
        """One cheap classification call. Uses `complete_internal`, so NO
        session_id is sent and the returned one is NOT persisted — the router is
        stateless w.r.t. the conversation thread."""
        with genai.llm_tier("router"):
            resp = await self.circuit.complete_internal(
                messages=[
                    {"role": "system", "content": _ROUTER_SYSTEM_PROMPT},
                    {"role": "user", "content": user_text},
                ],
                model=self._model_for("router"),
                request_id=request_id,
            )
        intent, plan, reply = _parse_router_output(resp.text)
        # The router's decision, on the agent span: what the agent chose to do.
        agent = telemetry.current_span()
        agent.set_attribute("se.intent", intent)
        agent.set_attribute("se.plan", list(plan))
        log.info("router_classified", request_id=request_id, intent=intent, plan=plan)
        return intent, plan, reply

    # ────────── pipeline ──────────

    async def _run_pipeline(
        self,
        request_id: str,
        session,  # type: ignore[no-untyped-def]
        ctx: ActionContext,
        user_text: str,
        actor_email: str,
        display_name: str | None = None,
    ) -> str:
        intent, plan, router_reply = await self._route(request_id, user_text)
        if intent == "chitchat":
            # Direct reply, NO tool loop.
            return router_reply or _DEFAULT_CHITCHAT_REPLY

        # One conversation thread shared across the ordered sub-tasks. The
        # current date is injected here because the prompts instruct the model
        # to stamp "today" on writes (decided_date, used_date, win_date…) and
        # a model has no reliable notion of the date on its own. The actor's
        # identity is injected so the model can greet by name and scope "my
        # deals / my activities" to the right owner columns — dispatch()-level
        # authz stays the enforcement point regardless of this hint.
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        who = (
            f"You are talking to {display_name} <{actor_email}>."
            if display_name
            else f"You are talking to the user whose email is {actor_email}."
        )
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    self.prompt_store.get()
                    + f"\n\nToday's date is {today}. Use it wherever you record 'today'."
                    + f"\n{who} Their email IS the authenticated identity:"
                    " use it directly for performed_by / used_by / owner /"
                    " author fields on writes they request — never ask them to"
                    " confirm their own email. Address them by first name when"
                    " greeting; when they say 'my' (my deals, my activities,"
                    " my cases), filter owner columns by their email."
                ),
            },
            {"role": "user", "content": user_text},
        ]
        replies: list[str] = []
        for step, toolset in enumerate(plan, start=1):
            with telemetry.tracer.start_as_current_span(
                f"subtask {toolset}",
                attributes={"se.toolset": toolset, "se.plan.step": step},
            ), genai.llm_tier(toolset):
                sub_reply = await self._run_subtask(
                    request_id, session, ctx, toolset, messages, actor_email
                )
            # A later sub-task that has nothing to add returns the "(empty
            # reply)" placeholder — joining it into a real reply reads as a
            # glitch; keep it only when NO sub-task produced content.
            if sub_reply and sub_reply != "(empty reply)":
                replies.append(sub_reply)
            # Compact the finished sub-task's tool traffic into plain text:
            # raw functionCall/tool messages replayed to a later completion
            # are model-specific (Gemini demands its thought_signature back)
            # and bloat the context turn over turn — the results survive as
            # text, the fragile wire format does not.
            _compact_tool_traffic(messages)
        return "\n\n".join(replies) if replies else "(empty reply)"

    async def _run_subtask(
        self,
        request_id: str,
        session,  # type: ignore[no-untyped-def]
        ctx: ActionContext,
        toolset: str,
        messages: list[dict[str, Any]],
        actor_email: str,
    ) -> str:
        """One scoped tool loop: only `toolset`'s actions are exposed; bounded by
        the per-toolset MAX_TURNS; anti-loop dedup on repeated identical calls; and
        (write only) a stop-condition requiring an observed mutation result."""
        tools = await self._build_tools(toolset)
        max_turns = MAX_TURNS_BY_TOOLSET.get(toolset, 6)
        model = self._model_for(toolset)
        is_write = toolset == "write"
        issued: set[tuple[str, str]] = set()
        observed_mutation = False
        nudged = False

        sub_span = telemetry.current_span()
        sub_span.set_attribute("se.max_turns", max_turns)
        for _turn in range(max_turns):
            sub_span.set_attribute("se.turns_used", _turn + 1)
            try:
                resp = await self.circuit.complete(
                    messages=messages,
                    tools=tools,
                    session_id=session.circuit_session_id,
                    actor_email=actor_email,
                    request_id=request_id,
                    model=model,
                )
            except CircuitGatewayError as e:
                # Poisoned/overgrown server-side session: CIRCUIT replays the
                # thread's whole stored history per call, and one malformed
                # stored message 400s EVERY later completion on the thread —
                # permanently, for that user. Reset the session binding and
                # retry once fresh: cross-turn memory is lost, but the local
                # messages array still carries this turn's full context.
                if session.circuit_session_id and _poisoned_session_error(e):
                    log.warning(
                        "circuit_session_reset",
                        request_id=request_id,
                        thread=session.webex_thread_id,
                        error=str(e)[:160],
                    )
                    await self.sessions.reset_circuit_session(session)
                    sub_span.add_event("circuit_session_reset", {"error": str(e)[:160]})
                    resp = await self.circuit.complete(
                        messages=messages,
                        tools=tools,
                        session_id=None,
                        actor_email=actor_email,
                        request_id=request_id,
                        model=model,
                    )
                else:
                    raise
            # Only the main loop persists circuit_session_id (the router never does).
            if resp.session_id:
                await self.sessions.set_circuit_session_id(session, resp.session_id)

            if not resp.tool_calls:
                final = resp.text.strip() or "(empty reply)"
                # Write stop-condition: bounce ONE premature final answer (no
                # "I added it!" before a mutation result), but only once — the
                # second non-tool reply passes through so the agent can ask a
                # clarifying question or report an honest blocker instead of
                # being starved into _MAX_TURNS_REPLY.
                if is_write and not observed_mutation and not nudged:
                    nudged = True
                    sub_span.add_event("write_must_act_nudge")
                    messages.append({"role": "assistant", "content": resp.text or ""})
                    messages.append({"role": "user", "content": _WRITE_MUST_ACT_NUDGE})
                    continue
                messages.append({"role": "assistant", "content": final})
                return final

            # Record the assistant message that issued the tool calls.
            messages.append(
                {
                    "role": "assistant",
                    "content": resp.text or "",
                    "tool_calls": resp.tool_calls,
                }
            )

            for tc in resp.tool_calls:
                fn = tc.get("function") or {}
                name = fn.get("name") or ""
                args_raw = fn.get("arguments") or "{}"
                try:
                    args = json.loads(args_raw) if isinstance(args_raw, str) else args_raw
                except json.JSONDecodeError:
                    args = {}

                key = (name, _canonical_args(name, args))
                if key in issued:
                    sub_span.add_event("duplicate_tool_call_rejected", {"gen_ai.tool.name": name})
                    # Anti-loop: reject the duplicate, feed an error — do not re-run.
                    tool_result: dict[str, Any] = {
                        "error": "duplicate_tool_call",
                        "action": name,
                        "message": (
                            "Identical call already issued; use the prior result "
                            "instead of repeating it."
                        ),
                    }
                else:
                    issued.add(key)
                    with genai.tool_span(name, tc.get("id"), args) as tool_span:
                        tool_result = await self._dispatch_tool(name, args, ctx)
                        genai.record_tool_result(tool_span, tool_result)
                    # Observing a mutation RESULT (ok or error) satisfies the write
                    # stop-condition — the agent may now truthfully report outcome.
                    if name in _MUTATING_ACTIONS:
                        observed_mutation = True

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.get("id") or name,
                        "content": json.dumps(tool_result, default=str),
                    }
                )

        sub_span.set_attribute("se.max_turns_hit", True)
        sub_span.add_event("max_turns_hit")
        log.warning(
            "max_turns_hit",
            request_id=request_id,
            toolset=toolset,
            max_turns=max_turns,
        )
        return _MAX_TURNS_REPLY

    async def _dispatch_tool(
        self, name: str, args: dict[str, Any], ctx: ActionContext
    ) -> dict[str, Any]:
        """Return a dict to feed back to the LLM. Errors are converted to a
        structured result so the LLM can recover (rather than raising)."""
        try:
            return await dispatch(name, args, ctx)
        except UnknownAction:
            return {"error": "unknown_action", "action": name}
        except PermissionDenied as e:
            return {"error": "permission_denied", "action": e.action, "resource": e.resource}
        except Exception as e:
            return {"error": "action_failed", "action": name, "message": str(e)[:200]}

    # ────────── reply ──────────

    async def _reply(self, request_id: str, to_email: str, markdown: str) -> None:
        fields: dict[Any, Any] = {
            "request_id": request_id,
            "to_person_email": to_email,
            "markdown": markdown,
            "ts": datetime.now(timezone.utc).isoformat(),
        }
        # Carry the trace context to the adapter (explainer §4.2): the Webex
        # send becomes part of this same trace.
        with telemetry.produce_span(
            self.settings.OUTGOING_STREAM, fields, se__request_id=request_id
        ):
            await self.redis.xadd(
                self.settings.OUTGOING_STREAM,
                fields,
                maxlen=self.settings.REDIS_STREAM_OUTGOING_MAXLEN,
                approximate=True,
            )


def _redact_text(entry: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in entry.items() if k != "text"}
