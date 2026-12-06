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
from . import confirm
from .memory import LocalMemory, as_messages, lookups_note, router_context, tool_line
from se_engine.config import Settings
from se_engine.prompt_store import get_prompt_store
from se_engine.runtime_settings import DEFINITIONS, effective_default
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

# Added only when earlier turns are shown (memory modes other than "circuit"),
# so the "circuit" mode keeps the original router prompt exactly.
_ROUTER_CONTEXT_RULE = (
    " Earlier turns are shown: classify ONLY the latest message, and use them "
    "to understand short replies: 'yes', 'go ahead', 'do it', 'confirm', 'the "
    "first one' continue the previous request with the same intent (agreeing to "
    "a proposed change is write; picking from a list continues what the list was "
    "for); 'thanks' or 'ok' after a finished task is chitchat."
)

_HELD_MESSAGE = (
    "NOT done yet: this change needs the user's OK. The system will show them "
    "exactly what will happen and ask them to reply yes or no. Do not say it is "
    "done and do not ask for confirmation yourself; say briefly what you prepared."
)

_NEXT_STEP_CUE = (
    "Continue with the remaining part of my request, using the tools you have "
    "now. The earlier part is done: do not repeat it."
)

_STEP_PART = {"dashboard": "build the dashboard or chart", "write": "record the change",
              "read": "look up the answer"}


