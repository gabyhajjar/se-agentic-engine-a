"""Replay test conversations through the real orchestrator and the real CIRCUIT model.

Every tool call is answered from the FICTIONAL pilot dataset (pilots/sample_data.py)
held in memory: nothing reaches PostgreSQL, SharePoint, Webex or RAGaaS. Only the
model calls are real, so a run uses CIRCUIT quota.

    .venv/bin/python evals/run.py                 # all scenarios
    .venv/bin/python evals/run.py --only id1,id2  # some of them
    .venv/bin/python evals/run.py --repeat 3      # each scenario three times
    .venv/bin/python evals/run.py --prompt FILE   # try another system prompt

Credentials: OKTA_CLIENT_ID, OKTA_CLIENT_SECRET and CIRCUIT_APPKEY from the
environment, or from the repository's .env (only those three names are read).
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import datetime as dt
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[1]
CIRCUIT_NAMES = ("OKTA_CLIENT_ID", "OKTA_CLIENT_SECRET", "CIRCUIT_APPKEY")
MUTATING = {"insert_row", "update_row", "delete_row", "approve_invite_drafts",
            "escalate_tac_case", "create_case_space", "create_dashboard"}


def load_environment(prompt_file: Path) -> None:
    env_file = REPO / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            name, _, value = line.partition("=")
            if name in CIRCUIT_NAMES and not os.environ.get(name):
                os.environ[name] = value
    missing = [n for n in CIRCUIT_NAMES if not os.environ.get(n)]
    if missing:
        sys.exit(f"missing CIRCUIT credentials: {', '.join(missing)}")
    os.environ.update(
        POSTGRES_DSN="postgresql+asyncpg://localhost:5432/eval",
        SYSTEM_PROMPT_PATH=str(prompt_file),
        SYSTEM_PROMPT_SEED_PATH=str(prompt_file),
        LOG_LEVEL="WARNING",
    )
    os.environ.pop("SHAREPOINT_SITE_URL", None)
    # pydantic settings read ".env" from the working directory: keep the real one out of reach.
    os.chdir(tempfile.mkdtemp(prefix="se-eval-"))


# ── the fictional data, as the tools see it ────────────────────────────────────

class DataStore:
    def __init__(self) -> None:
        sys.path.insert(0, str(REPO / "pilots"))
        import sample_data  # noqa: PLC0415

        self.rows: dict[str, list[dict[str, Any]]] = copy.deepcopy(sample_data.TABLE_DATA)
        self.specs: dict[str, dict[str, Any]] = {}
        for path in sorted((REPO / "dictionary/tables").glob("*.yaml")):
            pack = yaml.safe_load(path.read_text())
            for table in pack["tables"]:
                table["workbook"] = pack["workbook"]
                self.specs[table["internal_name"]] = table
                self.rows.setdefault(table["internal_name"], [])

    def spec(self, table: str) -> dict[str, Any]:
        if table not in self.specs:
            raise ValueError(f"unknown table: {table!r}")
        return self.specs[table]

    def columns(self, table: str) -> dict[str, dict[str, Any]]:
        return {c["name"]: c for c in self.spec(table)["columns"]}

    def check_columns(self, table: str, names) -> None:
        known = self.columns(table)
        bad = [n for n in names if n not in known]
        if bad:
            raise ValueError(f"unknown column(s) {bad} on table {table!r}")


def _text(v: Any) -> str:
    return "" if v is None else str(v)


def _cmp(a: Any, b: Any) -> tuple[Any, Any]:
    if isinstance(a, (dt.date, dt.datetime)) or isinstance(b, (dt.date, dt.datetime)):
        return _text(a)[:19], _text(b)[:19]
    if isinstance(a, (int, float)) and not isinstance(a, bool):
        try:
            return float(a), float(b)
        except (TypeError, ValueError):
            pass
    return _text(a), _text(b)


def _match(row: dict[str, Any], f: Any) -> bool:
    v, op, target = row.get(f.column), f.op, f.value
    if op == "is_null":
        return v in (None, "")
    if op == "is_not_null":
        return v not in (None, "")
    if op == "like":
        pattern = "^" + re.escape(_text(target)).replace("%", ".*").replace("_", ".") + "$"
        return re.match(pattern, _text(v), re.I | re.S) is not None
    if op in ("in", "not_in"):
        values = target if isinstance(target, list) else [target]
        hit = any(_cmp(v, t)[0] == _cmp(v, t)[1] for t in values)
        return hit if op == "in" else not hit
    if v is None:
        return False
    a, b = _cmp(v, target)
    try:
        return {"eq": a == b, "ne": a != b, "lt": a < b, "lte": a <= b, "gt": a > b, "gte": a >= b}[op]
    except TypeError:
        return False


class FakeTools:
    """Answers each action from the DataStore, after the action's real input validation."""

    def __init__(self, store: DataStore) -> None:
        self.store = store
        self.calls: list[dict[str, Any]] = []

    async def dispatch(self, name: str, args: dict[str, Any], ctx: Any) -> dict[str, Any]:
        from se_engine.actions import REGISTRY, UnknownAction  # noqa: PLC0415

        record = {"tool": name, "args": args}
        self.calls.append(record)
        handler = REGISTRY.get(name)
        if handler is None:
            record["error"] = "unknown action"
            raise UnknownAction(name)
        try:
            parsed = handler.meta.input_model.model_validate(args)
            result = getattr(self, name)(parsed, ctx)
        except Exception as e:
            record["error"] = str(e)[:200]
            raise
        record["ok"] = True
        return result

    def _select(self, q: Any) -> list[dict[str, Any]]:
        s = self.store
        s.check_columns(q.table, [f.column for f in q.filters])
        return [r for r in s.rows[q.table] if all(_match(r, f) for f in q.filters)]

    @staticmethod
    def _sort(rows: list[dict[str, Any]], sort: list[Any]) -> list[dict[str, Any]]:
        for spec in reversed(sort):
            rows = sorted(rows, key=lambda r: (r.get(spec.column) is None, _text(r.get(spec.column))),
                          reverse=spec.dir == "desc")
        return rows

    def list_tables(self, _q, _ctx):
        return {"tables": [{"internal_name": n, "pk_column": t["pk_column"],
                            "column_count": len(t["columns"]), "sharepoint_path": "/" + t["workbook"],
                            "last_synced_at": None} for n, t in self.store.specs.items()]}

    def describe_table(self, q, _ctx):
        t = self.store.spec(q.table)
        return {"internal_name": q.table, "pk_column": t["pk_column"],
                "columns": [{"name": c["name"], "sql_type": c["sql_type"],
                             "nullable": bool(c.get("nullable", True)),
                             "source_header": c.get("source_header")} for c in t["columns"]],
                "sharepoint_path": "/" + t["workbook"], "last_synced_at": None,
                "sample_rows": self.store.rows[q.table][:3]}

    def query_table(self, q, _ctx):
        rows = self._sort(self._select(q), q.sort)
        if q.select:
            self.store.check_columns(q.table, q.select)
            rows = [{c: r.get(c) for c in q.select} for r in rows]
        if getattr(q, "distinct", False):
            seen, unique = set(), []
            for r in rows:
                key = json.dumps(r, sort_keys=True, default=str)
                if key not in seen:
                    seen.add(key)
                    unique.append(r)
            rows = unique
        rows = rows[: q.limit]
        return {"table": q.table, "row_count": len(rows), "rows": rows}

    def aggregate(self, q, _ctx):
        self.store.check_columns(q.table, q.group_by + [m.column for m in q.metrics if m.column != "*"])
        groups: dict[tuple, list[dict[str, Any]]] = {}
        for r in self._select(q):
            groups.setdefault(tuple(r.get(g) for g in q.group_by), []).append(r)
        out = []
        for key, rows in groups.items():
            item = dict(zip(q.group_by, key))
            for m in q.metrics:
                vals = [r.get(m.column) for r in rows if m.column == "*" or r.get(m.column) is not None]
                nums = [float(v) for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)]
                item[m.alias or f"{m.agg}_{m.column}"] = {
                    "count": len(vals), "sum": sum(nums),
                    "avg": (sum(nums) / len(nums)) if nums else None,
                    "min": min(vals, default=None, key=_text), "max": max(vals, default=None, key=_text),
                }[m.agg]
            out.append(item)
        out = self._sort(out, q.sort)[: q.limit]
        return {"table": q.table, "row_count": len(out), "rows": out}

    def insert_row(self, q, _ctx):
        t = self.store.spec(q.table)
        self.store.check_columns(q.table, q.row)
        rows = self.store.rows[q.table]
        pk = t["pk_column"]
        row = dict(q.row)
        if t.get("pk_strategy") == "surrogate_seq":
            if pk in row:
                raise ValueError(f"{pk} is assigned by the platform; do not send it")
            row[pk] = max((int(r.get(pk) or 0) for r in rows), default=0) + 1
        missing = [c["name"] for c in t["columns"]
                   if not c.get("nullable", True) and row.get(c["name"]) in (None, "")]
        if missing:
            raise ValueError(f"missing required column(s): {missing}")
        if any(_text(r.get(pk)) == _text(row[pk]) for r in rows):
            raise ValueError(f"duplicate {pk}: {row[pk]}")
        rows.append(row)
        return {"table": q.table, "inserted": 1, "pk_value": row[pk]}

    def _find(self, table: str, pk_value: Any) -> dict[str, Any] | None:
        pk = self.store.spec(table)["pk_column"]
        return next((r for r in self.store.rows[table] if _text(r.get(pk)) == _text(pk_value)), None)

    def update_row(self, q, _ctx):
        self.store.check_columns(q.table, q.changes)
        row = self._find(q.table, q.pk_value)
        if row is not None:
            row.update(q.changes)
        return {"table": q.table, "pk_value": q.pk_value, "updated": int(row is not None)}

    def delete_row(self, q, _ctx):
        row = self._find(q.table, q.pk_value)
        if row is not None:
            self.store.rows[q.table].remove(row)
        return {"table": q.table, "pk_value": q.pk_value, "deleted": int(row is not None)}

    def escalate_tac_case(self, q, _ctx):
        case = self._find("tac_cases", q.case_id)
        if case is None:
            raise ValueError(f"no tac_cases row with case_id {q.case_id!r}")
        sev = _text(case.get("severity")).replace("sev", "P")
        return {"case_id": q.case_id, "escalated": True, "severity_display": sev,
                "escalation_path": "tac_manager", "notified_email": "tac.manager@example.invalid",
                "briefing_sent": True}

    def create_case_space(self, q, _ctx):
        if self._find("tac_cases", q.case_id) is None:
            raise ValueError(f"no tac_cases row with case_id {q.case_id!r}")
        return {"case_id": q.case_id, "room_id": "room-eval", "room_title": q.title or f"SR {q.case_id}",
                "members_added": list(q.cc_emails), "members_failed": [],
                "cc_emails": list(q.cc_emails), "summary_posted": True}

    def approve_invite_drafts(self, q, _ctx):
        drafts = [r for r in self.store.rows["event_invites"] if r.get("event_id") == q.event_id]
        return {"event_id": q.event_id, "inserted": len(drafts), "pks": list(range(1, len(drafts) + 1))}

    def daily_brief(self, _q, _ctx):
        funnel = self.store.rows["funnel"]
        total = lambda cat: sum(float(r.get("amount_usd") or 0) for r in funnel  # noqa: E731
                                if r.get("fiscal_quarter") == "FY26Q4" and r.get("forecast_category") == cat
                                and "closed" not in _text(r.get("stage")))
        internal = sum(float(r.get("est_amount_usd") or 0) for r in self.store.rows["internal_funnel"]
                       if r.get("status") == "active")
        case = self._find("tac_cases", "697201455") or {}
        return {
            "quarter": "FY26Q4", "commit_usd": total("commit"), "upside_usd": total("upside"),
            "internal_active_usd": internal, "open_activities_count": 2,
            "open_activities": [{"capture_id": 2, "title": "Substation telemetry expansion beyond the pilot",
                                 "account_name": "Meridian Utilities", "sav_id": "275890",
                                 "event_name": "Energy Summit", "next_step": "send proposal",
                                 "due_date": "2026-12-08", "days_to_due": 2, "status": "contacted"}],
            "tac_attention": [{"case_id": "697201455", "account_name": case.get("account_name"),
                               "title": case.get("title", ""), "severity": "sev1", "severity_display": "P1",
                               "status": "in_progress", "status_display": "In Progress",
                               "opened_days_ago": 12, "hours_since_severity_change": 12,
                               "hours_since_status_change": 10, "escalated": False,
                               "next_action": None, "linked_deal": None, "notes": "Customer frustrated",
                               "attention_reasons": ["sev1"]}],
            "deals_at_risk": [], "new_ready_demos": [], "news_published": [],
            "events_in_preparation": [], "wywg_window_days": 7,
            "dashboard_url": "https://deployon.cisco.com/app/se-agentic-engine-a/dash/eval",
        }

    def create_dashboard(self, q, _ctx):
        for row in q.rows:
            for block in row.blocks:
                spec = block.chart_spec or block.vega_spec or block.metric_spec or block.table_spec
                query = getattr(spec, "query", None)
                if query is not None:
                    self.store.check_columns(query.table, [f.column for f in query.filters])
        return {"id": "dash-eval", "url": "https://deployon.cisco.com/app/se-agentic-engine-a/dash/dash-eval?t=x",
                "visibility": q.visibility, "persistent": q.persistent, "expires_at": None,
                "version": 1, "parent_id": None}

    def list_dashboards(self, _q, _ctx):
        return {"dashboards": []}

    def get_dashboard(self, q, _ctx):
        raise ValueError(f"dashboard {q.id!r} not found")

    def search_knowledge(self, q, _ctx):
        # As deployed: features.ragaas_search_enabled is off.
        return {"available": False, "collection": q.collection, "answer": "", "references": [],
                "message": "knowledge search is unavailable; answer from the tables"}


