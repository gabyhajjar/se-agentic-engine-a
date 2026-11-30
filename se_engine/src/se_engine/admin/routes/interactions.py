"""Interactions catalog (the 14 playbook interactions, Lane Q).

The SPA's Interactions control center reads ONE endpoint:

- ``GET  /api/interactions``           — the static catalog joined with live
  state: effective runtime-setting values, ``app.rules`` enabled/exists flags,
  action kill-switch state, and the latest audit row per interaction.
- ``POST /api/interactions/{key}/run`` — resolve the entry's trigger control
  and fire it via the worker (``scan-now:<leg>`` → interactions scanner leg,
  ``mbr:run`` → MBR exception ledger). 404 unknown key, 409 no trigger.

The catalog itself is code, not data: which interactions exist, what controls
they expose, and their vignettes come from
``architecture-portfolio/04-interaction-playbook.md`` (v1, approved
2026-07-07) and change with a deploy. Everything *live* about them —
settings, rules, action switches, last runs — is read fresh per request:

- setting values via ONE ``RuntimeSettings.list_all()`` call (the admin
  process constructs the store per-request, same as ``routes/settings.py``);
- rule state via ONE ``app.rules`` SELECT (missing rules are reported as
  ``exists=false``, never an error — seeds may lag the catalog);
- action switches from the same settings list (``actions.<name>.enabled``,
  default true when absent, matching ``dispatch()``'s fail-open semantics);
- ``last_run`` from ONE grouped ``DISTINCT ON`` query over ``audit.events``
  (the ``routes/workflows.py`` pattern), exposed as ``{ts, result}``.

Control kinds (closed set):

- ``setting`` — ref is a runtime-settings key; state ``{value, overridden}``.
- ``rule``    — ref is an ``app.rules`` name; state ``{enabled, exists}``.
- ``action``  — ref is a chat action name; state ``{enabled}`` resolved from
  ``actions.<ref>.enabled``.
- ``trigger`` — ref is a runnable job (``scan-now:<leg>`` | ``mbr:run``);
  fired by the run endpoint; state is null.
- ``prompt``  — informational chat behaviour; ref is the reply phrase; no
  toggle, state is null.

GET is read-only — no audit row. The run endpoint audits
``action="interaction_run"``, ``resource="interaction:<key>"``, ok/error.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import bindparam, text
from starlette.responses import JSONResponse

from se_engine.actions import action_setting_key
from se_engine.runtime_settings import RuntimeSettings

from ..downstream import DownstreamError
from ..route_helpers import request_id as get_request_id, write_audit

router = APIRouter(prefix="/api/interactions", tags=["interactions"])


def _store(request: Request) -> RuntimeSettings:
    # Per-request construction, matching routes/settings.py: the admin process
    # is a writer/reader-of-record — no cache/listener needed.
    return RuntimeSettings(
        request.app.state.session_factory, redis=request.app.state.redis
    )


def _control(
    kind: str, ref: str, label: str, extra: str | None = None
) -> dict[str, Any]:
    return {"kind": kind, "ref": ref, "label": label, "extra": extra}


# ────────── the static catalog (playbook v1, approved 2026-07-07) ──────────

INTERACTIONS: tuple[dict[str, Any], ...] = (
    {
        "id": 1,
        "key": "demo_deja_vu",
        "name": "Demo Deja Vu",
        "projects": [1, 4, 9],
        "status": "live",
        "vignette": (
            "Rami is about to burn his Thursday rebuilding an EVPN fabric demo "
            "for a bank PoV. The moment he logs the demo-prep activity, the bot "
            "replies: 'AST-041 EVPN Fabric Demo v3 is READY, owned by Mohamad, "
            "used twice this quarter in banking — reuse it?' One tap and his "
            "afternoon comes back."
        ),
        "description": (
            "When log_activity records a demo/PoV activity (or a next step "
            "mentions one), the same prompt turn queries data.assets for READY "
            "assets with matching BE tags and offers the top three. Accepting "
            "inserts an asset_usage row — audited and written back to the "
            "Asset_Usage sheet; declines are never re-offered in-session."
        ),
        "last_run_action": None,
        "controls": [
            _control(
                "prompt",
                "log a demo/PoV activity — the bot offers READY assets; "
                "accepting records asset_usage",
                "Reuse interceptor (chat)",
            ),
        ],
    },
    {
        "id": 2,
        "key": "win_story_harvester",
        "name": "Win-Story Harvester",
        "projects": [1, 4, 9, 6],
        "status": "live",
        "vignette": (
            "Tuesday's SFDC import flips a DEWA SD-WAN deal to closed-won; by "
            "9:05 the SE gets a DM: 'You won DEWA — I drafted the story from 9 "
            "activities, two demos, the pack you pulled, and the joint PoV. "
            "Confirm?' She edits one line, taps save, and the win is on the "
            "wall by Friday."
        ),
        "description": (
            "The importer's closed-won signal DMs the winning SE with evidence "
            "counts and the save-win-story call to action (suppressed when a "
            "story exists, cooldown-deduped); the chat prompt drafts and "
            "inserts the win_stories row on reply. The won_deal_no_story "
            "anti-join rule chases dodgers. Retrieval leg live (P8-7): "
            "reusable stories publish to the win_stories collection and are "
            "citable via search_knowledge ('how did we beat competitor X?'); "
            "flipping reusable off removes the story from retrieval."
        ),
        "last_run_action": "signal_dm",
        "controls": [
            _control(
                "setting", "features.signals_enabled",
                "Importer-signals consumer",
                extra="Shared with Cold-Deal Triage (#10) — one switch governs "
                      "both signal reactions.",
            ),
            _control("rule", "won_deal_no_story",
                     "Won-deal-with-no-story chaser rule"),
            _control("prompt", "save win story for <deal_id>",
                     "Draft + save the story (chat)"),
        ],
    },
    {
        "id": 3,
        "key": "whisper_to_pipeline",
        "name": "Whisper-to-Pipeline",
        "projects": [10, 1],
        "status": "live",
        "vignette": (
            "Umair DMs 'log influence: MBR-107 tipped me on Falcon Utilities "
            "OT refresh' and forgets it. Five days later the SAV owner gets a "
            "nudge — 'MBR-107's tip is still unattached, make it an idea?' — "
            "and one reply later a funnel_creation row exists with the tip "
            "stamped on it forever."
        ),
        "description": (
            "The influence_unlinked rule nudges the recorder when an "
            "influence_events row ages past the SLA with no linked idea or "
            "deal. Replying runs the new_creation_idea prompt, inserting "
            "funnel_creation and backfilling "
            "influence_events.related_idea_id — Engine 10's "
            "influence-on-pipeline measure becomes a pure join."
        ),
        "last_run_action": None,
        "controls": [
            _control("rule", "influence_unlinked",
                     "Unattached-influence nudge rule"),
            _control("prompt", "log influence / make it an idea",
                     "Capture + convert (chat)"),
        ],
    },
    {
        "id": 4,
        "key": "pov_bench_broker",
        "name": "PoV Bench Broker",
        "projects": [1, 2, 10],
        "status": "live",
        "vignette": (
            "Tariq's ministry deal needs a two-week SD-WAN PoV he has zero "
            "calendar for. He asks 'who can run this PoV?' and gets a ranked "
            "bench — two gold partners, one demoted with the reason shown "
            "('open execution_quality gap'), plus a certified community expert "
            "— and goes to his customer meeting instead."
        ),
        "description": (
            "One prompt runs three secure_query reads: partners matched on "
            "focus/coverage, an exclusion pass over partner_gaps with the "
            "demotion reason shown (never silent), and a community-members "
            "bench. Picking a partner inserts a partner_motions row and "
            "notifies the PAM."
        ),
        "last_run_action": None,
        "controls": [
            _control(
                "prompt",
                "who can run this PoV for <deal>? — ranked partner bench with "
                "gap demotions + community experts",
                "PoV bench broker (chat)",
            ),
        ],
    },
    {
        "id": 5,
        "key": "handoff_risk_annex",
        "name": "Handoff Risk Annex",
        "projects": [3, 2, 1, 7],
        "status": "live",
        "vignette": (
            "Jawad's delivery lead gets the usual 'handoff requested' card — "
            "but this time with an annex: an open sev2 TAC case, prevention "
            "pattern #7, the vertical pack's operational notes, and a red flag "
            "that the delivery partner has an open execution_quality gap. His "
            "rejection reason lands as a drafted partner_feedback row instead "
            "of dying in a cell."
        ),
        "description": (
            "The scanner leg joins requested handoffs to open tac_cases, "
            "matching prevention_patterns, vertical-pack notes, and partner "
            "gaps/feedback, then DMs the annex with the request. Accept/reject "
            "via chat writes the decision back to the Handoffs sheet; "
            "partner-related rejections draft partner_feedback for the PAM."
        ),
        "last_run_action": "interaction_handoff_annex",
        "controls": [
            _control("setting", "interactions.handoff_annex.enabled",
                     "Handoff-annex scanner leg"),
            _control("trigger", "scan-now:handoff_annex",
                     "Scan handoffs now"),
            _control("prompt", "accept/reject handoff <id>",
                     "Decide the handoff (chat)"),
        ],
    },
    {
        "id": 6,
        "key": "commit_at_risk",
        "name": "Commit-at-Risk Sentinel",
        "projects": [3, 1],
        "status": "live",
        "vignette": (
            "Tuesday before MBR, the AM on the National Bank deal gets a red "
            "DM: 'Your commit deal ($480k, closes this quarter) has a TAC case "
            "open at sev1, silent 6 days.' Thursday nobody discovers the risk "
            "live in front of the director — it was chased two days earlier."
        ),
        "description": (
            "The commit_deal_at_risk join rule crosses open sev1/sev2 "
            "tac_cases carrying a deal_id with commit-forecast funnel rows, "
            "DMing the AM and SE under nudge_log cooldowns and rolling the "
            "aggregate up to the MBR-prep space. Resolution is measured "
            "automatically: the case resolves or the next import moves the "
            "forecast."
        ),
        "last_run_action": None,
        "controls": [
            _control("rule", "commit_deal_at_risk",
                     "Commit-at-risk sentinel rule"),
        ],
    },
    {
        "id": 7,
        "key": "insight_to_play",
        "name": "Insight-to-Play",
        "projects": [6, 1, 7],
        "status": "live",
        "vignette": (
            "Hussein curates an insight on new central-bank cloud-residency "
            "rules; within minutes the SEs owning open banking accounts each "
            "get a play card — 'you own 2 open deals at FirstGulf: log an "
            "outreach or spin an idea?' One tap and a funnel_creation row is "
            "born with the insight's fingerprint on it."
        ),
        "description": (
            "The dispatch leg matches newly curated insights to owners of "
            "open pipeline by vertical/BE-tag overlap, fanning out to the top "
            "pairs by deal value with per-insight-per-SAV cooldowns. The chat "
            "reply inserts funnel_creation prefilled with the value "
            "hypothesis and source_insight_id, so dollars-per-insight becomes "
            "a join."
        ),
        "last_run_action": "interaction_insight_dispatch",
        "controls": [
            _control("setting", "interactions.insight_dispatch.enabled",
                     "Insight-dispatch scanner leg"),
            _control("trigger", "scan-now:insight_dispatch",
                     "Dispatch curated insights now"),
            _control("prompt", "new idea from insight <id> for <sav>",
                     "Spin the idea (chat)"),
        ],
    },
    {
        "id": 8,
        "key": "booth_ready_gate",
        "name": "Booth-Ready Gate",
        "projects": [5, 4, 1],
        "status": "live",
        "vignette": (
            "Twelve days before the flagship expo the bot DMs Mohamad: "
            "'EVT-014 features AST-077 IoT OT demo — readiness is "
            "needs_refresh.' He fixes the demo pod that week instead of "
            "discovering it dead in front of a customer; at T-7 anything "
            "still red escalates to the events space."
        ),
        "description": (
            "The T-14/T-7 leg explodes events.featured_asset_ids against "
            "data.assets readiness, DMs the owners of not-ready assets, and "
            "escalates the still-red list to the events space. Post-event, "
            "the demo-usage prompt fans one chat reply into asset_usage rows "
            "for the demo-to-stage-progress evidence chain."
        ),
        "last_run_action": "interaction_booth_gate",
        "controls": [
            _control("setting", "interactions.booth_gate.enabled",
                     "Booth-gate scanner leg",
                     extra="Also drives Invite Autopilot (#11) — the invite "
                           "drafting rides this leg."),
            _control("trigger", "scan-now:booth_gate",
                     "Run the T-minus readiness check now"),
            _control("prompt", "log demo usage for <event_id>: AST-x, AST-y",
                     "Post-event demo telemetry (chat)"),
        ],
    },
    {
        "id": 9,
        "key": "gap_closure_matchmaker",
        "name": "Gap-Closure Matchmaker",
        "projects": [2, 4, 10],
        "status": "live",
        "vignette": (
            "Abdallah logs a technical_skills gap for AlphaData on security; "
            "the bot replies with a planned SASE enablement session, a "
            "matching learning path, and a certified expert who can mentor. "
            "After the session is delivered it circles back — 'close gap "
            "#12?' — attendance count in hand."
        ),
        "description": (
            "The leg matches open technical-skills partner gaps to planned "
            "enablement_sessions, learning paths, and community mentors. "
            "Accepting stamps partner_gaps.linked_session_id back to the "
            "sheet, so 'which training closed which gap' is a key instead of "
            "a memory."
        ),
        "last_run_action": "interaction_gap_matchmaker",
        "controls": [
            _control("setting", "interactions.gap_matchmaker.enabled",
                     "Gap-matchmaker scanner leg"),
            _control("trigger", "scan-now:gap_matchmaker",
                     "Match open gaps now"),
            _control(
                "prompt",
                "link gap <id> to session <id> / book enablement for gap <id>",
                "Link or book the fix (chat)",
            ),
        ],
    },
    {
        "id": 10,
        "key": "cold_deal_triage",
        "name": "Cold-Deal Triage",
        "projects": [1, 10, 6],
        "status": "live",
        "vignette": (
            "Monday's SFDC drop lands three brand-new deals at accounts "
            "nobody has touched in months — the classic sign a consultant "
            "wrote the tender spec around a competitor. The triage post "
            "reads: '3 deals arrived cold. Nearest community contacts: "
            "MBR-042 (banking, Dubai) for two; no coverage for the third.'"
        ),
        "description": (
            "The signals consumer anti-joins newly imported deals against "
            "recent activities and prior pipeline on the SAV, then posts a "
            "grouped 🧊 triage to the governance space with the nearest "
            "community contacts. Follow-ups log the shaping activity or file "
            "a competitive insight, so every deal gains a provenance story."
        ),
        "last_run_action": "signal_triage",
        "controls": [
            _control(
                "setting", "features.signals_enabled",
                "Importer-signals consumer",
                extra="Shared with Win-Story Harvester (#2) — one switch "
                      "governs both signal reactions.",
            ),
        ],
    },
    {
        "id": 11,
        "key": "invite_autopilot",
        "name": "Invite Autopilot",
        "projects": [5, 1, 10, 3],
        "status": "live",
        "vignette": (
            "Six weeks before the Q2 energy roadshow, instead of begging AMs "
            "for names, Karim finds one review card: 40 drafted invites from "
            "commit-stage deals, qualifying ideas, community members, and "
            "uncaptured GITEX no-shows — one row flagged red for an open sev1 "
            "TAC case. He prunes five rows, taps approve, and Event_Invites "
            "fills itself."
        ),
        "description": (
            "The invite drafting rides the booth-gate scanner leg: inside the "
            "45-day event window it assembles candidates from pipeline, "
            "members, and prior event_captures, stashes the draft, and posts "
            "ONE review card to the events space. Approving batch-inserts the "
            "event_invites rows all-or-nothing, written back to the workbook."
        ),
        "last_run_action": "interaction_booth_gate",
        "controls": [
            _control("setting", "interactions.booth_gate.enabled",
                     "Booth-gate scanner leg",
                     extra="The drafting rides the booth-gate leg (#8) — this "
                           "one switch governs both."),
            _control("action", "approve_invite_drafts",
                     "Approve-invites chat action"),
            _control("prompt", "approve invites for <event_id>",
                     "Approve the drafted list (chat)"),
        ],
    },
    {
        "id": 12,
        "key": "expansion_radar",
        "name": "Expansion Radar",
        "projects": [3, 1, 7, 4],
        "status": "live",
        "vignette": (
            "The Emirates Steel observability rollout wraps and goes quiet. "
            "Three weeks later the AM gets a nudge: 'Delivery done, zero open "
            "pipeline on this SAV — two energy use-case cards fit, and we won "
            "a similar expansion at a peer account. Draft a creation idea?' "
            "One tap and the account never falls into the dead zone between "
            "delivery and renewal."
        ),
        "description": (
            "The leg anti-joins completed deliveries against open rows in "
            "funnel, internal_funnel, and funnel_creation; when a SAV is "
            "empty it assembles matching use-case cards and peer win stories "
            "and nudges the AM + SE once per SAV with a long cooldown. "
            "Accepting inserts a prefilled funnel_creation row, from which "
            "the existing staleness rules take over."
        ),
        "last_run_action": "interaction_expansion_radar",
        "controls": [
            _control("setting", "interactions.expansion_radar.enabled",
                     "Expansion-radar scanner leg"),
            _control("trigger", "scan-now:expansion_radar",
                     "Scan for whitespace now"),
            _control("prompt", "new creation idea for <sav>",
                     "Draft the expansion idea (chat)"),
        ],
    },
    {
        "id": 13,
        "key": "gap_exposed_deal_guard",
        "name": "Gap-Exposed Deal Guard",
        "projects": [2, 1, 4],
        "status": "live",
        "vignette": (
            "A three-week-old open technical_skills gap on AlphaData meets "
            "tonight's scan finding AlphaData named on Rania's $1.2M "
            "security-tagged proposal. Rania and the PAM each get a card with "
            "three honest options — book the enablement fix, swap the "
            "partner, or accept the risk — before the AM commits a delivery "
            "date."
        ),
        "description": (
            "The leg bridges partner_gaps → partners → late-stage "
            "funnel/internal_funnel deals naming that partner with "
            "overlapping BE tags, ranking findings by pipeline dollars at "
            "risk. The three chat CTAs insert the enablement session, edit "
            "partner_names, or set the gap to accepted_risk — all audited and "
            "written back to both workbooks."
        ),
        "last_run_action": "interaction_deal_guard",
        "controls": [
            _control("setting", "interactions.deal_guard.enabled",
                     "Deal-guard scanner leg"),
            _control("trigger", "scan-now:deal_guard",
                     "Scan gap-exposed deals now"),
            _control(
                "prompt",
                "book enablement for gap <g> / swap partner on <deal> / "
                "accept risk on gap <g>",
                "Three honest options (chat)",
            ),
        ],
    },
    {
        "id": 14,
        "key": "mbr_exception_ledger",
        "name": "MBR Exception Ledger",
        "projects": [8, 1, 2, 3, 9],
        "status": "live",
        "vignette": (
            "Monday before MBR the leadership space gets one post: the top "
            "exceptions by dollars and severity, funnel moves since last MBR, "
            "and a scorecard — 'of last MBR's 14 decisions, 11 closed.' In "
            "the room the manager dictates three calls; by lunch each is a "
            "dated next_step the nudge fabric enforces."
        ),
        "description": (
            "The worker consolidates findings across every enabled app.rules "
            "row, pulls stage/amount deltas since the last baseline, computes "
            "team-level measure tiles, and posts the ledger to the leadership "
            "space; the next run diffs decision fields against the stored "
            "snapshot for the closure scorecard. The whole rule fabric feeds "
            "it — individual rules are governed on the Rules page."
        ),
        "last_run_action": "mbr_digest",
        "controls": [
            _control("trigger", "mbr:run",
                     "Run the MBR exception ledger now",
                     extra="Dry-run supported via POST /api/mbr/run."),
        ],
    },
)

_BY_KEY: dict[str, dict[str, Any]] = {e["key"]: e for e in INTERACTIONS}

# Live-state lookups derived once from the catalog.
_RULE_REFS: list[str] = sorted({
    c["ref"] for e in INTERACTIONS for c in e["controls"] if c["kind"] == "rule"
})
_LAST_RUN_ACTIONS: list[str] = sorted({
    e["last_run_action"] for e in INTERACTIONS if e["last_run_action"]
})


# ────────── routes ──────────


@router.get("")
async def list_interactions(request: Request) -> JSONResponse:
    """The catalog + live state. Read-only — no audit row."""
    # ONE settings read: effective values for setting AND action controls.
    settings_rows = await _store(request).list_all()
    values: dict[str, Any] = {r["key"]: r["value"] for r in settings_rows}
    overridden: dict[str, bool] = {
        r["key"]: r["overridden"] for r in settings_rows
    }

    factory = request.app.state.session_factory
    async with factory() as db:
        # ONE app.rules SELECT for every rule control in the catalog.
        rule_rows = (
            await db.execute(
                text(
                    "SELECT name, enabled FROM app.rules WHERE name IN :names"
                ).bindparams(bindparam("names", expanding=True)),
                {"names": _RULE_REFS},
            )
        ).mappings().all()
        # ONE grouped query: newest audit row per catalog audit action
        # (the routes/workflows.py DISTINCT ON pattern).
        audit_rows = (
            await db.execute(
                text(
                    "SELECT DISTINCT ON (action) action, ts, result "
                    "  FROM audit.events "
                    " WHERE action IN :actions "
                    " ORDER BY action, ts DESC"
                ).bindparams(bindparam("actions", expanding=True)),
                {"actions": _LAST_RUN_ACTIONS},
            )
        ).mappings().all()

    rules: dict[str, bool] = {}
    for r in rule_rows:
        name = r.get("name")
        if name is not None:
            rules[name] = bool(r.get("enabled"))

    last_runs: dict[str, dict[str, Any]] = {}
    for r in audit_rows:
        action = r.get("action")
        if action is None:
            continue
        ts = r.get("ts")
        last_runs[action] = {
            "ts": ts.isoformat() if hasattr(ts, "isoformat") else ts,
            "result": r.get("result"),
        }

    def _state(control: dict[str, Any]) -> dict[str, Any] | None:
        kind, ref = control["kind"], control["ref"]
        if kind == "setting":
            return {"value": values.get(ref),
                    "overridden": bool(overridden.get(ref, False))}
        if kind == "rule":
            return {"enabled": rules.get(ref, False), "exists": ref in rules}
        if kind == "action":
            # Absent override = enabled (fail open, same as dispatch()).
            return {"enabled": bool(values.get(action_setting_key(ref), True))}
        return None  # trigger / prompt carry no live state

    interactions = []
    for entry in INTERACTIONS:
        interactions.append({
            "id": entry["id"],
            "key": entry["key"],
            "name": entry["name"],
            "projects": entry["projects"],
            "status": entry["status"],
            "vignette": entry["vignette"],
            "description": entry["description"],
            "last_run_action": entry["last_run_action"],
            "last_run": (last_runs.get(entry["last_run_action"])
                         if entry["last_run_action"] else None),
            "controls": [
                {**control, "state": _state(control)}
                for control in entry["controls"]
            ],
        })
    return JSONResponse({"interactions": interactions})


@router.post("/{key}/run")
async def run_interaction(key: str, request: Request) -> JSONResponse:
    """Fire the entry's trigger control via the worker."""
    entry = _BY_KEY.get(key)
    if entry is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found",
                    "message": f"unknown interaction: {key}"},
        )
    trigger = next(
        (c for c in entry["controls"] if c["kind"] == "trigger"), None
    )
    if trigger is None:
        raise HTTPException(
            status_code=409,
            detail={"code": "conflict",
                    "message": f"interaction {key!r} has no runnable trigger"},
        )

    ref: str = trigger["ref"]
    downstream = request.app.state.downstream
    try:
        if ref == "mbr:run":
            result = await downstream.mbr_run(
                dry_run=False,
                request_id=get_request_id(request),
                actor_email=request.state.actor_email,
            )
        else:  # "scan-now:<leg>" — the only other trigger form in the catalog
            result = await downstream.interactions_scan_now(
                leg=ref.split(":", 1)[1],
                request_id=get_request_id(request),
                actor_email=request.state.actor_email,
            )
    except DownstreamError as e:
        await write_audit(
            request, action="interaction_run", result="error",
            resource=f"interaction:{key}", payload={"trigger": ref},
            error=str(e),
        )
        raise

    await write_audit(
        request, action="interaction_run", result="ok",
        resource=f"interaction:{key}",
        payload={"trigger": ref, "downstream_response": result},
    )
    return JSONResponse(result)
