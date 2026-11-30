#!/usr/bin/env python3
"""Generate the pilot SharePoint workbooks FROM the dictionary contract.

Reads dictionary/*.yaml (structure + taxonomies) and pilots/sample_data.py
(fictional dataset), emits:

  pilots/engine1-pipeline/SE_Master_Workbook.xlsx     (5 sheets + _Lists)
  pilots/engine3-cx-tac/CX_TAC_Governance.xlsx        (3 sheets + _Lists)
  pilots/imports/sfdc_funnel_2026-07-03.xlsx          (raw SFDC report shape)
  pilots/seeds/pilot-registry.generated.sql           (table_registry rows, P8-2 template)

Re-run after any dictionary change: python3 pilots/generate_workbooks.py
"""
import json
import sys
from pathlib import Path

import yaml
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

ROOT = Path(__file__).resolve().parent.parent
DICT_DIR = ROOT / "dictionary"
OUT = ROOT / "pilots"
sys.path.insert(0, str(OUT))


def _rel(p):
    """Path relative to the repo root when under it; absolute otherwise."""
    try:
        return p.relative_to(ROOT)
    except ValueError:
        return p

import sample_data  # noqa: E402

HEADER_FILL = PatternFill("solid", start_color="1B3A5C")
HEADER_FONT = Font(bold=True, color="FFFFFF")
DV_ROWS = 500          # how many data rows get dropdown validation
DATE_FMT = "yyyy-mm-dd"
DATETIME_FMT = "yyyy-mm-dd hh:mm"
MONEY_FMT = "#,##0"
TAB_COLORS = {
    "Funnel": "1F6FB2", "Internal_Funnel": "2E9BD6", "Funnel_Creation": "63B4E0",
    "Activities": "8FCBEA", "BE_Planning": "BFE0F2",
    "TAC_Cases": "B23A2E", "CX_Engagements": "D6702E", "Prevention_Patterns": "E0A063",
    # v0.3 sheets (2026-07-06) — one hue family per engine workbook
    "BE_Reviews": "D8ECF8",                                          # engine 1 blues
    "Handoffs": "EFC08C",                                            # engine 3 oranges
    "Partner_Gaps": "2E9B6E",                                        # engine 2 greens
    "Learning_Paths": "6B4FA3", "Win_Stories": "9678C8",             # engine 4 purples
    "Event_Invites": "2EA8A0",                                       # engine 5 teals
    "Campaigns": "C29A2E",                                           # engine 6 ambers
    "Pack_Usage": "7A8B2E",                                          # engine 7 olives
    "Automation_Use_Cases": "A23A8C", "Assistants": "C05EA8",        # engine 9 magentas
    "Assistant_Feedback": "DDA8CF",
    "Communities": "2E7D5B", "Community_Sessions": "5BA88A",         # engine 10 sea greens
}


def load_yaml(path):
    with open(path) as f:
        return yaml.safe_load(f)


def build_lists_sheet(wb, taxonomies):
    """Hidden _Lists sheet: one taxonomy per column. Returns {taxonomy: range_ref}."""
    ws = wb.create_sheet("_Lists")
    refs = {}
    for idx, (name, values) in enumerate(sorted(taxonomies.items()), start=1):
        col = get_column_letter(idx)
        ws.cell(row=1, column=idx, value=name).font = Font(bold=True)
        for r, v in enumerate(values, start=2):
            ws.cell(row=r, column=idx, value=v)
        refs[name] = f"_Lists!${col}$2:${col}${len(values) + 1}"
        ws.column_dimensions[col].width = max(len(name), max(len(v) for v in values)) + 2
    ws.sheet_state = "hidden"
    return refs


