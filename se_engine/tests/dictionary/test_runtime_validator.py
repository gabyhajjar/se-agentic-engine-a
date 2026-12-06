"""Unit tests for RuntimeDictionaryValidator (W1: DB-backed structure).

Structure (key patterns + per-table column rules) comes from a stub DB —
``app.dictionary_keys`` + ``app.table_registry.columns`` — with taxonomy
values served by the same stub. Covers: taxonomy/key/format checks from the
DB structure, TTL refresh picking up edits, fail-open on a DB error (last
known structure keeps validating), YAML fallback when the DB never loaded,
and validate-as-clean when the YAML is absent too.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from se_engine.dictionary import RuntimeDictionaryValidator, build_runtime_validator

DICT_DIR = Path(__file__).resolve().parents[3] / "dictionary"
NO_YAML = Path("/nonexistent-dictionary-dir")


# ────────── stub DB plumbing (statement-matching, as in test_seed) ──────────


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


class _Factory:
    def __init__(self) -> None:
        self.executes: list[tuple[str, Any]] = []
        self.results: list[tuple[str, list[Any]]] = []  # (sql substring, rows)
        self.raise_on_execute = False

    def __call__(self) -> _Session:
        return _Session(self)


def _wire_structure(f: _Factory, *, key_pattern: str = r"^\d{5,12}$") -> None:
    f.results = [
        ("FROM app.dictionary_keys",
         [SimpleNamespace(name="sav_id", pattern=key_pattern)]),
        ("FROM app.table_registry",
         [SimpleNamespace(internal_name="deals", columns=[
             {"name": "deal_id", "sql_type": "TEXT", "nullable": False},
             {"name": "stage", "sql_type": "TEXT", "nullable": False,
              "taxonomy": "funnel_stage"},
             {"name": "sav_id", "sql_type": "TEXT", "nullable": False,
              "key": "sav_id"},
             {"name": "quarter", "sql_type": "TEXT", "nullable": True,
              "format": "fiscal_quarter"},
             {"name": "be_tags", "sql_type": "TEXT", "nullable": True,
              "taxonomy": "be_tag", "multi_value": True},
         ])]),
        ("FROM app.taxonomy_values",
         [("1_prospect",), ("3_proposal",), ("security",), ("data_center",)]),
    ]


def _good_row() -> dict:
    return {
        "deal_id": "D-1", "stage": "3_proposal", "sav_id": "204551",
        "quarter": "FY26Q4", "be_tags": "security; data_center",
    }


# ────────── checks from the DB structure ──────────


async def test_db_structure_taxonomy_key_format_checks():
    f = _Factory()
    _wire_structure(f)
    v = RuntimeDictionaryValidator(f, base=NO_YAML)
    assert await v.validate_row("deals", _good_row()) == []
    assert v.covers("deals")
    assert not v.covers("elsewhere")
    assert await v.validate_row("elsewhere", {"anything": "goes"}) == []

    violations = await v.validate_row(
        "deals",
        _good_row() | {"stage": "nope", "sav_id": "TBD",
                       "quarter": "Q4FY26", "be_tags": "security; junk"},
    )
    by_col = {c: m for c, m in violations}
    assert "funnel_stage" in by_col["stage"]
    assert "sav_id pattern" in by_col["sav_id"]
    assert "fiscal_quarter" in by_col["quarter"]
    assert "'junk'" in by_col["be_tags"]


async def test_ttl_cache_serves_without_refetch_then_refreshes():
    f = _Factory()
    _wire_structure(f)
    v = RuntimeDictionaryValidator(f, base=NO_YAML, ttl_seconds=60)
    await v.validate_row("deals", _good_row())
    n = len([s for s, _ in f.executes if "app.dictionary_keys" in s])
    await v.validate_row("deals", _good_row())
    assert len([s for s, _ in f.executes if "app.dictionary_keys" in s]) == n

    # ttl=0 -> every call refetches; a changed key pattern applies immediately.
    v0 = RuntimeDictionaryValidator(f, base=NO_YAML, ttl_seconds=0.0)
    assert not any(c == "sav_id"
                   for c, _ in await v0.validate_row("deals", _good_row()))
    _wire_structure(f, key_pattern=r"^X\d+$")
    violations = await v0.validate_row("deals", _good_row())
    assert any(c == "sav_id" for c, _ in violations)


async def test_fail_open_keeps_last_known_structure():
    f = _Factory()
    _wire_structure(f)
    v = RuntimeDictionaryValidator(f, base=NO_YAML, ttl_seconds=0.0)
    await v.validate_row("deals", _good_row())  # loaded once
    f.raise_on_execute = True
    violations = await v.validate_row("deals", _good_row() | {"sav_id": "TBD"})
    assert any(c == "sav_id" for c, _ in violations)  # still validating


async def test_yaml_fallback_when_db_never_loaded():
    if not (DICT_DIR / "dictionary.yaml").is_file():
        return  # pack not present; fallback covered by the clean test below
    f = _Factory()
    f.raise_on_execute = True
    v = RuntimeDictionaryValidator(f, base=DICT_DIR)
    row = {"activity_id": 1, "sav_id": "TBD", "summary": "x",
           "performed_by_email": "a@cisco.com"}
    violations = await v.validate_row("activities", row)
    assert any(c == "sav_id" and "sav_id pattern" in m for c, m in violations)


async def test_clean_when_db_and_yaml_both_absent():
    f = _Factory()
    f.raise_on_execute = True
    v = RuntimeDictionaryValidator(f, base=NO_YAML)
    assert await v.validate_row("deals", {"sav_id": "TBD"}) == []
    assert not v.covers("deals")


async def test_build_runtime_validator_always_returns_instance():
    assert isinstance(
        build_runtime_validator(_Factory(), base=NO_YAML),
        RuntimeDictionaryValidator,
    )
