"""SFDC-export importer (P8-3): drop folder → mapped rows → target sheet.

Flow (per import map — DB-first from ``app.import_maps``, seeded from
``dictionary/import-maps/<name>.yaml`` which remains the fallback):

1. List the SharePoint drop folder (e.g. ``Imports/SFDC/``); pick files
   matching ``filename_glob`` (oldest first).
2. Parse each export's first sheet; **map** raw headers → internal columns,
   rewrite raw values through ``value_maps`` (unmapped value = quarantine) and
   ``transforms`` (lowercase / slugify_multi / sfdc_fiscal_period), stamp
   ``defaults`` (``{import_date}`` from the filename).
3. **Validate** each mapped row against the dictionary (same validator as
   ingest); violations quarantine the row, reported per row + in the summary.
4. Rewrite the target table's sheet in the MASTER workbook via the file-level
   editor: imported rows win, ``preserve_on_upsert`` columns keep their
   human-curated sheet values, sheet rows absent from the export are kept
   (``unmatched_db_rows: keep``). The sheet stays the single source of truth —
   the normal sync then ingests the change into Postgres.
5. Archive the export into ``<drop>/processed/`` so re-runs are idempotent and
   humans can see what was consumed.

Import never writes ``data.*`` directly and never touches ``internal_funnel``
— it is the SFDC mirror's inbound lane only.

**Dry run** (``run(..., dry_run=True)``): everything above EXCEPT the sheet
rewrite, the archive-to-processed move, and any other write. The target sheet
is still downloaded and the upsert simulated in memory, so the report carries
the same counts a real run would produce (as ``would_add`` / ``would_upsert``)
plus a ``quarantined_sample`` (first 25 row errors with reasons). The summary
audit action becomes ``import_dry_run``; per-row ``import_row_error`` audit
rows are NOT written (the sample in the report replaces them).

**Signals** (Lane L): after a SUCCESSFUL non-dry run, one ``queue:signals``
stream entry is XADDed per detected change — ``kind=new_deal`` for rows the
importer added, ``kind=stage_change`` for stage transitions, and
``kind=closed_won`` (NOT ``stage_change``) when the new stage is
``5_closed_won``. Fields: ``{kind, deal_id, sav_id, from_stage, to_stage,
request_id, ts}`` (empty strings for unknown fields). No consumer exists yet
(playbook #2/#10 will consume). A dry run emits NOTHING; ``redis=None`` (the
optional ctor arg) skips signals silently.
"""

from __future__ import annotations

import io
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from fnmatch import fnmatch
from typing import Any

import structlog
from openpyxl import load_workbook
from sqlalchemy import text

from se_engine import sharepoint as sp
from se_engine.dictionary import load_import_map
from se_engine.sharepoint.writes_file import FileWriteOps

log = structlog.get_logger(__name__)

_FISCAL_RE = re.compile(r"^FY(\d{4})\s*Q([1-4])$")
_DATE_IN_NAME_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")

# Change signals emitted after a successful non-dry run (Lane L).
SIGNALS_STREAM = "queue:signals"
SIGNALS_MAXLEN = 10_000
CLOSED_WON_STAGE = "5_closed_won"


@dataclass
class ImportFileResult:
    file_name: str
    result: str  # ok | error
    rows_in_file: int = 0
    rows_mapped: int = 0
    rows_quarantined: int = 0
    rows_written: int = 0
    new_deals: int = 0
    updated_deals: int = 0
    kept_unmatched: int = 0
    error: str | None = None
    row_errors: list[dict] = field(default_factory=list)
    # {kind, deal_id, sav_id, from_stage, to_stage} per detected change;
    # emitted to SIGNALS_STREAM by run() after a successful non-dry run.
    signals: list[dict] = field(default_factory=list)


def _slugify(token: str) -> str:
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", token.strip().lower())).strip("_")


def _transform(kind: str, value: Any, token_map: dict[str, str] | None) -> Any:
    if value is None:
        return None
    if kind == "lowercase":
        return str(value).strip().lower()
    if kind == "slugify_multi":
        tokens = [t.strip() for t in str(value).split(";") if t.strip()]
        out = []
        for t in tokens:
            out.append((token_map or {}).get(t) or _slugify(t))
        return "; ".join(out)
    if kind == "sfdc_fiscal_period":
        m = _FISCAL_RE.match(str(value).strip())
        if not m:
            return value  # left as-is; dictionary validation will flag it
        return f"FY{m.group(1)[2:]}Q{m.group(2)}"
    return value


