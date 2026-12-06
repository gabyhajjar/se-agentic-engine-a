"""Unit tests for seed_dictionary (P8-1 + W1/W2 extensions).

Runs the seed against the REAL dictionary pack (and against tiny synthetic
packs in tmp_path) with a stub session factory that records every executed
statement — no Postgres. Covers: idempotent inserts for taxonomies, SLAs,
canonical keys, rules, and import maps (all ON CONFLICT DO NOTHING), absent
rules.yaml / import-maps skipping, and the registry-columns enrichment
(only-fills-missing, order-preserving, one UPDATE per changed table).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from se_engine.dictionary import seed_dictionary

DICT_DIR = Path(__file__).resolve().parents[3] / "dictionary"

pytestmark = pytest.mark.skipif(
    not (DICT_DIR / "dictionary.yaml").is_file(),
    reason="dictionary pack not present",
)


# ────────── stub DB plumbing (statement-matching flavor of the settings stub) ──────────


class _Cursor:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return self._rows


class _Session:
    def __init__(self, factory: "_Factory") -> None:
        self.factory = factory

    async def __aenter__(self) -> "_Session":
        return self

    async def __aexit__(self, *a: Any) -> None:
        return None

    async def execute(self, stmt: Any, params: Any = None) -> _Cursor:
        sql = str(stmt)
        self.factory.executes.append((sql, params))
        if self.factory.raise_on_execute:
            raise RuntimeError("db down")
        for needle, rows in self.factory.results:
            if needle in sql:
                return _Cursor(rows)
        return _Cursor([])

    async def commit(self) -> None:
        self.factory.commits += 1


class _Factory:
    def __init__(self) -> None:
        self.executes: list[tuple[str, Any]] = []
        self.results: list[tuple[str, list[Any]]] = []  # (sql substring, rows)
        self.commits = 0
        self.raise_on_execute = False

    def __call__(self) -> _Session:
        return _Session(self)

    def statements(self, needle: str) -> list[tuple[str, Any]]:
        return [(s, p) for s, p in self.executes if needle in s]


# ────────── seeding from the real pack ──────────


async def test_seed_inserts_keys_with_pattern_only():
    f = _Factory()
    await seed_dictionary(f, DICT_DIR)
    inserts = f.statements("INSERT INTO app.dictionary_keys")
    names = {p["n"] for _, p in inserts}
    assert {"sav_id", "deal_id", "person_email", "case_id"} <= names
    # internal_deal_id has no pattern in the YAML -> nothing to validate -> skipped.
    assert "internal_deal_id" not in names
    sav = next(p for _, p in inserts if p["n"] == "sav_id")
    assert sav["p"] == r"^\d{5,12}$"
    assert sav["t"] == "TEXT"
    assert sav["m"] == "sfdc"
    assert all("ON CONFLICT DO NOTHING" in s for s, _ in inserts)
    assert f.commits == 1


async def test_seed_inserts_rules_with_json_fields():
    f = _Factory()
    await seed_dictionary(f, DICT_DIR)
    inserts = f.statements("INSERT INTO app.rules")
    by_name = {p["name"]: p for _, p in inserts}
    assert "tac_stall" in by_name
    tac = by_name["tac_stall"]
    assert tac["source_table"] == "tac_cases"
    assert tac["sla_ref"] == "tac_stall_days"
    assert tac["severity_column"] == "severity"
    assert tac["marker"] == "🟠"
    assert tac["inclusive"] is False
    assert tac["escalate"] is False
    # JSONB fields travel as json.dumps'd strings.
    assert json.loads(tac["filters"]) == [
        {"column": "status", "op": "not_in", "value": ["resolved", "closed"]}
    ]
    assert json.loads(tac["escalate_values"]) == ["sev1", "sev2"]
    # A rule without escalate_values binds NULL; inclusive rules bind true.
    assert by_name["cx_stale"]["escalate_values"] is None
    assert by_name["internal_unpromoted"]["inclusive"] is True
    assert all("ON CONFLICT DO NOTHING" in s for s, _ in inserts)


async def test_seed_passes_family_fields_through():
    """Lane K: the four new-family rules in dictionary/rules.yaml bind their
    anti/join fields; v1 rules bind the date_threshold default + NULLs."""
    f = _Factory()
    await seed_dictionary(f, DICT_DIR)
    by_name = {p["name"]: p for _, p in f.statements("INSERT INTO app.rules")}

    # anti_join mode (a): anti-side recency, no source date clock.
    gap = by_name["community_session_gap"]
    assert gap["family"] == "anti_join"
    assert gap["source_table"] == "communities"
    assert gap["anti_table"] == "community_sessions"
    assert gap["anti_join_source_column"] == "community_id"
    assert gap["anti_join_target_column"] == "community_id"
    assert gap["anti_date_column"] == "session_date"
    assert gap["sla_ref"] == "community_session_gap_days"
    assert gap["date_column"] is None
    assert gap["anti_filters"] is None
    assert gap["join_table"] is None
    assert gap["sort"] == 50

    pulse = by_name["assistant_feedback_pulse"]
    assert pulse["family"] == "anti_join"
    assert pulse["anti_table"] == "assistant_feedback"
    assert pulse["anti_date_column"] == "feedback_date"
    assert pulse["marker"] == "⚪"  # no marker in the YAML -> default
    assert pulse["sort"] == 51

    # anti_join mode (b): source ages on close_date; no anti_date_column.
    story = by_name["won_deal_no_story"]
    assert story["family"] == "anti_join"
    assert story["anti_table"] == "win_stories"
    assert story["anti_date_column"] is None
    assert story["date_column"] == "close_date"
    assert story["sla_ref"] == "won_story_grace_days"
    assert story["marker"] == "🟡"
    assert json.loads(story["filters"]) == [
        {"column": "stage", "op": "eq", "value": "5_closed_won"}
    ]
    assert story["sort"] == 52

    # join family: JSONB join_filters travel as json.dumps'd strings.
    risk = by_name["commit_deal_at_risk"]
    assert risk["family"] == "join"
    assert risk["join_table"] == "funnel"
    assert risk["join_source_column"] == "deal_id"
    assert risk["join_target_column"] == "deal_id"
    assert risk["join_display_column"] == "opportunity_name"
    assert json.loads(risk["join_filters"]) == [
        {"column": "forecast_category", "op": "eq", "value": "commit"}
    ]
    assert risk["threshold_days"] == 0
    assert risk["inclusive"] is True
    assert json.loads(risk["escalate_values"]) == ["sev1"]
    assert risk["anti_table"] is None
    assert risk["sort"] == 53
    assert "{jdisplay}" in risk["line_template"]

    # v1 rows pass through untouched: default family, NULL family fields.
    tac = by_name["tac_stall"]
    assert tac["family"] == "date_threshold"
    assert tac["anti_table"] is None
    assert tac["join_table"] is None


async def test_seed_sla_won_story_grace_days():
    f = _Factory()
    await seed_dictionary(f, DICT_DIR)
    inserts = {p["n"]: p for _, p in f.statements("INSERT INTO app.sla_settings")}
    assert json.loads(inserts["won_story_grace_days"]["p"]) == 7
    assert inserts["won_story_grace_days"]["d"].startswith(
        "Days after a deal closes won"
    )


async def test_seed_inserts_import_maps_whole_doc():
    f = _Factory()
    await seed_dictionary(f, DICT_DIR)
    inserts = f.statements("INSERT INTO app.import_maps")
    by_name = {p["n"]: p for _, p in inserts}
    assert "sfdc_funnel" in by_name  # the 'import' field, not the kebab filename
    spec = json.loads(by_name["sfdc_funnel"]["s"])
    assert spec["target_table"] == "funnel"
    assert spec["behavior"]["match_on"] == "deal_id"
    assert all("ON CONFLICT DO NOTHING" in s for s, _ in inserts)


async def test_seed_reruns_are_pure_inserts_do_nothing():
    # Idempotency is delegated to ON CONFLICT DO NOTHING: a second run issues
    # the identical statement set (no UPDATE/DELETE on the seeded tables).
    # The one sanctioned exception is the sla_settings description backfill,
    # whose WHERE guard makes it a no-op unless the description is NULL/empty.
    f1, f2 = _Factory(), _Factory()
    await seed_dictionary(f1, DICT_DIR)
    await seed_dictionary(f2, DICT_DIR)
    assert f1.executes == f2.executes
    for needle in ("app.taxonomy_values", "app.sla_settings",
                   "app.dictionary_keys", "app.rules", "app.import_maps"):
        non_inserts = [s for s, _ in f1.executes
                       if needle in s and not s.startswith("INSERT")]
        assert all(
            s.startswith("UPDATE app.sla_settings SET description")
            for s in non_inserts
        )


# ────────── SLA descriptions (migration 014) ──────────


async def test_seed_sla_inserts_carry_description():
    f = _Factory()
    await seed_dictionary(f, DICT_DIR)
    inserts = f.statements("INSERT INTO app.sla_settings")
    by_name = {p["n"]: p for _, p in inserts}
    assert by_name["tac_stall_days"]["d"].startswith(
        "Maximum days a non-resolved TAC case"
    )
    # Every insert binds the description param (None when the YAML has none).
    assert all("d" in p for _, p in inserts)
    assert all("ON CONFLICT DO NOTHING" in s for s, _ in inserts)


async def test_seed_sla_description_backfill_is_guarded():
    # The backfill UPDATE fills NULL/empty descriptions only: the WHERE guard
    # is what keeps a portal-edited description untouched.
    f = _Factory()
    await seed_dictionary(f, DICT_DIR)
    updates = f.statements("UPDATE app.sla_settings")
    assert updates, "expected a description backfill per sla_descriptions entry"
    for s, p in updates:
        assert "SET description = :d" in s
        assert "(description IS NULL OR description = '')" in s
    names = {p["n"] for _, p in updates}
    assert {"tac_stall_days", "handoff_pending_days", "pack_stale_days"} <= names
    handoff = next(p for _, p in updates if p["n"] == "handoff_pending_days")
    assert handoff["d"].startswith("Days a requested or in-review handoff")


async def test_seed_sla_descriptions_partial_pack(tmp_path):
    # An SLA without a description binds NULL on insert and gets no backfill.
    (tmp_path / "dictionary.yaml").write_text(
        "slas:\n"
        "  a_days: 5\n"
        "  b_days: 7\n"
        "sla_descriptions:\n"
        '  a_days: "Meaning of a."\n'
    )
    f = _Factory()
    await seed_dictionary(f, tmp_path)
    inserts = {p["n"]: p for _, p in f.statements("INSERT INTO app.sla_settings")}
    assert inserts["a_days"]["d"] == "Meaning of a."
    assert inserts["b_days"]["d"] is None
    updates = f.statements("UPDATE app.sla_settings")
    assert [(p["n"], p["d"]) for _, p in updates] == [("a_days", "Meaning of a.")]


# ────────── synthetic packs: absence handling ──────────


def _write_minimal_pack(base: Path, *, with_rules: bool = False) -> None:
    (base / "dictionary.yaml").write_text(
        "keys:\n"
        "  sav_id: {pattern: '^\\d{5,12}$', sql_type: TEXT, minted_by: sfdc}\n"
        "  no_pattern_key: {sql_type: BIGINT, minted_by: platform}\n"
    )
    if with_rules:
        (base / "rules.yaml").write_text(
            "rules:\n"
            "  - name: r1\n"
            "    source_table: t1\n"
            "    id_column: id\n"
            "    date_column: due\n"
            "    line_template: 'x {id}'\n"
        )


async def test_seed_skips_rules_and_maps_when_files_absent(tmp_path):
    _write_minimal_pack(tmp_path)
    f = _Factory()
    await seed_dictionary(f, tmp_path)
    assert not f.statements("INSERT INTO app.rules")
    assert not f.statements("INSERT INTO app.import_maps")
    assert {p["n"] for _, p in f.statements("INSERT INTO app.dictionary_keys")} == {"sav_id"}
    assert f.commits == 1


async def test_seed_rules_defaults_applied(tmp_path):
    _write_minimal_pack(tmp_path, with_rules=True)
    f = _Factory()
    await seed_dictionary(f, tmp_path)
    (_, p), = f.statements("INSERT INTO app.rules")
    assert p["marker"] == "⚪"
    assert json.loads(p["filters"]) == []
    assert p["escalate_values"] is None
    assert p["sort"] == 0
    # Family defaults (migration 015): v1 shape with every new field NULL.
    assert p["family"] == "date_threshold"
    for field in ("anti_table", "anti_join_source_column",
                  "anti_join_target_column", "anti_filters",
                  "anti_date_column", "join_table", "join_source_column",
                  "join_target_column", "join_filters", "join_display_column"):
        assert p[field] is None


async def test_seed_absent_pack_is_noop(tmp_path):
    f = _Factory()
    await seed_dictionary(f, tmp_path / "nope")
    assert f.executes == []
    assert f.commits == 0


# ────────── registry enrichment ──────────


def _enrichment_pack(base: Path) -> None:
    (base / "dictionary.yaml").write_text("taxonomies: {}\n")
    tables = base / "tables"
    tables.mkdir()
    (tables / "t.yaml").write_text(
        "tables:\n"
        "  - internal_name: t1\n"
        "    columns:\n"
        "      - {name: a, sql_type: TEXT, nullable: false, source_header: A,\n"
        "         taxonomy: tax_a, multi_value: true}\n"
        "      - {name: b, sql_type: TEXT, nullable: true, source_header: B,\n"
        "         key: sav_id}\n"
        "      - {name: c, sql_type: TEXT, nullable: true, source_header: C}\n"
        "      - {name: d, sql_type: BIGINT, nullable: true, source_header: D,\n"
        "         ref: other.pk}\n"
    )


async def test_enrichment_only_fills_missing_and_preserves_order(tmp_path):
    _enrichment_pack(tmp_path)
    stored = [
        # 'a' already carries a portal-edited taxonomy: must NOT be overwritten,
        # but the missing multi_value flag IS added.
        {"name": "a", "sql_type": "TEXT", "nullable": False,
         "source_header": "A", "taxonomy": "portal_tax"},
        {"name": "b", "sql_type": "TEXT", "nullable": True, "source_header": "B"},
        # 'zz' is unknown to the YAML: left untouched.
        {"name": "zz", "sql_type": "TEXT", "nullable": True, "source_header": "ZZ"},
        {"name": "d", "sql_type": "BIGINT", "nullable": True, "source_header": "D"},
    ]
    f = _Factory()
    f.results.append(
        ("FROM app.table_registry",
         [SimpleNamespace(internal_name="t1", columns=stored),
          SimpleNamespace(internal_name="not_in_yaml", columns=stored)])
    )
    await seed_dictionary(f, tmp_path)
    updates = f.statements("UPDATE app.table_registry")
    assert len(updates) == 1  # only t1; not_in_yaml has no YAML entry
    _, params = updates[0]
    assert params["n"] == "t1"
    out = json.loads(params["c"])
    assert [c["name"] for c in out] == ["a", "b", "zz", "d"]  # order preserved
    assert out[0]["taxonomy"] == "portal_tax"          # portal edit wins
    assert out[0]["multi_value"] is True               # missing field added
    assert out[1]["key"] == "sav_id"
    assert "taxonomy" not in out[1]
    assert out[2] == stored[2]                         # unknown column untouched
    assert out[3]["ref"] == "other.pk"


async def test_enrichment_no_update_when_nothing_missing(tmp_path):
    _enrichment_pack(tmp_path)
    stored = [
        {"name": "a", "sql_type": "TEXT", "nullable": False, "source_header": "A",
         "taxonomy": "tax_a", "multi_value": True},
        {"name": "b", "sql_type": "TEXT", "nullable": True, "source_header": "B",
         "key": "sav_id"},
        {"name": "c", "sql_type": "TEXT", "nullable": True, "source_header": "C"},
        {"name": "d", "sql_type": "BIGINT", "nullable": True, "source_header": "D",
         "ref": "other.pk"},
    ]
    f = _Factory()
    f.results.append(
        ("FROM app.table_registry",
         [SimpleNamespace(internal_name="t1", columns=stored)])
    )
    await seed_dictionary(f, tmp_path)
    assert not f.statements("UPDATE app.table_registry")


async def test_enrichment_handles_string_jsonb(tmp_path):
    # Some drivers/stubs hand JSONB back as a string; enrichment must cope.
    _enrichment_pack(tmp_path)
    stored = json.dumps(
        [{"name": "b", "sql_type": "TEXT", "nullable": True, "source_header": "B"}]
    )
    f = _Factory()
    f.results.append(
        ("FROM app.table_registry",
         [SimpleNamespace(internal_name="t1", columns=stored)])
    )
    await seed_dictionary(f, tmp_path)
    (_, params), = f.statements("UPDATE app.table_registry")
    assert json.loads(params["c"])[0]["key"] == "sav_id"