# ── one conversation ──────────────────────────────────────────────────────────

class Recorder:
    def __init__(self) -> None:
        self.llm: list[dict[str, Any]] = []
        self.routes: list[tuple[str, list[str]]] = []
        self.replies: list[str] = []


def build(store: DataStore, rec: Recorder, tools: FakeTools):
    import fakeredis  # noqa: PLC0415

    from se_engine.config import Settings  # noqa: PLC0415
    from se_engine.orchestrator import circuit_client as cc  # noqa: PLC0415
    from se_engine.orchestrator import engine  # noqa: PLC0415
    from se_engine.orchestrator.sessions import SessionStore  # noqa: PLC0415

    original_invoke = cc.CircuitClient._invoke

    async def invoke(self, fn, req, model_name):
        start = time.perf_counter()
        resp = await original_invoke(self, fn, req, model_name)
        rec.llm.append({
            "kind": "router" if req.tools is None else "loop",
            "model": model_name, "prompt_tokens": resp.usage_prompt_tokens,
            "completion_tokens": resp.usage_completion_tokens,
            "seconds": round(time.perf_counter() - start, 2),
            "sent_chars": len(json.dumps([m.model_dump(exclude_none=True) for m in req.messages]))
            + len(json.dumps([t.model_dump(exclude_none=True) for t in (req.tools or [])])),
        })
        return resp

    cc.CircuitClient._invoke = invoke

    # The CIRCUIT sign-in token is cached in Redis: give it the in-memory one.
    import se_engine.circuit.client as circuit_module  # noqa: PLC0415

    shared = getattr(build, "_redis", None) or fakeredis.aioredis.FakeRedis()
    build._redis = shared
    circuit_module.Redis = SimpleNamespace(from_url=lambda *_a, **_kw: shared)

    async def upsert_user(_db, *, webex_email, webex_person_id=None, display_name=None):
        return SimpleNamespace(id=7, active=True, display_name=store.display_name, webex_email=webex_email)

    engine.upsert_user = upsert_user
    engine.dispatch = tools.dispatch

    class NoAudit:
        async def write(self, **_kw):
            return None

    class AllowAll:
        async def allows(self, *_a, **_kw):
            return True

    class NoDb:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *_a):
            return False

    async def no_mirror(self, _session):
        return None

    SessionStore._mirror_to_db = no_mirror
    settings = Settings()
    redis = fakeredis.aioredis.FakeRedis()
    orch = engine.Orchestrator(settings, redis, lambda: NoDb(), cc.CircuitClient(settings),
                               SessionStore(settings, redis, None), NoAudit(), AllowAll(), None)

    async def reply(_request_id, _to, markdown):
        rec.replies.append(markdown)

    orch._reply = reply
    original_route = orch._route

    async def route(request_id, user_text, router_text=None):
        result = await original_route(request_id, user_text, router_text)
        rec.routes.append((result[0], list(result[1])))
        return result

    orch._route = route
    return orch