def _next_step_cue(toolset: str, user_text: str) -> str:
    part = _STEP_PART.get(toolset, f"do the {toolset} part")
    return (
        f'Now {part} that my request asked for: "{user_text[:400]}". '
        "The earlier part is done: do not repeat it."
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
    """A 400 that retrying on the same CIRCUIT session can never fix:
    - invalid_request_error about the replayed messages array: a corrupt or
      overgrown server-side session;
    - "list index out of range": CIRCUIT does not know the session id (it
      expired or was dropped on its side while our Redis still holds it)."""
    s = str(e)
    return "400" in s and (
        "messages[" in s or "invalid_request_error" in s or "list index out of range" in s
    )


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
        # Our own record of each chat (see memory.py). Always written; used for
        # the model's context in memory mode "local" and for the router in
        # every mode except the original "circuit".
        self.memory = LocalMemory(
            redis, settings.SESSION_KEY_PREFIX, settings.SESSION_TTL_HOURS * 3600
        )
        # Changes held for the person's "yes" (see orchestrator/confirm.py).
        self.confirmations = confirm.PendingStore(redis, settings.SESSION_KEY_PREFIX)

    async def _setting(self, key: str) -> Any:
        """A runtime setting; without a settings client, its env/code default."""
        if self.runtime is not None:
            try:
                return await self.runtime.get(key)
            except Exception as e:
                log.warning("runtime_setting_read_failed", key=key, error=str(e))
        return effective_default(DEFINITIONS[key])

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
        ) as (span, usage):
            await self._handle(entry, span, usage)

    async def _handle(
        self, entry: dict[str, str], span: telemetry.Span, usage: Any = None
    ) -> None:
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
                    # What this message cost: every CIRCUIT call made for it.
                    **_usage_payload(usage, start),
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
        self, request_id: str, user_text: str, router_text: str | None = None
    ) -> tuple[str, list[str], str | None]:
        """One cheap classification call. Uses `complete_internal`, so NO
        session_id is sent and the returned one is NOT persisted — the router is
        stateless w.r.t. the conversation thread."""
        with genai.llm_tier("router"):
            resp = await self.circuit.complete_internal(
                messages=[
                    {"role": "system", "content": _ROUTER_SYSTEM_PROMPT
                     + (_ROUTER_CONTEXT_RULE if router_text and router_text != user_text else "")},
                    {"role": "user", "content": router_text or user_text},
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
        mode = await self._setting("chat.memory_mode")
        thread = session.webex_thread_id
        # A change held for this person's OK: their next message answers it.
        # Taken once (GETDEL): a repeated "yes" finds nothing to run.
        dropped = ""
        batch = await self.confirmations.take(thread, actor_email)
        if batch is not None:
            said = confirm.answer(user_text)
            if said is not None and confirm.expired(batch):
                await self._audit_confirmation(request_id, actor_email, thread, batch, "expired")
                reply = ("That change waited more than 15 minutes for your OK, so it "
                         "expired: nothing was changed. Ask again if you still want it.")
                await self.memory.append(thread, user_text, reply, [])
                return reply
            if said == "yes":
                return await self._run_confirmed(request_id, session, ctx, user_text, actor_email, batch)
            if said == "no":
                await self._audit_confirmation(request_id, actor_email, thread, batch, "cancelled")
                reply = "Cancelled: nothing was changed."
                await self.memory.append(thread, user_text, reply, [])
                return reply
            await self._audit_confirmation(request_id, actor_email, thread, batch, "dropped")
            dropped = "(The change that was waiting for your OK was dropped; ask again if you still want it.)\n\n"
        turns = await self.memory.load(thread, int(await self._setting("chat.memory_budget_chars")))
        router_text = None if mode == "circuit" else router_context(turns, user_text)
        if mode == "local" and session.circuit_session_id:
            # Memory is kept here now: let go of the CIRCUIT session, so that a
            # switch back starts a new one seeded with this conversation, not
            # an old one that misses every turn made in local mode.
            await self.sessions.reset_circuit_session(session)
        # Hand the conversation so far to the model whenever CIRCUIT holds none
        # of it: always in local mode, and in a CIRCUIT mode when this thread has
        # no CIRCUIT session (switched from local, or CIRCUIT dropped it). Every
        # mode records the turns, so the memory mode can be changed in the
        # portal while chats are open. A new conversation has nothing to seed.
        seed = mode == "local" or not session.circuit_session_id
        intent, plan, router_reply = await self._route(request_id, user_text, router_text)
        telemetry.current_span().set_attribute("se.memory_mode", mode)
        if intent == "chitchat":
            # Direct reply, NO tool loop.
            reply = dropped + (router_reply or _DEFAULT_CHITCHAT_REPLY)
            await self.memory.append(thread, user_text, reply, [])
            return reply

        # What was done after the last "yes" never passed through the model:
        # a CIRCUIT session learns it here (local mode has it in its memory).
        carried = session.slots.pop("confirmed_note", None)
        if carried:
            await self.sessions.save(session)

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
                ) + (lookups_note(turns) if seed else ""),
            },
            *(as_messages(turns) if seed else []),
            *([{"role": "user", "content": carried}] if carried and not seed else []),
            {"role": "user", "content": user_text},
        ]
        replies: list[str] = []
        turn_log: list[str] = []
        gate = confirm.TurnGate()
        # circuit_delta: once CIRCUIT holds the session, send only what it has
        # not seen yet (it replays the stored history itself).
        delta: dict[str, Any] = {"sent": 1 if session.circuit_session_id else 0}
        if not seed and turns:
            # Kept in case CIRCUIT drops the session during this turn.
            delta["reseed"] = (as_messages(turns), lookups_note(turns))
        for step, toolset in enumerate(plan, start=1):
            if step > 1 and mode == "circuit_delta" and session.circuit_session_id:
                # CIRCUIT already holds the request and step 1; this step adds no
                # message of its own, so say which part comes now (a bare
                # "continue" left the dashboard step answering with a table).
                messages.append({"role": "user", "content": _next_step_cue(toolset, user_text)})
            with telemetry.tracer.start_as_current_span(
                f"subtask {toolset}",
                attributes={"se.toolset": toolset, "se.plan.step": step},
            ), genai.llm_tier(toolset):
                sub_reply = await self._run_subtask(
                    request_id, session, ctx, toolset, messages, actor_email,
                    mode=mode, delta=delta, turn_log=turn_log, gate=gate,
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
            delta["sent"] = len(messages)
            if gate.held:
                break  # a later step would report data as if the held change had happened
        reply = "\n\n".join(replies) if replies else ""
        if gate.held:
            await self.confirmations.put(thread, actor_email, {"request_id": request_id, "actions": gate.held})
            await self._audit_confirmation(request_id, actor_email, thread, {"actions": gate.held}, "requested")
            reply = (reply + "\n\n" if reply else "") + confirm.block(gate.held, gate.done)
        reply = dropped + (reply or "(empty reply)")
        await self.memory.append(thread, user_text, reply, turn_log)
        return reply

    async def _audit_confirmation(
        self, request_id: str, actor_email: str, thread: str, batch: dict[str, Any], outcome: str
    ) -> None:
        await self.audit.write(
            request_id=request_id,
            action=f"confirmation_{outcome}",
            result="ok",
            actor_email=actor_email,
            resource=f"thread:{thread}",
            payload={
                "held_request_id": batch.get("request_id"),
                "actions": [{"action": a["action"], "line": a["line"]} for a in batch.get("actions", [])],
            },
        )

    async def _run_confirmed(
        self, request_id: str, session: Any, ctx: ActionContext, user_text: str,
        actor_email: str, batch: dict[str, Any],
    ) -> str:
        """Run exactly what was held, through the normal dispatch (permission
        and switches checked again). The reply is written here, not by the model."""
        lines: list[str] = []
        log_lines: list[str] = []
        failed = 0
        for item in batch.get("actions", []):
            result = await self._dispatch_tool(item["action"], item["args"], ctx)
            log_lines.append(tool_line(item["action"], item["args"], result))
            if isinstance(result, dict) and "error" in result:
                failed += 1
                why = result.get("message") or result.get("error")
                lines.append(f"✗ {item['line']}: not done ({str(why)[:160]})")
            else:
                lines.append(f"✓ {item['line']}")
        await self._audit_confirmation(request_id, actor_email, session.webex_thread_id, batch, "confirmed")
        head = "Done:" if not failed else f"Done, but {failed} of {len(lines)} could not be completed:"
        reply = head + "\n" + "\n".join(f"- {line}" for line in lines)
        await self.memory.append(session.webex_thread_id, user_text, reply, log_lines)
        session.slots["confirmed_note"] = (
            "(For context: after your last reply I said yes, and the system did this:\n"
            + "\n".join(lines) + ")"
        )
        await self.sessions.save(session)
        return reply

    async def _hold(
        self, name: str, args: dict[str, Any], ctx: ActionContext, gate: confirm.TurnGate
    ) -> dict[str, Any]:
        """Check the call, look up its target, and hold it for the person's OK."""
        problem = await confirm.preflight(name, args, ctx)
        about = ""
        where = confirm.target(name, args) if problem is None else None
        if where is not None:
            row, problem = await self._lookup(where[0], where[1], ctx)
            about = confirm.summarize_row(row) if row else ""
        if problem:
            return {"error": "cannot_run", "action": name, "message": problem}
        gate.held.append({"action": name, "args": args, "line": confirm.describe(name, args, about)})
        return {"status": "awaiting_confirmation", "action": name, "message": _HELD_MESSAGE}

    async def _lookup(
        self, table: str, key: Any, ctx: ActionContext
    ) -> tuple[dict[str, Any] | None, str | None]:
        """The target row as the database holds it: (row, None), or (None, why not)."""
        pk = confirm.PK_BY_TABLE.get(table)
        if pk is None and ctx.table_registry is not None:
            try:
                pk = ctx.table_registry.get(table).pk_column
            except Exception as e:  # noqa: BLE001
                return None, f"unknown table {table}: {e}"
        if pk is None:
            return None, None  # cannot look it up here; dispatch still checks on "yes"
        found = await self._dispatch_tool(
            "query_table",
            {"table": table, "filters": [{"column": pk, "op": "eq", "value": key}], "limit": 1},
            ctx,
        )
        rows = found.get("rows") if isinstance(found, dict) else None
        if rows:
            return rows[0], None
        if isinstance(found, dict) and "error" in found:
            return None, f"could not look up {table} {key}: {found.get('message') or found.get('error')}"
        return None, f"no row {key} in {table}"

    async def _run_subtask(
        self,
        request_id: str,
        session,  # type: ignore[no-untyped-def]
        ctx: ActionContext,
        toolset: str,
        messages: list[dict[str, Any]],
        actor_email: str,
        mode: str = "circuit",
        delta: dict[str, int] | None = None,
        turn_log: list[str] | None = None,
        gate: confirm.TurnGate | None = None,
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
            if mode == "local":
                session_id = None
                payload = messages
            elif mode == "circuit_delta" and session.circuit_session_id and delta is not None:
                session_id = session.circuit_session_id
                if len(messages) <= delta["sent"]:
                    # Nothing new since CIRCUIT's last call: the next step of a
                    # plan (write, then dashboard) adds no message of its own.
                    # An empty request would fail, and a failure resets the
                    # session (conversation memory lost): say what comes next.
                    messages.append({"role": "user", "content": _NEXT_STEP_CUE})
                payload = messages[delta["sent"]:]
            else:
                session_id = session.circuit_session_id
                payload = messages
            try:
                resp = await self.circuit.complete(
                    messages=payload,
                    tools=tools,
                    session_id=session_id,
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
                if session_id and _poisoned_session_error(e):
                    log.warning(
                        "circuit_session_reset",
                        request_id=request_id,
                        thread=session.webex_thread_id,
                        error=str(e)[:160],
                    )
                    await self.sessions.reset_circuit_session(session)
                    sub_span.add_event("circuit_session_reset", {"error": str(e)[:160]})
                    if delta is not None and delta.get("reseed"):
                        # The new session would know only this turn: give it
                        # the conversation so far, once.
                        history, note = delta.pop("reseed")
                        messages[0] = {**messages[0], "content": messages[0]["content"] + note}
                        messages[1:1] = history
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
            if delta is not None:
                delta["sent"] = len(messages)
            # Only the main loop persists circuit_session_id (the router never
            # does), and only when CIRCUIT holds the memory.
            if resp.session_id and mode != "local":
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

            # Row changes asked for together in one message (several rows).
            batch_row_writes = sum(
                1 for c in resp.tool_calls
                if ((c.get("function") or {}).get("name") or "") in confirm.ROW_WRITES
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
                    if gate is not None and gate.should_hold(name, args, batch_row_writes):
                        tool_result = await self._hold(name, args, ctx, gate)
                        sub_span.add_event("held_for_confirmation", {"gen_ai.tool.name": name})
                        # Held (or refused) is an honest outcome to report: no nudge.
                        observed_mutation = True
                    else:
                        with genai.tool_span(name, tc.get("id"), args) as tool_span:
                            tool_result = await self._dispatch_tool(name, args, ctx)
                            genai.record_tool_result(tool_span, tool_result)
                        if turn_log is not None:
                            turn_log.append(tool_line(name, args, tool_result))
                        if gate is not None:
                            gate.record(name, args, tool_result)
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


def _usage_payload(usage: Any, start: float) -> dict[str, Any]:
    """Token and call totals of one message, for its audit row."""
    if usage is None:
        return {}
    return {
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "llm_calls": usage.llm_calls,
        "tool_calls": usage.tool_calls,
        "duration_ms": int((time.perf_counter() - start) * 1000),
    }


def _redact_text(entry: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in entry.items() if k != "text"}
