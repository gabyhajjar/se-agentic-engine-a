"""Deletes, several-row changes and outward actions wait for the person's "yes"."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import fakeredis
import pytest

from se_engine.orchestrator import confirm, engine
from se_engine.orchestrator.circuit_client import CircuitResponse
from se_engine.orchestrator.sessions import SessionStore

THREAD = "space-1"


def call(name: str, args: dict[str, Any], i: int = 0) -> dict[str, Any]:
    return {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


class ScriptedCircuit:
    """Router: write (or the given plan). Loop: one scripted response per call, then "ok"."""

    def __init__(self, script: list[list[dict[str, Any]]], plan: str = '["write"]') -> None:
        self.script = list(script)
        self.plan = plan
        self.loop_calls = 0

    async def complete_internal(self, **_kw):
        return CircuitResponse('{"intent": "write", "plan": %s, "reply": null}' % self.plan, None, "stop", "m", 1, 1)

    async def complete(self, **_kw):
        self.loop_calls += 1
        if self.script:
            return CircuitResponse("", "S1", "tool_calls", "m", 1, 1, tool_calls=self.script.pop(0))
        return CircuitResponse("I prepared that.", "S1", "stop", "m", 1, 1)


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def dispatch(self, name: str, args: dict[str, Any], _ctx: Any) -> dict[str, Any]:
        self.calls.append((name, args))
        if name == "query_table":
            return {"rows": [{"case_id": "697201455", "account_name": "Al Noor Banking Group",
                              "title": "Core switch crash loop", "severity": "sev1"}]}
        return {"ok": True}

    def ran(self, name: str) -> list[dict[str, Any]]:
        return [a for n, a in self.calls if n == name]


class AllowAll:
    async def allows(self, *_a: Any) -> bool:
        return True


class Audit:
    def __init__(self) -> None:
        self.actions: list[str] = []

    async def write(self, **kw: Any) -> None:
        self.actions.append(kw.get("action", ""))


async def _orch(monkeypatch: pytest.MonkeyPatch, circuit: ScriptedCircuit) -> tuple[Any, Recorder, Audit, list[str]]:
    monkeypatch.setenv("CHAT_MEMORY_MODE", "local")
    monkeypatch.setenv("POSTGRES_DSN", "postgresql+asyncpg://localhost:5432/t")
    rec, audit, replies = Recorder(), Audit(), []

    async def upsert_user(_db, **_kw):
        return SimpleNamespace(id=1, active=True, display_name="Test User")

    async def no_mirror(self, _session):
        return None

    class NoDb:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *_a):
            return False

    monkeypatch.setattr(engine, "upsert_user", upsert_user)
    monkeypatch.setattr(engine, "dispatch", rec.dispatch)
    monkeypatch.setattr(SessionStore, "_mirror_to_db", no_mirror)
    from se_engine.config import Settings

    settings = Settings()
    redis = fakeredis.aioredis.FakeRedis()
    orch = engine.Orchestrator(settings, redis, lambda: NoDb(), circuit,
                               SessionStore(settings, redis, None), audit, AllowAll(), None)

    async def reply(_request_id, _to, markdown):
        replies.append(markdown)

    orch._reply = reply
    return orch, rec, audit, replies


async def _say(orch: Any, text: str, who: str = "u@cisco.com") -> None:
    await orch.handle({"request_id": f"r-{text}", "person_email": who, "person_id": "p",
                       "webex_thread_id": THREAD, "text": text})


DELETE = call("delete_row", {"table": "activities", "pk_value": 5})


async def test_a_delete_waits_and_runs_once_on_yes(monkeypatch) -> None:
    orch, rec, audit, replies = await _orch(monkeypatch, ScriptedCircuit([[DELETE]]))
    await _say(orch, "delete activity 5")
    assert rec.ran("delete_row") == []
    assert "Waiting for your OK" in replies[-1] and "Delete activities row 5" in replies[-1]
    await _say(orch, "yes")
    assert rec.ran("delete_row") == [{"table": "activities", "pk_value": 5}]
    assert replies[-1].startswith("Done:") and "✓ Delete activities row 5" in replies[-1]
    await _say(orch, "yes")  # nothing left to confirm: runs nothing again
    assert len(rec.ran("delete_row")) == 1
    assert {"confirmation_requested", "confirmation_confirmed"} <= set(audit.actions)


async def test_no_cancels(monkeypatch) -> None:
    orch, rec, audit, replies = await _orch(monkeypatch, ScriptedCircuit([[DELETE]]))
    await _say(orch, "delete activity 5")
    await _say(orch, "no")
    assert rec.ran("delete_row") == [] and replies[-1].startswith("Cancelled")
    assert "confirmation_cancelled" in audit.actions


async def test_someone_elses_yes_confirms_nothing(monkeypatch) -> None:
    orch, rec, _audit, _replies = await _orch(monkeypatch, ScriptedCircuit([[DELETE]]))
    await _say(orch, "delete activity 5", who="u@cisco.com")
    await _say(orch, "yes", who="other@cisco.com")
    assert rec.ran("delete_row") == []
    await _say(orch, "yes", who="u@cisco.com")  # still waiting for the person who asked
    assert len(rec.ran("delete_row")) == 1


async def test_a_late_yes_is_told_it_expired(monkeypatch) -> None:
    orch, rec, _audit, replies = await _orch(monkeypatch, ScriptedCircuit([[DELETE]]))
    await _say(orch, "delete activity 5")
    later = confirm.time.time() + confirm.CONFIRM_WINDOW_SECONDS + 5
    monkeypatch.setattr(confirm.time, "time", lambda: later)
    await _say(orch, "yes")
    assert rec.ran("delete_row") == [] and "expired" in replies[-1]


async def test_anything_else_drops_the_held_change(monkeypatch) -> None:
    orch, rec, audit, replies = await _orch(monkeypatch, ScriptedCircuit([[DELETE]]))
    await _say(orch, "delete activity 5")
    await _say(orch, "actually, show my cases")
    assert "was dropped" in replies[-1] and "confirmation_dropped" in audit.actions
    await _say(orch, "yes")
    assert rec.ran("delete_row") == []


async def test_one_complete_row_runs_at_once(monkeypatch) -> None:
    insert = call("insert_row", {"table": "activities", "row": {"sav_id": "204551"}})
    orch, rec, _audit, replies = await _orch(monkeypatch, ScriptedCircuit([[insert]]))
    await _say(orch, "log an activity")
    assert len(rec.ran("insert_row")) == 1 and "Waiting for your OK" not in replies[-1]


async def test_several_rows_at_once_wait(monkeypatch) -> None:
    two = [call("insert_row", {"table": "activities", "row": {"sav_id": "1"}}, 0),
           call("insert_row", {"table": "activities", "row": {"sav_id": "2"}}, 1)]
    orch, rec, _audit, replies = await _orch(monkeypatch, ScriptedCircuit([two]))
    await _say(orch, "log two activities")
    assert rec.ran("insert_row") == [] and replies[-1].count("- Add to activities") == 2
    await _say(orch, "go ahead")
    assert len(rec.ran("insert_row")) == 2


async def test_a_second_row_later_in_the_turn_waits_and_the_first_is_reported(monkeypatch) -> None:
    script = [[call("update_row", {"table": "handoffs", "pk_value": 1, "changes": {"status": "accepted"}})],
              [call("update_row", {"table": "handoffs", "pk_value": 2, "changes": {"status": "accepted"}})]]
    orch, rec, _audit, replies = await _orch(monkeypatch, ScriptedCircuit(script))
    await _say(orch, "accept handoffs 1 and 2")
    assert [a["pk_value"] for a in rec.ran("update_row")] == [1]
    assert "Already done in this message" in replies[-1] and "Change handoffs row 2" in replies[-1]


async def test_an_escalation_shows_what_the_database_holds(monkeypatch) -> None:
    esc = call("escalate_tac_case", {"case_id": "697201455"})
    orch, rec, _audit, replies = await _orch(monkeypatch, ScriptedCircuit([[esc]]))
    await _say(orch, "escalate it")
    assert rec.ran("escalate_tac_case") == []
    assert "Escalate TAC case 697201455 (Al Noor Banking Group, Core switch crash loop, sev1" in replies[-1]


async def test_a_call_that_cannot_run_is_refused_not_held(monkeypatch) -> None:
    bad = call("delete_row", {"table": "activities"})  # no key
    orch, rec, _audit, replies = await _orch(monkeypatch, ScriptedCircuit([[bad]]))
    await _say(orch, "delete it")
    assert "Waiting for your OK" not in replies[-1] and rec.ran("delete_row") == []
    assert await orch.confirmations.take(THREAD, "u@cisco.com") is None


async def test_a_held_change_stops_the_rest_of_the_plan(monkeypatch) -> None:
    circuit = ScriptedCircuit([[DELETE]], plan='["write", "dashboard"]')
    orch, _rec, _audit, _replies = await _orch(monkeypatch, circuit)
    await _say(orch, "delete activity 5 and chart my activities")
    assert circuit.loop_calls == 2  # the write step only: no dashboard over data that has not changed


def test_the_policy() -> None:
    assert confirm.always_confirm("delete_row")
    assert confirm.always_confirm("escalate_tac_case") and confirm.always_confirm("create_case_space")
    assert confirm.always_confirm("approve_invite_drafts")
    assert not confirm.always_confirm("insert_row") and not confirm.always_confirm("update_row")
    assert not confirm.always_confirm("query_table") and not confirm.always_confirm("create_dashboard")
    assert [confirm.answer(t) for t in ("Yes!", "go ahead", "No.", "yes, but change the date")] == ["yes", "yes", "no", None]