def write_table_sheet(wb, table, rows, list_refs, taxonomies):
    ws = wb.create_sheet(table["sheet_name"])
    if table["sheet_name"] in TAB_COLORS:
        ws.sheet_properties.tabColor = TAB_COLORS[table["sheet_name"]]
    cols = table["columns"]

    # header row
    for c_idx, col in enumerate(cols, start=1):
        cell = ws.cell(row=1, column=c_idx, value=col["source_header"])
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(vertical="center")
        note = None
        if col.get("multi_value"):
            tax = col.get("taxonomy")
            note = ("Multi-value: semicolon-separated"
                    + (f" slugs from taxonomy '{tax}' (see _Lists)" if tax else ""))
        elif col.get("format") == "fiscal_quarter":
            note = "Format: FY26Q4"
        elif col.get("key"):
            note = f"Canonical key: {col['key']}"
        if note:
            cell.comment = Comment(note, "SE Engine dictionary")

    # data rows
    for r_idx, row in enumerate(rows, start=2):
        for c_idx, col in enumerate(cols, start=1):
            val = row.get(col["name"])
            if val is None:
                continue
            if col["sql_type"] == "BOOLEAN":
                val = "TRUE" if val in (True, "TRUE") else "FALSE"
            cell = ws.cell(row=r_idx, column=c_idx, value=val)
            if col["sql_type"] == "DATE":
                cell.number_format = DATE_FMT
            elif col["sql_type"] == "TIMESTAMPTZ":
                cell.number_format = DATETIME_FMT
            elif col["sql_type"] == "NUMERIC":
                cell.number_format = MONEY_FMT

    # dropdown validations (single-value taxonomy + boolean columns)
    for c_idx, col in enumerate(cols, start=1):
        letter = get_column_letter(c_idx)
        rng = f"{letter}2:{letter}{DV_ROWS}"
        if col.get("taxonomy") and not col.get("multi_value"):
            dv = DataValidation(type="list", formula1=list_refs[col["taxonomy"]],
                                allow_blank=col.get("nullable", True), showErrorMessage=True)
            dv.error = f"Value must come from taxonomy '{col['taxonomy']}' (see _Lists sheet)"
            ws.add_data_validation(dv)
            dv.add(rng)
        elif col["sql_type"] == "BOOLEAN":
            dv = DataValidation(type="list", formula1='"TRUE,FALSE"',
                                allow_blank=col.get("nullable", True), showErrorMessage=True)
            ws.add_data_validation(dv)
            dv.add(rng)

    # column widths from content
    for c_idx, col in enumerate(cols, start=1):
        lengths = [len(col["source_header"])]
        for row in rows:
            v = row.get(col["name"])
            if v is not None:
                lengths.append(len(str(v)))
        ws.column_dimensions[get_column_letter(c_idx)].width = min(max(max(lengths) + 2, 10), 52)

    ws.freeze_panes = "A2"
    return ws


def build_engine_workbook(engine_yaml, taxonomies, out_path):
    spec = load_yaml(engine_yaml)
    wb = Workbook()
    wb.remove(wb.active)
    list_refs = build_lists_sheet(wb, taxonomies)
    for table in spec["tables"]:
        rows = sample_data.TABLE_DATA[table["internal_name"]]
        write_table_sheet(wb, table, rows, list_refs, taxonomies)
    # _Lists last in tab order
    wb.move_sheet("_Lists", offset=len(wb.sheetnames) - 1)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    print(f"  wrote {_rel(out_path)}  ({len(spec['tables'])} sheets + _Lists)")
    return spec


def build_sfdc_export(out_path):
    rows = sample_data.sfdc_export_rows()
    headers = list(rows[0].keys())
    wb = Workbook()
    ws = wb.active
    ws.title = "Report"
    for c_idx, h in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=c_idx, value=h)
        cell.font = Font(bold=True)
    for r_idx, row in enumerate(rows, start=2):
        for c_idx, h in enumerate(headers, start=1):
            v = row.get(h)
            if v is None:
                continue
            cell = ws.cell(row=r_idx, column=c_idx, value=v)
            if h == "Close Date":
                cell.number_format = DATE_FMT
            elif h == "Amount (converted)":
                cell.number_format = MONEY_FMT
    for c_idx, h in enumerate(headers, start=1):
        width = max([len(h)] + [len(str(r.get(h))) for r in rows if r.get(h) is not None]) + 2
        ws.column_dimensions[get_column_letter(c_idx)].width = min(width, 45)
    ws.freeze_panes = "A2"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    print(f"  wrote {_rel(out_path)}  ({len(rows)} rows incl. 2 new deals, "
          f"1 stage change, 2 dirty rows)")


