import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Card, ErrorBanner, PageTitle, Skeleton } from "../components/Card";
import { fetchJson, type ApiError } from "../lib/api";

/* ════════════════════════════════════════════════════════════════════
   Database — a read-only browser over the app / audit / data schemas.

   Left: a tree (schema → table). Right: the selected table's Columns and
   Rows. Everything is served by the app_admin role (SELECT-only) through
   /api/database/*; no control on this page can mutate anything.
   ════════════════════════════════════════════════════════════════════ */

type TreeTable = { name: string; columns: number; est_rows: number };
type TreeSchema = { schema: string; tables: TreeTable[] };
type TreeResponse = { schemas: TreeSchema[] };

type ColumnMeta = {
  name: string;
  data_type: string;
  nullable: boolean;
  is_pk: boolean;
  ordinal: number;
};
type ColumnsResponse = { schema: string; table: string; columns: ColumnMeta[] };

type RowsResponse = {
  schema: string;
  table: string;
  columns: string[];
  rows: Record<string, unknown>[];
  total: number;
  limit: number;
  offset: number;
  order_by: string | null;
  dir: string;
  redacted: string[];
};

const PAGE_SIZE = 50;

export function DatabasePage() {
  const [params, setParams] = useSearchParams();
  const schema = params.get("schema");
  const table = params.get("table");
  const tab = (params.get("tab") as "columns" | "rows" | null) ?? "rows";

  const select = (s: string, t: string) => {
    setParams({ schema: s, table: t, tab });
  };
  const setTab = (t: "columns" | "rows") => {
    if (schema && table) setParams({ schema, table, tab: t });
  };

  return (
    <>
      <PageTitle
        title="Database"
        hint="Read-only view of the Postgres database (app · audit · data). Navigate the tree, inspect a table's columns, and page through its rows. Nothing here can change data — the portal's DB role is SELECT-only, and secret columns (e.g. token hashes) are masked."
      />
      <div className="-mt-3 mb-3">
        <Link to="/api-docs/database" className="text-xs text-accent font-mono">
          API reference →
        </Link>
      </div>
      <div className="grid grid-cols-1 md:grid-cols-[300px_1fr] gap-4 h-[calc(100vh-230px)]">
        <SchemaTree selected={table ? `${schema}.${table}` : null} onSelect={select} />
        {schema && table ? (
          <TableDetail
            schema={schema}
            table={table}
            tab={tab}
            onTab={setTab}
          />
        ) : (
          <Card>
            <div className="text-sm text-ink-muted">
              Pick a table from the tree to inspect its columns and rows.
            </div>
          </Card>
        )}
      </div>
    </>
  );
}

/* ── left: schema → table tree ─────────────────────────────────────── */

