"""prepare_demo (Daily Brief demo): one idempotent reset, heavily seam-faked.

Every boundary is faked at the module it is looked up through: the pilots
generator (`_load_generator`), the sharepoint facade functions on ``prep.sp``,
the detector poll on a fake supervisor, ``httpx.AsyncClient`` for the adapter's
room-delete hop, Redis space tracking, the audit writer pair (fire-and-forget
``audit.write`` + same-tx ``write_audit_event``), and the dashboard seeder.
The fake session answers the step-0 preflight queries by SQL text, so the
abort-fast contract and the DELETE-not-TRUNCATE nudge reset are both
observable without a database.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

import se_engine.demo.prepare as prep
from se_engine.actions.create_case_space import SPACES_TRACKING_KEY
from se_engine.demo.prepare import prepare_demo

AUTHZ = object()
TABLE_REGISTRY = object()


class _Result:
    def __init__(self, first_row: Any = None) -> None:
        self._first = first_row

    def first(self) -> Any:
        return self._first


class FakeSession:
    """Routes on SQL text: preflight lookups, the nudge DELETE, owner lookup."""

    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state

    async def __aenter__(self) -> "FakeSession":
        return self

    async def __aexit__(self, *a: Any) -> None:
        return None

    async def commit(self) -> None:
        self.state["ops"].append(("commit", None, self))

    async def execute(self, stmt: Any, params: Any = None) -> _Result:
        sql = " ".join(str(stmt).split())
        self.state["ops"].append(("execute", sql, self))
        pf = self.state["preflight"]
        if "FROM app.dictionary_keys" in sql:
            return _Result(pf["key_row"])
        if "FROM app.taxonomy_values" in sql:
            return _Result(pf["tax_row"])
        if "FROM app.table_registry" in sql:
            return _Result(pf["registry"].get(params["n"]))
        if "DELETE FROM app.nudge_log" in sql:
            return _Result()
        if "FROM app.users" in sql:
            return _Result(self.state["owner_row"])
        raise AssertionError(f"unexpected SQL reached the session: {sql}")


class FakeRedis:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state

    async def smembers(self, key: str) -> list[Any]:
        assert key == SPACES_TRACKING_KEY
        return list(self.state["rooms"])

    async def srem(self, key: str, member: str) -> None:
        assert key == SPACES_TRACKING_KEY
        self.state["srems"].append(member)


class FakeAudit:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state

    async def write(self, **kwargs: Any) -> None:
        self.state["audits"].append(kwargs)


class DictRuntime:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values

    async def get(self, key: str) -> Any:
        return self.values.get(key)


def _wb(tmp_path: Path, name: str) -> Path:
    p = tmp_path / name
    p.write_bytes(b"wb:" + name.encode())
    return p


def _compliant_preflight() -> dict[str, Any]:
    return {
        "key_row": SimpleNamespace(pattern=r"^[0-9]{7,9}$"),
        "tax_row": SimpleNamespace(active=True),
        "registry": {
            table: SimpleNamespace(columns=[{"name": c} for c in cols])
            for table, cols in prep.CONTRACT_COLUMNS.items()
        },
    }


@pytest.fixture
def patched(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    state: dict[str, Any] = {
        "ops": [],  # (kind, payload, session) across every session
        "preflight": _compliant_preflight(),
        "owner_row": SimpleNamespace(id=3, webex_email="mgr@cisco.com"),
        "generated": {},  # name -> Path answered by the stub generate_all
        "gen_calls": 0,
        "puts": [],  # (graph_item_id, bytes) workbook uploads
        "put_boom": set(),  # graph item ids whose put_content raises
        "drop_children": [],  # list_folder answer for the import drop
        "drop_uploads": [],  # (path, bytes) restores into the drop
        "polls": 0,
        "rooms": [],  # smembers answer (bytes and str both exercised)
        "srems": [],
        "deletes": [],  # adapter DELETE urls
        "delete_boom": set(),  # room ids whose adapter delete raises
        "audits": [],  # fire-and-forget audit.write calls
        "audit_events": [],  # same-tx write_audit_event calls
        "dashboard_calls": [],
        "dashboard_out": {"id": "dash-1", "url": "http://dash/1?t=tok", "created": True},
    }

    monkeypatch.setenv("PILOTS_DIR", str(tmp_path))
    # The Graph item ids come from the secret SHAREPOINT_FILE_IDS, not a file.
    monkeypatch.setenv(
        "SHAREPOINT_FILE_IDS",
        json.dumps({"engine1.xlsx": "item-1", "engine2.xlsx": "item-2", "engine3.xlsx": "item-3"}),
    )

    def fake_load_generator() -> Any:
        state["gen_calls"] += 1
        return SimpleNamespace(
            generate_all=lambda *, out_root: dict(state["generated"]),
            sample_data=SimpleNamespace(ANCHOR="2026-07-20"),
        )

    async def fake_list_folder(path: str, *, request_id: str) -> list[dict[str, Any]]:
        assert path == prep.IMPORT_DROP
        return list(state["drop_children"])

    async def fake_upload_to_path(path: str, content: bytes, *, request_id: str) -> None:
        state["drop_uploads"].append((path, content))

    async def fake_put_content(item_id: str, content: bytes, *, request_id: str) -> None:
        if item_id in state["put_boom"]:
            raise RuntimeError("graph 503")
        state["puts"].append((item_id, content))

    async def fake_run_once(arg: Any) -> Any:
        assert arg is None
        state["polls"] += 1
        return SimpleNamespace(tables_polled=8, changes_emitted=3)

    async def fake_audit_event(session: Any, **kwargs: Any) -> None:
        state["audit_events"].append(kwargs)
        state["ops"].append(("audit", kwargs, session))

    async def fake_ensure(ctx: Any, **kwargs: Any) -> dict[str, Any]:
        state["dashboard_calls"].append({"ctx": ctx, **kwargs})
        return dict(state["dashboard_out"])

    class FakeResponse:
        def raise_for_status(self) -> None:
            return None

    class FakeAsyncClient:
        def __init__(self, timeout: Any = None) -> None:
            self.timeout = timeout

        async def __aenter__(self) -> "FakeAsyncClient":
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def delete(self, url: str, headers: Any = None) -> FakeResponse:
            state["deletes"].append(url)
            if url.rsplit("/", 1)[1] in state["delete_boom"]:
                raise httpx.ConnectError("adapter down")
            return FakeResponse()

    class FakeSettings:
        ADAPTER_INTERNAL_URL = "http://adapter.local:8000/"
        REDIS_STREAM_WRITEBACK_MAXLEN = 10_000

    monkeypatch.setattr(prep, "_load_generator", fake_load_generator)
    monkeypatch.setattr(prep.sp, "list_folder", fake_list_folder)
    monkeypatch.setattr(prep.sp, "upload_to_path", fake_upload_to_path)
    monkeypatch.setattr(prep.sp, "put_content", fake_put_content)
    monkeypatch.setattr(prep, "write_audit_event", fake_audit_event)
    monkeypatch.setattr(prep, "ensure_daily_brief_dashboard", fake_ensure)
    monkeypatch.setattr(prep, "get_settings", lambda: FakeSettings())
    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    async def run(**kwargs: Any) -> prep.PrepareReport:
        return await prepare_demo(
            session_factory=lambda: FakeSession(state),
            redis=FakeRedis(state),
            audit=FakeAudit(state),
            authz=AUTHZ,
            table_registry=TABLE_REGISTRY,
            runtime=DictRuntime(
                {
                    "brief.quarter": "FY27Q1",
                    "brief.se_email": "se@cisco.com",
                    "brief.dashboard_title": "Morning Brief",
                }
            ),
            supervisor=SimpleNamespace(
                sync_detector=SimpleNamespace(run_once=fake_run_once)
            ),
            request_id="req-prep-1",
            actor_email="gaby@cisco.com",
            **kwargs,
        )

    state["run"] = run
    return state


# ── step 0: the contract preflight aborts BEFORE any side effect ─────────────


async def test_preflight_aborts_on_old_case_id_pattern(patched: dict[str, Any]) -> None:
    patched["preflight"]["key_row"] = SimpleNamespace(pattern=r"^[0-9]{9}$")
    report = await patched["run"]()

    assert report.aborted is True
    assert report.contract_ok is False
    assert len(report.warnings) == 1
    assert "case_id pattern" in report.warnings[0]

    # Nothing after step 0 ran: no generator, no uploads, no poll, no nudge
    # wipe, no space sweep, no dashboard seeding.
    assert report.anchor == ""
    assert patched["gen_calls"] == 0
    assert patched["puts"] == [] and patched["drop_uploads"] == []
    assert patched["polls"] == 0
    assert patched["deletes"] == [] and patched["srems"] == []
    assert patched["dashboard_calls"] == []
    assert not any(kind == "commit" for kind, *_ in patched["ops"])

    (audit,) = patched["audits"]
    assert (audit["action"], audit["result"]) == ("demo_prepare", "error")
    assert audit["payload"]["aborted"] is True
    assert audit["error"] and "case_id pattern" in audit["error"]


async def test_preflight_aborts_on_missing_registry_columns(
    patched: dict[str, Any],
) -> None:
    # JSONB may surface as TEXT — the str branch json.loads its way through.
    patched["preflight"]["registry"]["tac_cases"] = SimpleNamespace(
        columns=json.dumps([{"name": "cc_emails"}])
    )
    report = await patched["run"]()

    assert report.aborted is True and report.contract_ok is False
    (warning,) = report.warnings
    assert "registry tac_cases missing columns" in warning
    assert "severity_since" in warning and "status_since" in warning
    assert patched["gen_calls"] == 0


# ── happy path: the full reset in one pass ───────────────────────────────────


async def test_happy_path_full_reset(patched: dict[str, Any], tmp_path: Path) -> None:
    patched["generated"] = {
        "engine1.xlsx": _wb(tmp_path, "engine1.xlsx"),
        "engine3.xlsx": _wb(tmp_path, "engine3.xlsx"),
        "sfdc_export.xlsx": _wb(tmp_path, "sfdc_export.xlsx"),
    }
    patched["rooms"] = [b"R1", "R2"]  # bytes AND str both decode
    report = await patched["run"](recreate_dashboard=True)

    assert report.warnings == []
    assert report.aborted is False and report.contract_ok is True
    assert report.anchor == "2026-07-20"

    # Workbooks land on their known Graph item ids; the sfdc_ file goes to the
    # import drop instead (absent there → restored).
    assert sorted(report.workbooks_uploaded) == ["engine1.xlsx", "engine3.xlsx"]
    assert sorted(patched["puts"]) == [
        ("item-1", b"wb:engine1.xlsx"),
        ("item-3", b"wb:engine3.xlsx"),
    ]
    assert patched["drop_uploads"] == [
        ("Imports/SFDC/sfdc_export.xlsx", b"wb:sfdc_export.xlsx")
    ]
    assert report.import_drop_restored is True

    assert patched["polls"] == 1
    assert report.poll == {"tables_polled": 8, "changes_emitted": 3}

    # Nudge reset: a DELETE (not TRUNCATE), audited on the SAME session
    # strictly before its commit.
    i = next(
        i
        for i, (kind, payload, _s) in enumerate(patched["ops"])
        if kind == "execute" and "DELETE FROM app.nudge_log" in payload
    )
    delete_op, audit_op, commit_op = patched["ops"][i : i + 3]
    assert audit_op[0] == "audit" and commit_op[0] == "commit"
    assert delete_op[2] is audit_op[2] is commit_op[2]
    assert audit_op[1]["action"] == "demo_prepare_nudge_reset"
    assert audit_op[1]["resource"] == "app.nudge_log"
    assert audit_op[1]["result"] == "ok"
    assert report.nudge_log_truncated is True

    # Space sweep: adapter delete per tracked room, then untracked.
    assert patched["deletes"] == [
        "http://adapter.local:8000/internal/webex/rooms/R1",
        "http://adapter.local:8000/internal/webex/rooms/R2",
    ]
    assert report.spaces_deleted == ["R1", "R2"]
    assert patched["srems"] == ["R1", "R2"]

    # Dashboard seeded as the se_manager owner with the runtime brief.* values,
    # relaying the seeder's dict and the recreate flag.
    (call,) = patched["dashboard_calls"]
    assert call["title"] == "Morning Brief"
    assert call["quarter"] == "FY27Q1"
    assert call["se_email"] == "se@cisco.com"
    assert call["recreate"] is True
    assert call["ctx"].actor_email == "mgr@cisco.com"
    assert call["ctx"].actor_user_id == 3
    assert call["ctx"].audit_service == "worker"
    assert report.dashboard == patched["dashboard_out"]

    (audit,) = patched["audits"]
    assert (audit["action"], audit["result"]) == ("demo_prepare", "ok")
    assert audit["error"] is None
    assert audit["payload"]["anchor"] == "2026-07-20"
    assert audit["payload"]["spaces_deleted"] == ["R1", "R2"]
    assert audit["payload"]["warnings"] == []


# ── partial failures stay partial ────────────────────────────────────────────


async def test_one_upload_failure_does_not_stop_the_rest(
    patched: dict[str, Any], tmp_path: Path
) -> None:
    patched["generated"] = {
        name: _wb(tmp_path, name)
        for name in ("engine1.xlsx", "engine2.xlsx", "engine3.xlsx")
    }
    patched["put_boom"] = {"item-2"}
    report = await patched["run"]()

    assert sorted(report.workbooks_uploaded) == ["engine1.xlsx", "engine3.xlsx"]
    (warning,) = report.warnings
    assert warning.startswith("engine2.xlsx: upload failed")
    # The reset carried on past the failed upload.
    assert patched["polls"] == 1
    assert report.nudge_log_truncated is True
    assert report.dashboard == patched["dashboard_out"]
    # A warning anywhere makes the run's audit row an error, report intact.
    (audit,) = patched["audits"]
    assert audit["result"] == "error"
    assert sorted(audit["payload"]["workbooks_uploaded"]) == [
        "engine1.xlsx",
        "engine3.xlsx",
    ]


async def test_archived_sfdc_export_is_not_resurrected(
    patched: dict[str, Any], tmp_path: Path
) -> None:
    patched["generated"] = {"sfdc_export.xlsx": _wb(tmp_path, "sfdc_export.xlsx")}
    patched["drop_children"] = [{"name": "sfdc_export.xlsx"}]
    report = await patched["run"]()

    assert patched["drop_uploads"] == []
    assert report.import_drop_restored is False
    assert report.warnings == []


async def test_space_delete_failure_keeps_room_tracked(patched: dict[str, Any]) -> None:
    patched["rooms"] = ["R-bad", "R-ok"]
    patched["delete_boom"] = {"R-bad"}
    report = await patched["run"]()

    # The failed room stays in the tracking set for the next sweep; the
    # healthy one is deleted and untracked as usual.
    assert report.spaces_deleted == ["R-ok"]
    assert patched["srems"] == ["R-ok"]
    (warning,) = report.warnings
    assert warning.startswith("space R-bad: delete failed")
    # The rest of the reset is unaffected.
    assert report.nudge_log_truncated is True
    assert report.dashboard == patched["dashboard_out"]
    (audit,) = patched["audits"]
    assert audit["result"] == "error"
