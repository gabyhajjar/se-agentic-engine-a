"""The data-dictionary service (P8-1): structure rules + runtime taxonomies.

Two layers, per ground rule 11 (seed → DB → portal):

- **Structure** (Git-seeded, runtime since W1): the YAML pack at
  ``DICTIONARY_DIR`` defines the canonical-key patterns, formats, and per-table
  column rules (taxonomy membership, multi-value, key/format references). The
  YAML seeds ``app.dictionary_keys`` and enriches ``app.table_registry.columns``
  at worker startup; thereafter the DB is the source of truth and
  :class:`RuntimeDictionaryValidator` reads structure through the same TTL
  fail-open cache pattern as vocabulary — a column rule edited in the portal
  takes effect at the next ingest, no restart. :class:`DictionaryValidator`
  over a one-shot :func:`load_structure` remains the YAML-only path.
- **Vocabulary** (runtime): taxonomy values live in ``app.taxonomy_values``
  (seeded from the YAML on first start, then owned by the admin portal). The
  validator reads them through a TTL-cached :class:`TaxonomyStore`, so a value
  added in the portal is accepted at the next ingest without a restart.

The ingester calls :meth:`DictionaryValidator.validate_row` per coerced row.
Violations quarantine the row (it is skipped, reported, and — crucially — its
PK is protected from the differ's delete pass so a typo never deletes data).

Tables with no dictionary entry (legacy/non-portfolio tables) validate as
clean: the dictionary constrains only the tables it describes.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

import structlog
import yaml
from sqlalchemy import text

log = structlog.get_logger(__name__)

DEFAULT_DICTIONARY_DIR = "/app/dictionary"
MULTI_DELIMITER = ";"
DEFAULT_QUARTER_PATTERN = r"^FY\d{2}Q[1-4]$"

# Registry `columns` JSONB rule fields copied from the YAML when absent (W1).
_ENRICH_FIELDS = ("taxonomy", "multi_value", "key", "format", "ref")


@dataclass(frozen=True)
class ColumnRule:
    taxonomy: str | None = None
    multi_value: bool = False
    key: str | None = None      # canonical key name -> pattern from keys section
    format: str | None = None   # currently only "fiscal_quarter"


@dataclass
class Structure:
    key_patterns: dict[str, str]                    # key name -> regex
    quarter_pattern: str
    tables: dict[str, dict[str, ColumnRule]]        # internal_name -> {column -> rule}
    columns: dict[str, dict[str, str]] = field(default_factory=dict)
    #        ^ internal_name -> {column name -> source_header} (full map, all columns)
    taxonomy_seed: dict[str, list[str]] = field(default_factory=dict)
    sla_seed: dict[str, Any] = field(default_factory=dict)
    sla_descriptions: dict[str, str] = field(default_factory=dict)
    #        ^ SLA name -> human meaning; fills app.sla_settings.description
    key_specs: dict[str, dict[str, Any]] = field(default_factory=dict)
    #        ^ key name -> raw YAML spec (pattern/sql_type/minted_by/description)
    column_rules_raw: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    #        ^ internal_name -> {column name -> {_ENRICH_FIELDS present in YAML}}
    ragaas_seed: dict[str, dict[str, Any]] = field(default_factory=dict)
    #        ^ internal_name -> raw `ragaas:` block (P8-7 collection opt-in)


def dictionary_dir() -> Path:
    return Path(os.getenv("DICTIONARY_DIR", DEFAULT_DICTIONARY_DIR))


def load_structure(base: Path | None = None) -> Structure | None:
    """Parse the YAML pack. Returns None (validation disabled) if absent."""
    base = base or dictionary_dir()
    main = base / "dictionary.yaml"
    if not main.is_file():
        log.warning("dictionary_dir_missing", path=str(base))
        return None
    doc = yaml.safe_load(main.read_text()) or {}

    key_patterns: dict[str, str] = {}
    key_specs: dict[str, dict[str, Any]] = {}
    for name, spec in (doc.get("keys") or {}).items():
        if isinstance(spec, dict):
            key_specs[name] = dict(spec)
            if spec.get("pattern"):
                key_patterns[name] = spec["pattern"]

    quarter = ((doc.get("formats") or {}).get("fiscal_quarter") or {})
    quarter_pattern = quarter.get("pattern", DEFAULT_QUARTER_PATTERN)

    tables: dict[str, dict[str, ColumnRule]] = {}
    columns: dict[str, dict[str, str]] = {}
    column_rules_raw: dict[str, dict[str, dict[str, Any]]] = {}
    ragaas_seed: dict[str, dict[str, Any]] = {}
    tables_dir = base / "tables"
    if tables_dir.is_dir():
        for f in sorted(tables_dir.glob("*.yaml")):
            spec = yaml.safe_load(f.read_text()) or {}
            for t in spec.get("tables") or []:
                rules: dict[str, ColumnRule] = {}
                headers: dict[str, str] = {}
                raw: dict[str, dict[str, Any]] = {}
                for c in t.get("columns") or []:
                    headers[c["name"]] = c.get("source_header", c["name"])
                    rule = ColumnRule(
                        taxonomy=c.get("taxonomy"),
                        multi_value=bool(c.get("multi_value")),
                        key=c.get("key"),
                        format=c.get("format"),
                    )
                    if rule.taxonomy or rule.key or rule.format:
                        rules[c["name"]] = rule
                    present = {k: c[k] for k in _ENRICH_FIELDS if k in c}
                    if present:
                        raw[c["name"]] = present
                tables[t["internal_name"]] = rules
                columns[t["internal_name"]] = headers
                column_rules_raw[t["internal_name"]] = raw
                if isinstance(t.get("ragaas"), dict):
                    ragaas_seed[t["internal_name"]] = dict(t["ragaas"])

    return Structure(
        key_patterns=key_patterns,
        quarter_pattern=quarter_pattern,
        tables=tables,
        columns=columns,
        taxonomy_seed={k: list(v) for k, v in (doc.get("taxonomies") or {}).items()},
        sla_seed=dict(doc.get("slas") or {}),
        sla_descriptions={
            k: str(v) for k, v in (doc.get("sla_descriptions") or {}).items()
        },
        key_specs=key_specs,
        column_rules_raw=column_rules_raw,
        ragaas_seed=ragaas_seed,
    )


def load_import_map(name: str, base: Path | None = None) -> dict[str, Any] | None:
    """Load ``import-maps/<name>.yaml`` from the dictionary pack."""
    base = base or dictionary_dir()
    # Map names use underscores; files use kebab-case.
    path = base / "import-maps" / f"{name.replace('_', '-')}.yaml"
    if not path.is_file():
        return None
    return yaml.safe_load(path.read_text()) or {}


# ────────── seeding (worker startup; idempotent) ──────────


def _load_rules_seed(base: Path) -> list[dict[str, Any]]:
    """Parse ``rules.yaml`` next to ``dictionary.yaml``. Absent file = no rules."""
    path = base / "rules.yaml"
    if not path.is_file():
        return []
    doc = yaml.safe_load(path.read_text()) or {}
    return [r for r in (doc.get("rules") or []) if isinstance(r, dict)]


def _load_import_maps_seed(base: Path) -> list[tuple[str, dict[str, Any]]]:
    """Parse ``import-maps/*.yaml``: (name, whole-doc spec) per file.

    Map name = the doc's ``import`` field, else the filename stem with hyphens
    converted to underscores (files use kebab-case, map names underscores).
    """
    maps_dir = base / "import-maps"
    if not maps_dir.is_dir():
        return []
    out: list[tuple[str, dict[str, Any]]] = []
    for f in sorted(maps_dir.glob("*.yaml")):
        doc = yaml.safe_load(f.read_text()) or {}
        name = doc.get("import") or f.stem.replace("-", "_")
        out.append((str(name), doc))
    return out


async def _enrich_registry_columns(db: Any, structure: Structure) -> int:
    """Copy YAML rule fields into registry ``columns`` entries that lack them.

    Purely additive (W1): each stored column entry gains any of
    ``_ENRICH_FIELDS`` present in the matching YAML column ONLY when that key
    is absent in the stored entry — portal edits always win. Entry order is
    preserved; stored columns unknown to the YAML are left untouched. One
    UPDATE per table, and only when something actually changed.
    """
    res = await db.execute(
        text("SELECT internal_name, columns FROM app.table_registry")
    )
    enriched = 0
    for row in res.all():
        yaml_cols = structure.column_rules_raw.get(row.internal_name)
        if not yaml_cols:
            continue
        stored = row.columns or []
        if isinstance(stored, str):
            stored = json.loads(stored)
        changed = False
        out: list[dict[str, Any]] = []
        for entry in stored:
            entry = dict(entry)
            for k, v in (yaml_cols.get(entry.get("name")) or {}).items():
                if k not in entry:
                    entry[k] = v
                    changed = True
            out.append(entry)
        if changed:
            await db.execute(
                text(
                    "UPDATE app.table_registry SET columns = CAST(:c AS jsonb) "
                    "WHERE internal_name = :n"
                ),
                {"c": json.dumps(out), "n": row.internal_name},
            )
            enriched += 1
    return enriched


async def seed_dictionary(session_factory: Any, base: Path | None = None) -> None:
    """Seed the runtime dictionary tables from the YAML pack.

    ``app.taxonomy_values`` + ``app.sla_settings`` (vocabulary, P8-1), plus
    since W1/W2: ``app.dictionary_keys`` (canonical-key patterns — keys
    without a pattern are skipped, there is nothing to validate),
    ``app.rules`` (``rules.yaml``) and ``app.import_maps``
    (``import-maps/*.yaml``). ``ON CONFLICT DO NOTHING`` everywhere: existing
    rows (including portal edits and deactivations) always win over the seed.
    The one exception is ``sla_settings.description``: NULL/empty descriptions
    are backfilled from ``§ sla_descriptions`` (a targeted UPDATE guarded by
    ``description IS NULL OR description = ''`` — portal edits still win).
    Finally, registry ``columns`` JSONB entries are enriched with the YAML
    rule fields where absent (see :func:`_enrich_registry_columns`).
    """
    base = base or dictionary_dir()
    structure = load_structure(base)
    if structure is None:
        return

    rules_seed = _load_rules_seed(base)
    import_maps_seed = _load_import_maps_seed(base)

    async with session_factory() as db:
        for taxonomy, values in structure.taxonomy_seed.items():
            for i, value in enumerate(values):
                await db.execute(
                    text(
                        "INSERT INTO app.taxonomy_values (taxonomy, value, active, sort) "
                        "VALUES (:t, :v, true, :s) ON CONFLICT DO NOTHING"
                    ),
                    {"t": taxonomy, "v": str(value), "s": i},
                )
        for name, params in structure.sla_seed.items():
            await db.execute(
                text(
                    "INSERT INTO app.sla_settings (name, params, description) "
                    "VALUES (:n, CAST(:p AS jsonb), :d) ON CONFLICT DO NOTHING"
                ),
                {"n": name, "p": json.dumps(params),
                 "d": structure.sla_descriptions.get(name)},
            )
        # Fill descriptions for rows that predate the description column (or
        # were seeded before the YAML gained the text). Only NULL/empty rows
        # are touched — a description edited in the portal always wins.
        for name, desc in structure.sla_descriptions.items():
            await db.execute(
                text(
                    "UPDATE app.sla_settings SET description = :d "
                    "WHERE name = :n "
                    "AND (description IS NULL OR description = '')"
                ),
                {"n": name, "d": desc},
            )
        seeded_keys = 0
        for name, spec in structure.key_specs.items():
            if not spec.get("pattern"):
                continue  # platform-minted surrogate ids: no pattern to enforce
            await db.execute(
                text(
                    "INSERT INTO app.dictionary_keys "
                    "(name, pattern, sql_type, minted_by, description) "
                    "VALUES (:n, :p, :t, :m, :d) ON CONFLICT DO NOTHING"
                ),
                {
                    "n": name,
                    "p": spec["pattern"],
                    "t": spec.get("sql_type", "TEXT"),
                    "m": spec.get("minted_by"),
                    "d": spec.get("description"),
                },
            )
            seeded_keys += 1
        for r in rules_seed:
            await db.execute(
                text(
                    "INSERT INTO app.rules "
                    "(name, description, family, source_table, id_column, "
                    "display_column, account_column, owner_column, date_column, "
                    "extra_column, severity_column, filters, threshold_days, "
                    "sla_ref, inclusive, marker, escalate, escalate_values, "
                    "entity_prefix, line_template, sort, anti_table, "
                    "anti_join_source_column, anti_join_target_column, "
                    "anti_filters, anti_date_column, join_table, "
                    "join_source_column, join_target_column, join_filters, "
                    "join_display_column) "
                    "VALUES (:name, :description, :family, :source_table, "
                    ":id_column, :display_column, :account_column, :owner_column, "
                    ":date_column, :extra_column, :severity_column, "
                    "CAST(:filters AS jsonb), :threshold_days, :sla_ref, "
                    ":inclusive, :marker, :escalate, "
                    "CAST(:escalate_values AS jsonb), :entity_prefix, "
                    ":line_template, :sort, :anti_table, "
                    ":anti_join_source_column, :anti_join_target_column, "
                    "CAST(:anti_filters AS jsonb), :anti_date_column, "
                    ":join_table, :join_source_column, :join_target_column, "
                    "CAST(:join_filters AS jsonb), :join_display_column) "
                    "ON CONFLICT DO NOTHING"
                ),
                {
                    "name": r["name"],
                    "description": r.get("description"),
                    "family": r.get("family", "date_threshold"),
                    "source_table": r["source_table"],
                    "id_column": r["id_column"],
                    "display_column": r.get("display_column"),
                    "account_column": r.get("account_column"),
                    "owner_column": r.get("owner_column"),
                    "date_column": r.get("date_column"),
                    "extra_column": r.get("extra_column"),
                    "severity_column": r.get("severity_column"),
                    "filters": json.dumps(r.get("filters") or []),
                    "threshold_days": r.get("threshold_days"),
                    "sla_ref": r.get("sla_ref"),
                    "inclusive": bool(r.get("inclusive", False)),
                    "marker": r.get("marker", "⚪"),
                    "escalate": bool(r.get("escalate", False)),
                    "escalate_values": (
                        json.dumps(r["escalate_values"])
                        if r.get("escalate_values") is not None
                        else None
                    ),
                    "entity_prefix": r.get("entity_prefix"),
                    "line_template": r["line_template"],
                    "sort": int(r.get("sort", 0)),
                    "anti_table": r.get("anti_table"),
                    "anti_join_source_column": r.get("anti_join_source_column"),
                    "anti_join_target_column": r.get("anti_join_target_column"),
                    "anti_filters": (
                        json.dumps(r["anti_filters"])
                        if r.get("anti_filters") is not None
                        else None
                    ),
                    "anti_date_column": r.get("anti_date_column"),
                    "join_table": r.get("join_table"),
                    "join_source_column": r.get("join_source_column"),
                    "join_target_column": r.get("join_target_column"),
                    "join_filters": (
                        json.dumps(r["join_filters"])
                        if r.get("join_filters") is not None
                        else None
                    ),
                    "join_display_column": r.get("join_display_column"),
                },
            )
        for name, doc in import_maps_seed:
            await db.execute(
                text(
                    "INSERT INTO app.import_maps (name, spec) "
                    "VALUES (:n, CAST(:s AS jsonb)) ON CONFLICT DO NOTHING"
                ),
                {"n": name, "s": json.dumps(doc)},
            )
        # P8-7: per-table RAGaaS collection flags. A `ragaas:` block in the
        # table's YAML = intent to opt in (publishing is further gated by the
        # features.ragaas_ingest_enabled runtime setting). The accesslevel
        # list here is the LIVE retrieval-enforcement source — deliberately
        # not copied into app.permissions (one derivation, no drift).
        for table_name, block in structure.ragaas_seed.items():
            if not block.get("title_template") or not block.get("doc_template"):
                log.error(
                    "ragaas_seed_block_invalid",
                    table=table_name,
                    reason="title_template and doc_template are required",
                )
                continue
            await db.execute(
                text(
                    "INSERT INTO app.ragaas_flags "
                    "(table_name, opt_in, collection, title_template, "
                    "doc_template, description_template, row_filter, "
                    "accesslevel, doctype) "
                    "VALUES (:t, true, :c, :tt, :dt, :desc, "
                    "CAST(:rf AS jsonb), CAST(:al AS jsonb), :dtype) "
                    "ON CONFLICT DO NOTHING"
                ),
                {
                    "t": table_name,
                    "c": block.get("collection") or table_name,
                    "tt": block["title_template"],
                    "dt": block["doc_template"],
                    "desc": block.get("description_template", ""),
                    "rf": json.dumps(block.get("row_filter") or []),
                    "al": json.dumps(block.get("accesslevel") or []),
                    "dtype": block.get("doctype", ""),
                },
            )
        enriched = await _enrich_registry_columns(db, structure)
        await db.commit()
    log.info(
        "dictionary_seeded",
        taxonomies=len(structure.taxonomy_seed),
        slas=len(structure.sla_seed),
        sla_descriptions=len(structure.sla_descriptions),
        keys=seeded_keys,
        rules=len(rules_seed),
        import_maps=len(import_maps_seed),
        ragaas_flags=len(structure.ragaas_seed),
        enriched_tables=enriched,
    )


# ────────── runtime taxonomy store ──────────


class TaxonomyStore:
    """TTL-cached view over ``app.taxonomy_values`` (active values only)."""

    def __init__(self, session_factory: Any, *, ttl_seconds: float = 60.0) -> None:
        self._factory = session_factory
        self._ttl = ttl_seconds
        self._cache: dict[str, tuple[set[str], float]] = {}

    async def get(self, taxonomy: str) -> set[str]:
        import time

        hit = self._cache.get(taxonomy)
        if hit is not None and (time.monotonic() - hit[1]) < self._ttl:
            return hit[0]
        try:
            async with self._factory() as db:
                res = await db.execute(
                    text(
                        "SELECT value FROM app.taxonomy_values "
                        "WHERE taxonomy = :t AND active"
                    ),
                    {"t": taxonomy},
                )
                values = {r[0] for r in res.all()}
        except Exception as e:
            # Fail open to the last-known set; an empty set would quarantine
            # every row of every taxonomy column on a DB blip.
            log.warning("taxonomy_fetch_failed", taxonomy=taxonomy, error=str(e))
            return hit[0] if hit is not None else set()
        self._cache[taxonomy] = (values, time.monotonic())
        return values


# ────────── validator ──────────


class DictionaryValidator:
    """Per-row conformance checks against structure rules + runtime taxonomies."""

    def __init__(
        self,
        structure: Structure,
        get_taxonomy: Callable[[str], Awaitable[set[str]]],
    ) -> None:
        self.structure = structure
        self._get_taxonomy = get_taxonomy
        self._compiled: dict[str, re.Pattern[str]] = {
            k: re.compile(p) for k, p in structure.key_patterns.items()
        }
        self._quarter = re.compile(structure.quarter_pattern)

    def covers(self, table: str) -> bool:
        return table in self.structure.tables

    async def validate_row(
        self, table: str, values: dict[str, Any]
    ) -> list[tuple[str, str]]:
        """Return (column, message) violations; empty list = conformant."""
        rules = self.structure.tables.get(table)
        if not rules:
            return []
        violations: list[tuple[str, str]] = []
        for column, rule in rules.items():
            value = values.get(column)
            if value is None:
                continue  # nullability is the coercion layer's job
            if rule.taxonomy:
                allowed = await self._get_taxonomy(rule.taxonomy)
                if not allowed:
                    continue  # store unavailable/empty -> fail open
                tokens = (
                    [t.strip() for t in str(value).split(MULTI_DELIMITER) if t.strip()]
                    if rule.multi_value
                    else [str(value).strip()]
                )
                for tok in tokens:
                    if tok not in allowed:
                        violations.append(
                            (column, f"'{tok}' not in taxonomy {rule.taxonomy}")
                        )
            if rule.key:
                pattern = self._compiled.get(rule.key)
                if pattern is not None:
                    tokens = (
                        [t.strip() for t in str(value).split(MULTI_DELIMITER) if t.strip()]
                        if rule.multi_value
                        else [str(value)]
                    )
                    for tok in tokens:
                        if not pattern.match(tok):
                            violations.append(
                                (column, f"'{tok}' fails {rule.key} pattern")
                            )
            if rule.format == "fiscal_quarter" and not self._quarter.match(str(value)):
                violations.append((column, f"'{value}' fails fiscal_quarter format"))
        return violations


def build_validator(
    session_factory: Any, base: Path | None = None
) -> DictionaryValidator | None:
    """Wire structure + DB taxonomy store. None = dictionary absent, validation off."""
    structure = load_structure(base)
    if structure is None:
        return None
    store = TaxonomyStore(session_factory)
    return DictionaryValidator(structure, store.get)


# ────────── runtime (DB-backed) validator ──────────


class RuntimeDictionaryValidator:
    """:class:`DictionaryValidator` contract with structure read from the DB (W1).

    Key patterns come from ``app.dictionary_keys``; per-table column rules from
    the ``app.table_registry.columns`` JSONB entries (their
    taxonomy/multi_value/key/format fields); the quarter pattern stays from the
    YAML load when the pack is present, else :data:`DEFAULT_QUARTER_PATTERN`.
    Cached with a TTL, fail-open (pattern: :class:`TaxonomyStore`): on a DB
    error the last-known structure keeps validating; if the DB has never been
    read, the YAML structure is the fallback — and if that is absent too,
    every row validates as clean. Taxonomy values are the same runtime
    :class:`TaxonomyStore` as everywhere else.
    """

    def __init__(
        self,
        session_factory: Any,
        *,
        base: Path | None = None,
        ttl_seconds: float = 60.0,
    ) -> None:
        self._factory = session_factory
        self._ttl = ttl_seconds
        self._store = TaxonomyStore(session_factory)
        self._yaml_structure = load_structure(base)
        self._inner: DictionaryValidator | None = None
        self._loaded_at: float | None = None

    def covers(self, table: str) -> bool:
        """Coverage per the last-known structure (refreshed by validate_row)."""
        return self._inner is not None and self._inner.covers(table)

    async def validate_row(
        self, table: str, values: dict[str, Any]
    ) -> list[tuple[str, str]]:
        """Return (column, message) violations; empty list = conformant."""
        await self._refresh()
        if self._inner is None:
            return []
        return await self._inner.validate_row(table, values)

    async def _refresh(self) -> None:
        import time

        if (
            self._loaded_at is not None
            and (time.monotonic() - self._loaded_at) < self._ttl
        ):
            return
        try:
            async with self._factory() as db:
                key_rows = (
                    await db.execute(
                        text("SELECT name, pattern FROM app.dictionary_keys")
                    )
                ).all()
                reg_rows = (
                    await db.execute(
                        text("SELECT internal_name, columns FROM app.table_registry")
                    )
                ).all()
        except Exception as e:
            # Fail open: keep the last-known structure (retry on the next call,
            # like TaxonomyStore). Never loaded -> fall back to the YAML pack.
            log.warning("dictionary_structure_fetch_failed", error=str(e))
            if self._inner is None and self._yaml_structure is not None:
                self._inner = DictionaryValidator(self._yaml_structure, self._store.get)
            return

        key_patterns = {r.name: r.pattern for r in key_rows if r.pattern}
        tables: dict[str, dict[str, ColumnRule]] = {}
        for r in reg_rows:
            cols_raw = r.columns or []
            if isinstance(cols_raw, str):
                cols_raw = json.loads(cols_raw)
            rules: dict[str, ColumnRule] = {}
            for c in cols_raw:
                rule = ColumnRule(
                    taxonomy=c.get("taxonomy"),
                    multi_value=bool(c.get("multi_value")),
                    key=c.get("key"),
                    format=c.get("format"),
                )
                if rule.taxonomy or rule.key or rule.format:
                    rules[c["name"]] = rule
            tables[r.internal_name] = rules
        structure = Structure(
            key_patterns=key_patterns,
            quarter_pattern=(
                self._yaml_structure.quarter_pattern
                if self._yaml_structure is not None
                else DEFAULT_QUARTER_PATTERN
            ),
            tables=tables,
        )
        self._inner = DictionaryValidator(structure, self._store.get)
        self._loaded_at = time.monotonic()


def build_runtime_validator(
    session_factory: Any, base: Path | None = None
) -> RuntimeDictionaryValidator:
    """Wire the DB-backed validator. Always returns an instance: the structure
    lives in the DB, so an absent YAML pack only removes the fallback."""
    return RuntimeDictionaryValidator(session_factory, base=base)