class Importer:
    """On-demand import runner (worker ``/internal/import/run``)."""

    def __init__(
        self,
        session_factory: Any,
        audit: Any,
        validator: Any = None,
        redis: Any = None,
    ) -> None:
        self.factory = session_factory
        self.audit = audit
        self.validator = validator
        # Optional: None = change signals silently skipped (Lane L).
        self.redis = redis

    async def run(
        self,
        map_name: str,
        actor_email: str,
        request_id: str,
        dry_run: bool = False,
    ) -> dict:
        try:
            m = await self._load_map(map_name)
        except ValueError as e:
            # Disabled map: refuse to run (a disabled DB row must not fall back
            # to the YAML seed), and leave a denied breadcrumb.
            await self.audit.write(
                request_id=request_id, action="import_denied", result="denied",
                actor_email=actor_email, resource=f"import_map:{map_name}",
                error=str(e),
            )
            log.info("import_map_disabled", map=map_name)
            return {"result": "disabled", "map": map_name}
        if m is None:
            return {"result": "unknown_map", "map": map_name}
        target = m["target_table"]
        entry = await self._load_registry(target)
        if entry is None:
            return {"result": "target_not_registered", "table": target}

        drop = str(m["source"]["drop_folder"]).strip("/")
        glob = m["source"].get("filename_glob", "*")
        children = await sp.list_folder(drop, request_id=request_id)
        candidates = sorted(
            (c for c in children if not c["is_folder"] and fnmatch(c["name"], glob)),
            key=lambda c: c["name"],
        )
        if not candidates:
            return {"result": "no_files", "folder": drop, "glob": glob}

        # Dry run performs no write, so it never even builds the write ops.
        file_ops: FileWriteOps | None = None
        if not dry_run:
            facade = await sp.get_facade()
            file_ops = FileWriteOps(facade.settings, facade.client)

        results = []
        for f in candidates:
            r = await self._process_file(
                m, entry, f, file_ops, request_id, dry_run=dry_run
            )
            results.append(r)
            await self.audit.write(
                request_id=request_id,
                action=(
                    "import_failed" if r.result != "ok"
                    else "import_dry_run" if dry_run
                    else "import_completed"
                ),
                result="ok" if r.result == "ok" else "error",
                actor_email=actor_email,
                resource=f"table:{target}",
                payload={
                    "file": r.file_name,
                    "dry_run": dry_run,
                    "rows_in_file": r.rows_in_file,
                    "rows_mapped": r.rows_mapped,
                    "rows_quarantined": r.rows_quarantined,
                    "rows_written": r.rows_written,
                    "new_deals": r.new_deals,
                    "updated_deals": r.updated_deals,
                    "kept_unmatched": r.kept_unmatched,
                    "conformance_pct": (
                        round(100.0 * (1 - r.rows_quarantined / r.rows_in_file), 1)
                        if r.rows_in_file else 100.0
                    ),
                },
                error=r.error,
            )
            if not dry_run:
                for err in r.row_errors[:25]:
                    await self.audit.write(
                        request_id=request_id, action="import_row_error",
                        result="error", actor_email=actor_email,
                        resource=f"table:{target}", payload=err,
                    )
                if r.result == "ok":
                    await self._emit_signals(r, request_id)
                    await sp.ensure_folder(f"{drop}/processed", request_id=request_id)
                    await sp.move_item(
                        f["id"], f"{drop}/processed", request_id=request_id
                    )

        report: dict[str, Any] = {
            "result": "ok",
            "target": target,
            "files": [
                {k: v for k, v in r.__dict__.items()
                 if k not in ("row_errors", "signals")}
                for r in results
            ],
        }
        if dry_run:
            report["dry_run"] = True
            report["would_add"] = sum(r.new_deals for r in results)
            report["would_upsert"] = sum(r.updated_deals for r in results)
            report["quarantined_sample"] = [
                err for r in results for err in r.row_errors
            ][:25]
        return report

    # ── internals ──

    async def _emit_signals(self, r: ImportFileResult, request_id: str) -> None:
        """XADD one ``queue:signals`` entry per detected change (Lane L).

        Only reached after a SUCCESSFUL non-dry run. ``redis=None`` skips
        silently; a Redis blip is logged but never fails the import — signals
        are ancillary to the sheet write that already happened.
        """
        if self.redis is None or not r.signals:
            return
        ts = datetime.now(timezone.utc).isoformat()
        try:
            for sig in r.signals:
                await self.redis.xadd(
                    SIGNALS_STREAM,
                    {**sig, "request_id": request_id, "ts": ts},
                    maxlen=SIGNALS_MAXLEN,
                    approximate=True,
                )
        except Exception as e:
            log.warning("import_signals_emit_failed", file=r.file_name, error=str(e))

    async def _load_map(self, name: str) -> dict | None:
        """Load an import map: DB-first (``app.import_maps``, portal-editable),
        YAML-fallback (``dictionary/import-maps/``, the seed pack).

        A DB row with ``enabled = false`` means the map is DISABLED — raise
        ``ValueError`` (``run()`` turns that into a ``disabled`` summary + a
        denied audit row); it must NOT silently fall back to the YAML seed.
        Only when NO row exists (fresh stack) — or the table itself is missing
        (old stacks) — does the YAML seed apply. A DB spec may arrive as a JSON
        string depending on codec registration; decoded defensively, and an
        undecodable/non-object spec also falls back.
        """
        try:
            async with self.factory() as db:
                row = (
                    await db.execute(
                        text(
                            "SELECT spec, enabled FROM app.import_maps "
                            "WHERE name = :n"
                        ),
                        {"n": name},
                    )
                ).first()
        except Exception as e:  # table missing / DB down — the seed still works
            log.warning("import_map_db_lookup_failed", map=name, error=str(e))
            row = None
        if row is not None:
            if not row.enabled:
                raise ValueError(f"import map {name} is disabled")
            spec = row.spec
            if isinstance(spec, str):
                try:
                    spec = json.loads(spec)
                except ValueError:
                    spec = None
            if isinstance(spec, dict):
                return spec
            log.warning("import_map_db_spec_invalid", map=name)
        return load_import_map(name)

    async def _load_registry(self, internal_name: str):
        async with self.factory() as db:
            row = (
                await db.execute(
                    text(
                        "SELECT sharepoint_file_id, sheet_name, pk_column, columns "
                        "FROM app.table_registry WHERE internal_name = :n AND status='live'"
                    ),
                    {"n": internal_name},
                )
            ).first()
        return row

    async def _process_file(
        self,
        m: dict,
        entry: Any,
        f: dict,
        file_ops: FileWriteOps | None,
        request_id: str,
        dry_run: bool = False,
    ) -> ImportFileResult:
        res = ImportFileResult(file_name=f["name"], result="ok")
        try:
            buf = bytearray()
            async for chunk in sp.stream_content(f["id"], request_id=request_id):
                buf.extend(chunk)
            wb = load_workbook(io.BytesIO(bytes(buf)), data_only=True, read_only=True)
            ws = wb[wb.sheetnames[0]]
            rows_iter = ws.iter_rows(values_only=True)
            raw_headers = [str(h).strip() if h is not None else "" for h in next(rows_iter)]

            header_map: dict[str, str] = m.get("header_map") or {}
            value_maps: dict[str, dict] = m.get("value_maps") or {}
            transforms: dict[str, str] = m.get("transforms") or {}
            import_date = self._import_date(f["name"])

            mapped: list[dict] = []
            for rownum, raw in enumerate(rows_iter, start=2):
                if all(v is None or (isinstance(v, str) and not v.strip()) for v in raw):
                    continue
                res.rows_in_file += 1
                rowdict = dict(zip(raw_headers, raw))
                out: dict[str, Any] = {}
                errs: list[dict] = []
                for raw_h, internal in header_map.items():
                    v = rowdict.get(raw_h)
                    if isinstance(v, str):
                        v = v.strip() or None
                    if internal in value_maps and v is not None:
                        vm = value_maps[internal]
                        if str(v) in vm:
                            v = vm[str(v)]
                        elif transforms.get(internal) != "slugify_multi":
                            errs.append({
                                "file": f["name"], "row_number": rownum,
                                "column": internal,
                                "error_message": f"unmapped value {v!r}",
                            })
                            continue
                    if internal in transforms and v is not None:
                        v = _transform(
                            transforms[internal], v,
                            value_maps.get(internal),
                        )
                    if isinstance(v, datetime):
                        v = v.date()
                    out[internal] = v
                for internal, spec in (m.get("defaults") or {}).items():
                    if spec == "{import_date}":
                        out[internal] = import_date
                if not errs and self.validator is not None:
                    violations = await self.validator.validate_row(
                        m["target_table"], out
                    )
                    errs.extend(
                        {"file": f["name"], "row_number": rownum, "column": c,
                         "error_message": f"dictionary: {msg}"}
                        for c, msg in violations
                    )
                if errs:
                    res.rows_quarantined += 1
                    res.row_errors.extend(errs)
                    continue
                mapped.append(out)
            res.rows_mapped = len(mapped)

            headers_by_name = {
                c["name"]: c.get("source_header", c["name"])
                for c in (entry.columns or [])
            }
            pk_header = headers_by_name.get(entry.pk_column, entry.pk_column)
            preserve_headers = [
                headers_by_name.get(n, n) for n in (m.get("preserve_on_upsert") or [])
            ]
            stage_header = headers_by_name.get("stage", "stage")

            def signal(kind: str, r: dict, from_stage: Any) -> dict:
                # Empty strings for unknown fields (tables without these columns).
                return {
                    "kind": kind,
                    "deal_id": str(r.get("deal_id", r.get(entry.pk_column)) or ""),
                    "sav_id": str(r.get("sav_id") or ""),
                    "from_stage": str(from_stage or ""),
                    "to_stage": str(r.get("stage") or ""),
                }

            def mutate(sheet_ws):
                headers = [
                    str(c.value).strip() if c.value is not None else ""
                    for c in sheet_ws[1]
                ]
                idx = {h: i + 1 for i, h in enumerate(headers) if h}
                existing: dict[str, dict] = {}
                for row in sheet_ws.iter_rows(min_row=2):
                    pk_cell = row[idx[pk_header] - 1].value
                    if pk_cell is None:
                        continue
                    existing[str(pk_cell)] = {
                        h: row[idx[h] - 1].value for h in idx
                    }
                if sheet_ws.max_row >= 2:
                    sheet_ws.delete_rows(2, sheet_ws.max_row - 1)

                out_rows: list[dict] = []
                for r in mapped:
                    sheet_row = {
                        headers_by_name.get(k, k): v for k, v in r.items()
                    }
                    prev = existing.pop(str(r[entry.pk_column]), None)
                    if prev is None:
                        res.new_deals += 1
                        res.signals.append(signal("new_deal", r, from_stage=None))
                    else:
                        res.updated_deals += 1
                        old_stage = prev.get(stage_header)
                        new_stage = r.get("stage")
                        if new_stage is not None and str(old_stage or "") != str(new_stage):
                            kind = (
                                "closed_won" if str(new_stage) == CLOSED_WON_STAGE
                                else "stage_change"
                            )
                            res.signals.append(signal(kind, r, from_stage=old_stage))
                        for ph in preserve_headers:
                            if prev.get(ph) is not None:
                                sheet_row[ph] = prev[ph]
                    out_rows.append(sheet_row)
                res.kept_unmatched = len(existing)
                out_rows.extend(existing.values())

                for i, sr in enumerate(out_rows, start=2):
                    for h, col in idx.items():
                        v = sr.get(h)
                        if v is not None:
                            cell = sheet_ws.cell(row=i, column=col, value=v)
                            if isinstance(v, date):
                                cell.number_format = "yyyy-mm-dd"
                return len(out_rows)

            if dry_run:
                # Same download + mutate as file_ops.edit, WITHOUT the upload:
                # the counts (new/updated/kept) come out of `mutate` exactly as
                # a real run would compute them; the workbook is discarded.
                tbuf = bytearray()
                async for chunk in sp.stream_content(
                    entry.sharepoint_file_id, request_id=request_id
                ):
                    tbuf.extend(chunk)
                twb = load_workbook(io.BytesIO(bytes(tbuf)))
                if entry.sheet_name not in twb.sheetnames:
                    raise sp.NotFound(
                        f"sheet {entry.sheet_name!r} not found in workbook "
                        f"(have: {twb.sheetnames})"
                    )
                mutate(twb[entry.sheet_name])
                res.rows_written = 0  # nothing written on a dry run
            else:
                rows_written, _ = await file_ops.edit(
                    entry.sharepoint_file_id, entry.sheet_name, mutate, request_id
                )
                res.rows_written = int(rows_written)
            return res
        except Exception as e:  # per-file isolation; summary carries the error
            log.exception("import_file_failed", file=f["name"])
            res.result = "error"
            res.error = str(e)[:300]
            return res

    @staticmethod
    def _import_date(filename: str) -> date:
        m = _DATE_IN_NAME_RE.search(filename)
        if m:
            try:
                return date.fromisoformat(m.group(1))
            except ValueError:
                pass
        return date.today()