function SchemaTree({
  selected,
  onSelect,
}: {
  selected: string | null;
  onSelect: (schema: string, table: string) => void;
}) {
  const tree = useQuery<TreeResponse, ApiError>({
    queryKey: ["db-tree"],
    queryFn: () => fetchJson<TreeResponse>("/api/database/tree"),
    staleTime: 30_000,
  });

  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const toggle = (s: string) =>
    setCollapsed((prev) => ({ ...prev, [s]: !prev[s] }));

  const totalTables =
    tree.data?.schemas.reduce((a, s) => a + s.tables.length, 0) ?? 0;

  return (
    <Card title="Schemas" subtitle={`${totalTables} tables`}>
      <div className="overflow-y-auto max-h-[calc(100vh-300px)] -mx-1 px-1">
        {tree.isLoading && <Skeleton className="h-40" />}
        {tree.isError && (
          <ErrorBanner code={tree.error.code} message={tree.error.message} />
        )}
        {tree.data &&
          tree.data.schemas.map((s) => {
            const isCollapsed = collapsed[s.schema];
            return (
              <div key={s.schema} className="mb-1">
                <button
                  onClick={() => toggle(s.schema)}
                  className="w-full flex items-center gap-1.5 py-1.5 text-left"
                  aria-expanded={!isCollapsed}
                >
                  <Caret open={!isCollapsed} />
                  <span
                    className="font-mono text-xs uppercase tracking-wider"
                    style={{ color: "var(--text)" }}
                  >
                    {s.schema}
                  </span>
                  <span className="text-[10px] text-ink-muted">
                    {s.tables.length}
                  </span>
                </button>
                {!isCollapsed && (
                  <ul className="ml-3 border-l" style={{ borderColor: "var(--hairline)" }}>
                    {s.tables.length === 0 && (
                      <li className="text-xs text-ink-muted pl-3 py-1">
                        (no tables)
                      </li>
                    )}
                    {s.tables.map((t) => {
                      const key = `${s.schema}.${t.name}`;
                      const active = selected === key;
                      return (
                        <li key={key}>
                          <button
                            onClick={() => onSelect(s.schema, t.name)}
                            title={`${key} · ${t.est_rows.toLocaleString()} rows (est) · ${t.columns} cols`}
                            className={`w-full text-left pl-3 pr-2 py-1 rounded flex items-center justify-between gap-2 ${
                              active ? "bg-accent/10 text-accent" : "hover:bg-bg-raised/60"
                            }`}
                          >
                            <span className="font-mono text-xs truncate">
                              {t.name}
                            </span>
                            <span className="text-[10px] text-ink-muted shrink-0 tabular-nums">
                              {fmtCount(t.est_rows)}
                            </span>
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </div>
            );
          })}
      </div>
    </Card>
  );
}

/* ── right: the selected table ─────────────────────────────────────── */

function TableDetail({
  schema,
  table,
  tab,
  onTab,
}: {
  schema: string;
  table: string;
  tab: "columns" | "rows";
  onTab: (t: "columns" | "rows") => void;
}) {
  return (
    // min-w-0 lets this grid item shrink below the table's intrinsic width so
    // the Rows/Columns panes scroll horizontally instead of stretching the page.
    <div className="card" style={{ minWidth: 0 }}>
      <div className="flex items-center justify-between gap-3 mb-3">
        <div className="min-w-0">
          <div className="font-mono text-sm" style={{ color: "var(--text)" }}>
            <span className="text-ink-muted">{schema}.</span>
            {table}
          </div>
          <div className="eyebrow mt-1">read-only</div>
        </div>
        <div className="flex items-center gap-1 shrink-0">
          <TabButton active={tab === "rows"} onClick={() => onTab("rows")}>
            Rows
          </TabButton>
          <TabButton active={tab === "columns"} onClick={() => onTab("columns")}>
            Columns
          </TabButton>
        </div>
      </div>
      {tab === "columns" ? (
        <ColumnsView schema={schema} table={table} />
      ) : (
        <RowsView schema={schema} table={table} />
      )}
    </div>
  );
}

function TabButton({
  active,
  onClick,
  children,
}: {
  active: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      onClick={onClick}
      className="px-3 py-1 rounded text-xs font-medium"
      style={
        active
          ? { background: "var(--accent-soft)", color: "var(--accent)", border: "1px solid var(--accent-line)" }
          : { background: "transparent", color: "var(--muted)", border: "1px solid transparent" }
      }
    >
      {children}
    </button>
  );
}

/* ── columns tab ───────────────────────────────────────────────────── */

function ColumnsView({ schema, table }: { schema: string; table: string }) {
  const q = useQuery<ColumnsResponse, ApiError>({
    queryKey: ["db-columns", schema, table],
    queryFn: () =>
      fetchJson<ColumnsResponse>(
        `/api/database/schemas/${encodeURIComponent(schema)}/tables/${encodeURIComponent(table)}/columns`,
      ),
  });

  if (q.isLoading) return <Skeleton className="h-40" />;
  if (q.isError) return <ErrorBanner code={q.error.code} message={q.error.message} />;
  const cols = q.data?.columns ?? [];
  if (cols.length === 0)
    return <div className="text-sm text-ink-muted">No columns.</div>;

  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm border-collapse">
        <thead>
          <tr className="text-left">
            <Th>#</Th>
            <Th>Column</Th>
            <Th>Type</Th>
            <Th>Nullable</Th>
            <Th>Key</Th>
          </tr>
        </thead>
        <tbody>
          {cols.map((c) => (
            <tr key={c.name} style={{ borderTop: "1px solid var(--hairline-soft)" }}>
              <Td mono muted>{c.ordinal}</Td>
              <Td mono>{c.name}</Td>
              <Td mono muted>{c.data_type}</Td>
              <Td muted>{c.nullable ? "yes" : "no"}</Td>
              <Td>{c.is_pk ? <span className="pill-live">PK</span> : ""}</Td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/* ── rows tab ──────────────────────────────────────────────────────── */

function RowsView({ schema, table }: { schema: string; table: string }) {
  const [offset, setOffset] = useState(0);
  const [orderBy, setOrderBy] = useState<string | null>(null);
  const [dir, setDir] = useState<"asc" | "desc">("asc");

  // Reset paging + sort whenever the table changes.
  useEffect(() => {
    setOffset(0);
    setOrderBy(null);
    setDir("asc");
  }, [schema, table]);

  const qs = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) });
  if (orderBy) {
    qs.set("order_by", orderBy);
    qs.set("dir", dir);
  }
  const q = useQuery<RowsResponse, ApiError>({
    queryKey: ["db-rows", schema, table, offset, orderBy, dir],
    queryFn: () =>
      fetchJson<RowsResponse>(
        `/api/database/schemas/${encodeURIComponent(schema)}/tables/${encodeURIComponent(table)}/rows?${qs.toString()}`,
      ),
    placeholderData: (prev) => prev,
  });

  const sortOn = (col: string) => {
    if (orderBy === col) {
      setDir((d) => (d === "asc" ? "desc" : "asc"));
    } else {
      setOrderBy(col);
      setDir("asc");
    }
    setOffset(0);
  };

  if (q.isLoading && !q.data) return <Skeleton className="h-64" />;
  if (q.isError) return <ErrorBanner code={q.error.code} message={q.error.message} />;

  const data = q.data;
  if (!data) return null;
  const redacted = new Set(data.redacted);
  // The server picks a default sort (e.g. _id desc) when we send none; reflect it.
  const effOrderBy = orderBy ?? data.order_by;
  const effDir = orderBy ? dir : (data.dir as "asc" | "desc");

  const from = data.total === 0 ? 0 : data.offset + 1;
  const to = data.offset + data.rows.length;

  return (
    <div className="flex flex-col" style={{ height: "calc(100vh - 330px)" }}>
      <div className="flex items-center justify-between gap-3 mb-2">
        <span className="text-xs text-ink-muted font-mono">
          {from}–{to} of {data.total.toLocaleString()}
          {redacted.size > 0 && (
            <span className="ml-2" style={{ color: "var(--faint)" }}>
              · {redacted.size} column{redacted.size === 1 ? "" : "s"} masked
            </span>
          )}
        </span>
        <div className="flex items-center gap-1">
          <button
            className="btn-ghost text-xs"
            style={{ height: 26, padding: "0 10px" }}
            disabled={data.offset === 0}
            onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
          >
            ← Prev
          </button>
          <button
            className="btn-ghost text-xs"
            style={{ height: 26, padding: "0 10px" }}
            disabled={to >= data.total}
            onClick={() => setOffset(offset + PAGE_SIZE)}
          >
            Next →
          </button>
        </div>
      </div>

      {data.rows.length === 0 ? (
        <div className="text-sm text-ink-muted py-8 text-center">
          This table has no rows.
        </div>
      ) : (
        <div className="overflow-auto flex-1 rounded" style={{ border: "1px solid var(--hairline)" }}>
          <table className="text-sm border-collapse" style={{ minWidth: "100%" }}>
            <thead className="sticky top-0 z-10">
              <tr>
                {data.columns.map((col) => {
                  const isSorted = effOrderBy === col;
                  return (
                    <th
                      key={col}
                      onClick={() => sortOn(col)}
                      title={`Sort by ${col}`}
                      className="text-left whitespace-nowrap cursor-pointer select-none font-mono text-[11px] uppercase tracking-wider"
                      style={{
                        padding: "7px 10px",
                        background: "var(--surface-2)",
                        borderBottom: "1px solid var(--hairline)",
                        color: redacted.has(col) ? "var(--faint)" : "var(--muted)",
                      }}
                    >
                      {col}
                      {redacted.has(col) && " 🔒"}
                      {isSorted && (
                        <span style={{ color: "var(--accent)" }}>
                          {effDir === "asc" ? " ▲" : " ▼"}
                        </span>
                      )}
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody>
              {data.rows.map((row, i) => (
                <tr key={i} style={{ borderTop: "1px solid var(--hairline-soft)" }}>
                  {data.columns.map((col) => (
                    <td
                      key={col}
                      className="whitespace-nowrap font-mono text-[12px]"
                      style={{ padding: "6px 10px", maxWidth: 360, overflow: "hidden", textOverflow: "ellipsis" }}
                      title={cellTitle(row[col])}
                    >
                      <Cell value={row[col]} redacted={redacted.has(col)} />
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function Cell({ value, redacted }: { value: unknown; redacted: boolean }) {
  if (redacted || value === "••••••")
    return <span style={{ color: "var(--faint)" }}>••••••</span>;
  if (value === null || value === undefined)
    return <span style={{ color: "var(--faint)", fontStyle: "italic" }}>null</span>;
  if (typeof value === "boolean")
    return <span style={{ color: "var(--muted)" }}>{value ? "true" : "false"}</span>;
  const text = typeof value === "object" ? JSON.stringify(value) : String(value);
  return <span style={{ color: "var(--text-body)" }}>{text}</span>;
}

/* ── small helpers ─────────────────────────────────────────────────── */

function Th({ children }: { children: React.ReactNode }) {
  return (
    <th
      className="font-mono text-[11px] uppercase tracking-wider text-left"
      style={{ padding: "6px 10px", color: "var(--muted)" }}
    >
      {children}
    </th>
  );
}

function Td({
  children,
  mono,
  muted,
}: {
  children: React.ReactNode;
  mono?: boolean;
  muted?: boolean;
}) {
  return (
    <td
      className={mono ? "font-mono text-[12px]" : "text-[12px]"}
      style={{ padding: "6px 10px", color: muted ? "var(--muted)" : "var(--text-body)" }}
    >
      {children}
    </td>
  );
}

function Caret({ open }: { open: boolean }) {
  return (
    <svg
      width="10"
      height="10"
      viewBox="0 0 12 12"
      fill="none"
      stroke="var(--faint)"
      strokeWidth="1.6"
      style={{ transform: open ? "rotate(90deg)" : "none", transition: "transform 0.12s" }}
      aria-hidden
    >
      <path d="M4.5 2.5 L8 6 L4.5 9.5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function cellTitle(value: unknown): string {
  if (value === null || value === undefined) return "null";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function fmtCount(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1000) return `${(n / 1000).toFixed(n >= 10_000 ? 0 : 1)}k`;
  return String(n);
}
