"""Route tests for the Interactions catalog (Lane Q: the 14 playbook
interactions).

- ``GET /api/interactions`` — catalog shape (14 entries, closed control
  kinds, every control ref resolvable), live-state join (setting values from
  RuntimeSettings.list_all(), app.rules enabled/exists, action kill switch,
  last_run folding from audit.events), read invariant (never audits).
- ``POST /api/interactions/{key}/run`` — trigger resolution per kind
  (scan-now:<leg> → downstream.interactions_scan_now, mbr:run →
  downstream.mbr_run), 404 unknown key, 409 no trigger, the
  ``interaction_run`` audit rows, and the downstream-error → 502 mapping.

Stub note: ``StubSessionFactory`` hands every session a COPY of the enqueued
queue, so each session re-reads from position 0. The GET route opens two
sessions — RuntimeSettings.list_all() (one settings query) and the route's
own (rules, then audit) — so position 0 must serve BOTH the settings-override
read (rows keyed on "key") and the rules read (rows keyed on "name"); rows
carry both fields, and each reader ignores the other's (list_all drops
unknown keys, the rules fold skips rows without a name). Position 1 is the
audit query.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from se_engine.actions import REGISTRY, action_setting_key
from se_engine.admin.downstream import DownstreamError
from se_engine.admin.routes.interactions import INTERACTIONS
from se_engine.sync.interactions import LEGS

pytestmark = pytest.mark.asyncio

_KINDS = {"setting", "rule", "action", "trigger", "prompt"}


async def _client(env: dict[str, Any], auth: bool = True) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=env["app"]),
        base_url="http://t",
        cookies=env["auth_cookies"] if auth else None,
    )


def _ts(hour: int, minute: int) -> datetime:
    return datetime(2026, 7, 7, hour, minute, 0, tzinfo=timezone.utc)


def _by_key(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {e["key"]: e for e in body["interactions"]}


def _control(entry: dict[str, Any], kind: str, ref: str) -> dict[str, Any]:
    (c,) = [c for c in entry["controls"]
            if c["kind"] == kind and c["ref"] == ref]
    return c


# ────────── catalog shape ──────────


async def test_catalog_has_14_entries_with_expected_shape(env):
    async with await _client(env) as c:
        resp = await c.get("/api/interactions",
                           headers={"X-Request-ID": "01ICAT"})
    assert resp.status_code == 200
    entries = resp.json()["interactions"]

    assert len(entries) == 14
    assert [e["id"] for e in entries] == list(range(1, 15))
    assert len({e["key"] for e in entries}) == 14

    # Statuses: ALL FOURTEEN live — #2's RAGaaS retrieval leg landed with
    # P8-7 R4 (win_stories collection + search_knowledge).
    assert all(e["status"] == "live" for e in entries)

    for e in entries:
        assert e["vignette"] and e["description"]
        assert isinstance(e["projects"], list) and e["projects"]
        assert e["controls"], f"{e['key']} has no controls"
        for control in e["controls"]:
            assert control["kind"] in _KINDS
            assert control["ref"] and control["label"]
            assert set(control) == {"kind", "ref", "label", "extra", "state"}
            if control["kind"] in ("prompt", "trigger"):
                assert control["state"] is None

    # Read invariant: the catalog GET never audits.
    assert [r for r in env["audit"].rows
            if r.get("request_id") == "01ICAT"] == []


async def test_every_control_ref_is_resolvable(env):
    async with await _client(env) as c:
        resp = await c.get("/api/interactions")
        settings_resp = await c.get("/api/settings")
    assert resp.status_code == 200 and settings_resp.status_code == 200
    setting_keys = {s["key"] for s in settings_resp.json()["settings"]}

    for e in resp.json()["interactions"]:
        for control in e["controls"]:
            kind, ref = control["kind"], control["ref"]
            if kind == "setting":
                # Setting refs must exist in the runtime-settings definitions
                # (list_all output = every definition).
                assert ref in setting_keys, f"{e['key']}: unknown setting {ref}"
            elif kind == "action":
                assert ref in REGISTRY, f"{e['key']}: unknown action {ref}"
                assert action_setting_key(ref) in setting_keys
            elif kind == "trigger":
                assert ref == "mbr:run" or (
                    ref.startswith("scan-now:")
                    and ref.split(":", 1)[1] in LEGS
                ), f"{e['key']}: unresolvable trigger {ref}"


async def test_missing_rules_flagged_exists_false(env):
    # Nothing enqueued → empty app.rules result: every rule control degrades
    # to exists=false / enabled=false instead of erroring.
    async with await _client(env) as c:
        resp = await c.get("/api/interactions")
    assert resp.status_code == 200
    rule_controls = [
        control
        for e in resp.json()["interactions"]
        for control in e["controls"]
        if control["kind"] == "rule"
    ]
    assert rule_controls  # the catalog does carry rule controls
    for control in rule_controls:
        assert control["state"] == {"enabled": False, "exists": False}


# ────────── live-state join ──────────


async def test_state_join_settings_rules_actions_last_run(env):
    env["session_factory"].enqueue(
        # Position 0 (read twice — see module docstring): a stored override
        # flipping the booth-gate leg off, plus two app.rules rows.
        [
            {"key": "interactions.booth_gate.enabled", "value": False,
             "updated_by": "gaby", "updated_at": None},
            {"key": "rule-row-1", "name": "won_deal_no_story",
             "enabled": True},
            {"key": "rule-row-2", "name": "influence_unlinked",
             "enabled": False},
        ],
        # Position 1: newest audit row per catalog audit action.
        [
            {"action": "interaction_booth_gate", "ts": _ts(8, 30),
             "result": "ok"},
            {"action": "signal_dm", "ts": _ts(9, 0), "result": "error"},
        ],
    )
    async with await _client(env) as c:
        resp = await c.get("/api/interactions",
                           headers={"X-Request-ID": "01IJOIN"})
    assert resp.status_code == 200
    entries = _by_key(resp.json())

    # Setting override folded in as the effective value.
    booth = entries["booth_ready_gate"]
    setting = _control(booth, "setting", "interactions.booth_gate.enabled")
    assert setting["state"] == {"value": False, "overridden": True}

    # An un-overridden setting reports its baseline (default true).
    signals = _control(entries["cold_deal_triage"], "setting",
                       "features.signals_enabled")
    assert signals["state"] == {"value": True, "overridden": False}

    # Rule state: present rows carry their enabled flag, absent → exists=false.
    harvester = entries["win_story_harvester"]
    assert _control(harvester, "rule", "won_deal_no_story")["state"] == {
        "enabled": True, "exists": True}
    whisper = entries["whisper_to_pipeline"]
    assert _control(whisper, "rule", "influence_unlinked")["state"] == {
        "enabled": False, "exists": True}
    sentinel = entries["commit_at_risk"]
    assert _control(sentinel, "rule", "commit_deal_at_risk")["state"] == {
        "enabled": False, "exists": False}

    # Action kill switch: no override stored → enabled (fail open).
    autopilot = entries["invite_autopilot"]
    action = _control(autopilot, "action", "approve_invite_drafts")
    assert action["state"] == {"enabled": True}

    # last_run folding: per catalog audit action, shared by #8 and #11
    # (both ride interaction_booth_gate), absent for prompt-only entries.
    assert booth["last_run"]["ts"].startswith("2026-07-07T08:30")
    assert booth["last_run"]["result"] == "ok"
    assert autopilot["last_run"] == booth["last_run"]
    assert harvester["last_run"]["result"] == "error"
    assert harvester["last_run"]["ts"].startswith("2026-07-07T09:00")
    assert entries["demo_deja_vu"]["last_run"] is None
    assert entries["handoff_risk_annex"]["last_run"] is None

    # #11's shared switch mirrors #8's — one leg governs both.
    autopilot_setting = _control(autopilot, "setting",
                                 "interactions.booth_gate.enabled")
    assert autopilot_setting["state"] == setting["state"]

    # Read invariant.
    assert [r for r in env["audit"].rows
            if r.get("request_id") == "01IJOIN"] == []


# ────────── run endpoint ──────────


async def test_run_scan_now_trigger_calls_worker_and_audits(env):
    env["downstream"].expect(
        "interactions_scan_now",
        {"booth_gate": {"candidates": 2, "delivered": 1, "suppressed": 1}},
    )
    async with await _client(env) as c:
        resp = await c.post("/api/interactions/booth_ready_gate/run",
                            headers={"X-Request-ID": "01IRUN1"})
    assert resp.status_code == 200
    assert resp.json()["booth_gate"]["delivered"] == 1

    (call,) = env["downstream"].calls
    assert call[0] == "interactions_scan_now"
    assert call[1]["leg"] == "booth_gate"
    assert call[1]["actor_email"] == "admin"

    (row,) = [r for r in env["audit"].rows
              if r.get("request_id") == "01IRUN1"]
    assert row["action"] == "interaction_run"
    assert row["resource"] == "interaction:booth_ready_gate"
    assert row["result"] == "ok"
    assert row["payload"]["trigger"] == "scan-now:booth_gate"


async def test_run_mbr_trigger_calls_mbr_run(env):
    env["downstream"].expect("mbr_run", {"posted": True, "findings": []})
    async with await _client(env) as c:
        resp = await c.post("/api/interactions/mbr_exception_ledger/run",
                            headers={"X-Request-ID": "01IRUN2"})
    assert resp.status_code == 200
    assert resp.json()["posted"] is True

    (call,) = env["downstream"].calls
    assert call[0] == "mbr_run"
    assert call[1]["dry_run"] is False  # portal button = a real run

    (row,) = [r for r in env["audit"].rows
              if r.get("request_id") == "01IRUN2"]
    assert row["action"] == "interaction_run"
    assert row["resource"] == "interaction:mbr_exception_ledger"
    assert row["result"] == "ok"
    assert row["payload"]["trigger"] == "mbr:run"


async def test_run_unknown_key_404(env):
    async with await _client(env) as c:
        resp = await c.post("/api/interactions/nope/run",
                            headers={"X-Request-ID": "01IRUN3"})
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"
    assert env["downstream"].calls == []
    assert [r for r in env["audit"].rows
            if r.get("request_id") == "01IRUN3"] == []


async def test_run_without_trigger_control_409(env):
    # #1 is prompt-only; #10 is a setting-only switch — neither is runnable.
    async with await _client(env) as c:
        resp1 = await c.post("/api/interactions/demo_deja_vu/run",
                             headers={"X-Request-ID": "01IRUN4"})
        resp2 = await c.post("/api/interactions/cold_deal_triage/run")
    assert resp1.status_code == 409
    assert resp1.json()["code"] == "conflict"
    assert resp2.status_code == 409
    assert env["downstream"].calls == []
    assert [r for r in env["audit"].rows
            if r.get("request_id") == "01IRUN4"] == []


async def test_run_downstream_error_audits_and_502(env):
    env["downstream"].expect_error(
        "interactions_scan_now",
        DownstreamError("worker", 503, "interactions scanner not wired"),
    )
    async with await _client(env) as c:
        resp = await c.post("/api/interactions/handoff_risk_annex/run",
                            headers={"X-Request-ID": "01IRUN5"})
    assert resp.status_code == 502
    assert resp.json()["code"] == "downstream"

    (row,) = [r for r in env["audit"].rows
              if r.get("request_id") == "01IRUN5"]
    assert row["action"] == "interaction_run"
    assert row["resource"] == "interaction:handoff_risk_annex"
    assert row["result"] == "error"
    assert "interactions scanner not wired" in row["error"]


# ────────── auth ──────────


async def test_interactions_requires_auth(env):
    async with await _client(env, auth=False) as c:
        get_resp = await c.get("/api/interactions")
        run_resp = await c.post("/api/interactions/booth_ready_gate/run")
    assert get_resp.status_code == 401
    assert run_resp.status_code == 401
    assert env["downstream"].calls == []


# ────────── catalog data honesty (module-level, no HTTP) ──────────


async def test_catalog_trigger_and_last_run_pairing():
    """Every scan-now trigger pairs with the leg's setting + audit action;
    prompt refs are phrases, not toggles (spot-check the static data)."""
    by_key = {e["key"]: e for e in INTERACTIONS}
    for key, leg in (
        ("handoff_risk_annex", "handoff_annex"),
        ("insight_to_play", "insight_dispatch"),
        ("booth_ready_gate", "booth_gate"),
        ("gap_closure_matchmaker", "gap_matchmaker"),
        ("expansion_radar", "expansion_radar"),
        ("gap_exposed_deal_guard", "deal_guard"),
    ):
        e = by_key[key]
        refs = {(c["kind"], c["ref"]) for c in e["controls"]}
        assert ("trigger", f"scan-now:{leg}") in refs
        assert ("setting", f"interactions.{leg}.enabled") in refs
        assert e["last_run_action"] == f"interaction_{leg}"
    assert by_key["mbr_exception_ledger"]["last_run_action"] == "mbr_digest"
    assert by_key["win_story_harvester"]["last_run_action"] == "signal_dm"
    assert by_key["cold_deal_triage"]["last_run_action"] == "signal_triage"
    assert by_key["invite_autopilot"]["last_run_action"] == (
        "interaction_booth_gate")