def build_registry_sql(specs, out_path):
    lines = [
        "-- pilot table_registry rows — GENERATED by pilots/generate_workbooks.py; do not hand-edit.",
        "-- PREREQUISITES:",
        "--   1. Build item P8-2 applied: registry UNIQUE(sharepoint_file_id, sheet_name) + engine column.",
        "--   2. Workbooks uploaded to SharePoint; replace the {{..._FILE_ID}} placeholders with the",
        "--      Graph item IDs and the {{..._PATH}} placeholders with the human-readable paths.",
        "-- Tables register as status='pending'; confirm via the portal or ./ops/confirm-table-schema.",
        "BEGIN;",
    ]
    for spec in specs:
        slug = spec["engine"].upper().replace("-", "_")
        file_id, path = f"{{{{{slug}_FILE_ID}}}}", f"{{{{{slug}_PATH}}}}"
        for t in spec["tables"]:
            cols = [
                {"name": c["name"], "sql_type": c["sql_type"],
                 "nullable": bool(c.get("nullable", True)), "source_header": c["source_header"]}
                for c in t["columns"]
            ]
            cols_json = json.dumps(cols).replace("'", "''")
            lines.append(
                "INSERT INTO app.table_registry (internal_name, sharepoint_file_id, sharepoint_path, "
                "sheet_name, pk_column, pk_strategy, columns, status, engine)\n"
                f"VALUES ('{t['internal_name']}', '{file_id}', '{path}', '{t['sheet_name']}', "
                f"'{t['pk_column']}', '{t['pk_strategy']}', '{cols_json}'::jsonb, 'pending', "
                f"'{spec['engine']}')\n"
                "ON CONFLICT DO NOTHING;"
            )
    lines.append("COMMIT;")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n")
    print(f"  wrote {_rel(out_path)}")


def generate_all(out_root=None, dict_dir=None):
    """Generate every workbook + the SFDC export + the registry SQL.

    ``out_root`` defaults to the repo root (in-place refresh of pilots/);
    passing another directory writes the same relative tree there — the
    in-worker "prepare for the demo" path uses a /tmp dir (read-only rootfs).
    Reloads sample_data first so the anchor (and the hour-scale T() stamps)
    are computed at THIS call's wall clock, not module-import time.

    Returns {workbook filename: generated Path} for the engine workbooks,
    plus the SFDC export under its own filename key.
    """
    import importlib
    importlib.reload(sample_data)

    out_root = Path(out_root) if out_root else ROOT
    dict_dir = Path(dict_dir) if dict_dir else DICT_DIR
    doc = load_yaml(dict_dir / "dictionary.yaml")
    taxonomies = doc["taxonomies"]
    print(f"Generating engine workbooks from dictionary v{doc['version']}:")
    generated: dict[str, Path] = {}
    specs = []
    for yaml_path in sorted((dict_dir / "tables").glob("*.yaml")):
        spec = load_yaml(yaml_path)
        out_path = out_root / spec["output_dir"] / spec["workbook"]
        specs.append(build_engine_workbook(yaml_path, taxonomies, out_path))
        generated[spec["workbook"]] = out_path
    sfdc_path = out_root / "pilots/imports/sfdc_funnel_2026-07-03.xlsx"
    build_sfdc_export(sfdc_path)
    generated[sfdc_path.name] = sfdc_path
    build_registry_sql(specs, out_root / "pilots/seeds/pilot-registry.generated.sql")
    # Sidecar: the anchor these artifacts were generated at, so
    # verify_pilot_data.py can evaluate the SAME story later (gitignored —
    # regenerated on every run).
    anchor_path = out_root / "pilots/anchor.json"
    anchor_path.write_text(json.dumps({"anchor": str(sample_data.ANCHOR)}) + "\n")
    print("Done.")
    return generated


def main():
    generate_all()


if __name__ == "__main__":
    main()
