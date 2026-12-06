"""Unit tests for the app.ragaas_flags seed (P8-7 R1.4/R1.5).

Same stub-session plumbing as test_seed.py: statements are recorded, no
Postgres. Covers: the real pack seeds prevention_patterns with the documented
block; ON CONFLICT DO NOTHING (portal edits win); synthetic packs — a table
without a ragaas block seeds nothing, and a block missing its required
templates is skipped with an error log instead of a broken row.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from se_engine.dictionary import load_structure, seed_dictionary

DICT_DIR = Path(__file__).resolve().parents[3] / "dictionary"

pytestmark = pytest.mark.skipif(
    not (DICT_DIR / "dictionary.yaml").is_file(),
    reason="dictionary pack not present",
)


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
        self.factory.executes.append((str(stmt), params))
        return _Cursor([])

    async def commit(self) -> None:
        self.factory.commits += 1


class _Factory:
    def __init__(self) -> None:
        self.executes: list[tuple[str, Any]] = []
        self.commits = 0

    def __call__(self) -> _Session:
        return _Session(self)

    def statements(self, needle: str) -> list[tuple[str, Any]]:
        return [(s, p) for s, p in self.executes if needle in s]


async def test_real_pack_seeds_prevention_patterns_flags() -> None:
    f = _Factory()
    await seed_dictionary(f, DICT_DIR)
    inserts = f.statements("INSERT INTO app.ragaas_flags")
    by_table = {p["t"]: p for _, p in inserts}
    assert "prevention_patterns" in by_table
    p = by_table["prevention_patterns"]
    assert p["c"] == "prevention_patterns"
    assert p["tt"] == "{title}"
    assert "{symptom}" in p["dt"]
    assert json.loads(p["al"]) == ["se", "am", "be_lead", "cx_lead", "se_manager"]
    assert p["dtype"] == "prevention_pattern"
    # Ground rule 11: existing rows (incl. portal edits) always win.
    assert all("ON CONFLICT DO NOTHING" in s for s, _ in inserts)


async def test_structure_carries_ragaas_seed() -> None:
    structure = load_structure(DICT_DIR)
    assert structure is not None
    assert "prevention_patterns" in structure.ragaas_seed
    # Tables without a block are absent — never-ingest tables can't opt in
    # accidentally.
    assert "tac_cases" not in structure.ragaas_seed
    assert "funnel" not in structure.ragaas_seed


async def test_synthetic_pack_without_block_seeds_nothing(tmp_path: Path) -> None:
    (tmp_path / "dictionary.yaml").write_text("version: '0.3'\ntaxonomies: {}\n")
    (tmp_path / "tables").mkdir()
    (tmp_path / "tables" / "t.yaml").write_text(
        """
tables:
  - internal_name: plain_table
    sheet_name: Plain
    pk_column: id
    columns:
      - {name: id, source_header: "ID", sql_type: BIGINT, nullable: false}
"""
    )
    f = _Factory()
    await seed_dictionary(f, tmp_path)
    assert f.statements("INSERT INTO app.ragaas_flags") == []


async def test_block_missing_templates_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "dictionary.yaml").write_text("version: '0.3'\ntaxonomies: {}\n")
    (tmp_path / "tables").mkdir()
    (tmp_path / "tables" / "t.yaml").write_text(
        """
tables:
  - internal_name: half_configured
    sheet_name: Half
    pk_column: id
    columns:
      - {name: id, source_header: "ID", sql_type: BIGINT, nullable: false}
    ragaas:
      collection: half
      title_template: "{id}"
      # doc_template missing — must be skipped, not seeded broken
"""
    )
    f = _Factory()
    await seed_dictionary(f, tmp_path)
    assert f.statements("INSERT INTO app.ragaas_flags") == []


async def test_real_pack_seeds_win_stories_flags() -> None:
    # P8-7 R4.0: the second collection, predicate-filtered on reusable=true.
    f = _Factory()
    await seed_dictionary(f, DICT_DIR)
    inserts = f.statements("INSERT INTO app.ragaas_flags")
    by_table = {p["t"]: p for _, p in inserts}
    assert "win_stories" in by_table
    p = by_table["win_stories"]
    assert p["c"] == "win_stories"
    assert json.loads(p["rf"]) == [
        {"column": "reusable", "op": "eq", "value": True}
    ]
    assert json.loads(p["al"]) == ["se", "am", "be_lead", "cx_lead", "se_manager"]
    assert p["dtype"] == "win_story"
    assert "{strategy_summary}" in p["dt"]