def _contains(actual: Any, expected: Any) -> bool:
    if isinstance(expected, list) and not isinstance(actual, list):
        return any(_contains(actual, e) for e in expected)
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(k in actual and _contains(actual[k], v) for k, v in expected.items())
    if expected == "*":
        return actual not in (None, "")
    return _text(actual).strip().lower() == _text(expected).strip().lower()


def check(expect: dict[str, Any], calls: list[dict[str, Any]], route, reply: str) -> list[str]:
    fails: list[str] = []
    names = [c["tool"] for c in calls]
    ok_names = [c["tool"] for c in calls if c.get("ok")]
    low = reply.lower()
    if any(s in low for s in ("something went wrong", "can't reach the ai", "rate-limited")):
        fails.append(f"error reply: {reply[:80]!r}")
    if "couldn't finish" in low:  # ran out of steps: the user got no answer
        fails.append(f"gave up: {reply[:80]!r}")
    if "intent" in expect and route is None:
        fails.append("the router did not run")
    elif "intent" in expect and route[0] not in expect["intent"]:
        fails.append(f"routed as {route[0]!r}, expected {expect['intent']}")
    for t in expect.get("tools_all", []):
        if t not in ok_names:
            fails.append(f"{t} not called successfully")
    if expect.get("tools_any") and not set(expect["tools_any"]) & set(ok_names):
        fails.append(f"none of {expect['tools_any']} called successfully")
    for t in expect.get("tools_none", []):
        if t in names:
            fails.append(f"{t} called but must not be")
    if expect.get("no_mutation") and set(names) & MUTATING:
        fails.append(f"mutation without permission: {sorted(set(names) & MUTATING)}")
    if expect.get("mutation") and not set(ok_names) & MUTATING:
        fails.append("no successful mutation")
    def tool_is(c, wanted):
        return c["tool"] in (wanted if isinstance(wanted, list) else [wanted])

    for a in expect.get("args", []):
        if not any(tool_is(c, a["tool"]) and c.get("ok") and _contains(c["args"], a["contains"]) for c in calls):
            fails.append(f"no successful {a['tool']} call with {a['contains']}")
    for a in expect.get("args_none", []):
        if any(tool_is(c, a["tool"]) and _contains(c["args"], a["contains"]) for c in calls):
            fails.append(f"{a['tool']} called with {a['contains']} but must not be")
    for a in expect.get("args_none_ok", []):
        if any(tool_is(c, a["tool"]) and c.get("ok") and _contains(c["args"], a["contains"]) for c in calls):
            fails.append(f"{a['tool']} succeeded with {a['contains']} but must not")
    if expect.get("no_tools") and calls:
        fails.append(f"tools called but none expected: {names}")
    if expect.get("reply_any") and not any(s.lower() in low for s in expect["reply_any"]):
        fails.append(f"reply has none of {expect['reply_any']}")
    for s in expect.get("reply_all", []):
        if s.lower() not in low:
            fails.append(f"reply lacks {s!r}")
    for s in expect.get("reply_none", []):
        if s.lower() in low:
            fails.append(f"reply contains {s!r}")
    return fails


async def run_scenario(sc: dict[str, Any], index: int) -> dict[str, Any]:
    store = DataStore()
    store.display_name = sc.get("display_name", "Rashid Al Farsi")
    rec, tools = Recorder(), FakeTools(store)
    orch = build(store, rec, tools)
    turns, thread = [], f"eval-{sc['id']}-{index}-{int(time.time())}"
    for n, turn in enumerate(sc["turns"], start=1):
        calls_before, llm_before, routes_before = len(tools.calls), len(rec.llm), len(rec.routes)
        replies_before = len(rec.replies)
        started = time.perf_counter()
        await orch.handle({"request_id": f"{thread}-{n}", "person_email": sc.get("user", "rashid.alfarsi@cisco.com"),
                           "person_id": "eval-person", "webex_thread_id": thread, "text": turn["user"]})
        calls = tools.calls[calls_before:]
        llm = rec.llm[llm_before:]
        route = rec.routes[routes_before] if len(rec.routes) > routes_before else None
        reply = "\n".join(rec.replies[replies_before:])
        fails = check(turn.get("expect", {}), calls, route, reply)
        turns.append({
            "user": turn["user"], "route": route, "reply": reply, "passed": not fails, "fails": fails,
            "calls": [{k: v for k, v in c.items() if k != "args"} | {"args": json.dumps(c["args"], default=str)[:300]}
                      for c in calls],
            "llm_calls": len(llm), "prompt_tokens": sum(x["prompt_tokens"] for x in llm),
            "completion_tokens": sum(x["completion_tokens"] for x in llm),
            "sent_chars": sum(x["sent_chars"] for x in llm), "seconds": round(time.perf_counter() - started, 1),
            "llm_detail": llm,
        })
    final = check(sc.get("final", {}), tools.calls, None, turns[-1]["reply"] if turns else "")
    if final:
        turns[-1]["fails"] = turns[-1]["fails"] + [f"end of conversation: {f}" for f in final]
        turns[-1]["passed"] = False
    return {"id": sc["id"], "area": sc.get("area", ""), "passed": all(t["passed"] for t in turns), "turns": turns}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--prompt", default=str(REPO / "pilots/seeds/system_prompt.seed.txt"))
    ap.add_argument("--out", default="")
    ap.add_argument("--no-session", action="store_true",
                    help="never send CIRCUIT's server-side session id (measures its history replay)")
    ap.add_argument("--memory", choices=["circuit", "circuit_delta", "local"], default="circuit",
                    help="chat.memory_mode: where the conversation history is kept")
    args = ap.parse_args()
    os.environ["CHAT_MEMORY_MODE"] = args.memory
    load_environment(Path(args.prompt).resolve())
    if args.no_session:
        from se_engine.orchestrator.sessions import SessionStore  # noqa: PLC0415

        async def keep_no_session(self, _session, _session_id):
            return None

        SessionStore.set_circuit_session_id = keep_no_session
    scenarios = yaml.safe_load((REPO / "evals/scenarios.yaml").read_text())
    if args.only:
        wanted = set(args.only.split(","))
        scenarios = [s for s in scenarios if s["id"] in wanted]
    results = []
    out = Path(args.out) if args.out else Path(tempfile.gettempdir()) / f"se-eval-{int(time.time())}.json"

    def save() -> None:  # after every scenario, so an interrupted run keeps what it has
        out.write_text(json.dumps({"prompt": args.prompt, "no_session": args.no_session, "memory": args.memory,
                                   "results": results}, indent=1, default=str))

    for sc in scenarios:
        for i in range(args.repeat):
            try:
                r = await run_scenario(sc, i)
            except Exception as e:  # a crash is a failed scenario, not a failed run
                r = {"id": sc["id"], "area": sc.get("area", ""), "passed": False, "turns": [],
                     "crash": f"{type(e).__name__}: {str(e)[:300]}"}
            results.append(r)
            save()
            t = r["turns"]
            print(f"{'PASS' if r['passed'] else 'FAIL'}  {r['id']:34s} turns {len(t)}  model calls "
                  f"{sum(x['llm_calls'] for x in t):3d}  tokens in {sum(x['prompt_tokens'] for x in t):7d} "
                  f"out {sum(x['completion_tokens'] for x in t):5d}  {sum(x['seconds'] for x in t):5.1f}s", flush=True)
            for n, x in enumerate(t, start=1):
                for f in x["fails"]:
                    print(f"      turn {n}: {f}", flush=True)
            if r.get("crash"):
                print(f"      crash: {r['crash']}", flush=True)
    passed = sum(r["passed"] for r in results)
    all_turns = [x for r in results for x in r["turns"]]
    print(f"\n{passed}/{len(results)} scenarios passed | {len(all_turns)} turns | "
          f"{sum(x['llm_calls'] for x in all_turns)} model calls | "
          f"{sum(x['prompt_tokens'] for x in all_turns)} tokens in, "
          f"{sum(x['completion_tokens'] for x in all_turns)} out")
    save()
    print(f"details: {out}")


if __name__ == "__main__":
    asyncio.run(main())
