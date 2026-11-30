import { BASE } from "../lib/base";
import { Link } from "react-router-dom";
import { Card, PageTitle } from "../components/Card";
import { useToast } from "../components/Toast";
import { fetchJson } from "../lib/api";

/* ════════════════════════════════════════════════════════════════════
   Database API — human-readable reference for the /api/database/* browser
   API. The canonical machine-readable contract is the OpenAPI 3.1 document
   served at /api/database/openapi.json (and committed to
   docs/openapi-admin-database.json); this page renders a curated view of it
   and lets you download the spec.
   ════════════════════════════════════════════════════════════════════ */

const RAW_URL = `${BASE}/api/database/openapi.json`;

type Param = {
  name: string;
  loc: "path" | "query";
  type: string;
  required?: boolean;
  desc: string;
};

type Endpoint = {
  method: string;
  path: string;
  title: string;
  desc: string;
  audited?: boolean;
  params?: Param[];
  example: string;
  errors: string[];
};

const ENDPOINTS: Endpoint[] = [
  {
    method: "GET",
    path: "/api/database/tree",
    title: "List schemas and their tables",
    desc: "Returns the app, audit and data schemas, each with its tables, a column count, and an estimated row count (pg_class.reltuples — no per-table COUNT). Metadata only; not audited.",
    example: `{
  "schemas": [
    { "schema": "app",   "tables": [ { "name": "users", "columns": 6, "est_rows": 15 } ] },
    { "schema": "audit", "tables": [ { "name": "events", "columns": 10, "est_rows": 44443 } ] },
    { "schema": "data",  "tables": [ { "name": "funnel", "columns": 23, "est_rows": 22 } ] }
  ]
}`,
    errors: ["401 — no/invalid session"],
  },
  {
    method: "GET",
    path: "/api/database/schemas/{schema}/tables/{table}/columns",
    title: "Column metadata for one table",
    desc: "Each column's name, SQL type, nullability and primary-key flag, ordered by ordinal position. Metadata only; not audited.",
    params: [
      { name: "schema", loc: "path", type: "app | audit | data", required: true, desc: "Database schema (closed set)." },
      { name: "table", loc: "path", type: "identifier", required: true, desc: "Table name; must exist in the schema." },
    ],
    example: `{
  "schema": "data",
  "table": "funnel",
  "columns": [
    { "name": "_id", "data_type": "bigint", "nullable": false, "is_pk": true, "ordinal": 1 },
    { "name": "deal_id", "data_type": "text", "nullable": false, "is_pk": false, "ordinal": 5 }
  ]
}`,
    errors: ["400 — bad schema / identifier", "401 — no/invalid session", "404 — no such table"],
  },
  {
    method: "GET",
    path: "/api/database/schemas/{schema}/tables/{table}/rows",
    title: "Paginated rows from one table",
    desc: "A page of rows (SELECT *). When order_by is omitted the server sorts by _id descending (newest first) if that column exists. Secret columns are masked (see redacted). Writes one audit.events row (action=db_browse).",
    audited: true,
    params: [
      { name: "schema", loc: "path", type: "app | audit | data", required: true, desc: "Database schema (closed set)." },
      { name: "table", loc: "path", type: "identifier", required: true, desc: "Table name; must exist in the schema." },
      { name: "limit", loc: "query", type: "integer", desc: "Page size, clamped to 1..200 (default 50)." },
      { name: "offset", loc: "query", type: "integer", desc: "Row offset ≥ 0 (default 0)." },
      { name: "order_by", loc: "query", type: "string", desc: "Sort column; must be a real column of the table. Defaults to _id when present." },
      { name: "dir", loc: "query", type: "asc | desc", desc: "Sort direction (default asc)." },
    ],
    example: `{
  "schema": "data",
  "table": "funnel",
  "columns": ["_id", "deal_id", "stage"],
  "rows": [
    { "_id": 29, "deal_id": "D-1042", "stage": "Qualify" },
    { "_id": 28, "deal_id": "D-1041", "stage": "Propose" }
  ],
  "total": 22,
  "limit": 50,
  "offset": 0,
  "order_by": "_id",
  "dir": "desc",
  "redacted": []
}`,
    errors: [
      "400 — bad schema / identifier / order_by / dir",
      "401 — no/invalid session",
      "403 — database permission denied",
      "404 — no such table",
    ],
  },
];

export function DatabaseApiDocsPage() {
  const toast = useToast();

  async function download() {
    try {
      const spec = await fetchJson<unknown>("/api/database/openapi.json");
      const blob = new Blob([JSON.stringify(spec, null, 2)], {
        type: "application/json",
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "se-engine-database-api.openapi.json";
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      toast.push({ kind: "ok", message: "OpenAPI spec downloaded" });
    } catch {
      toast.push({ kind: "error", message: "Could not fetch the OpenAPI spec" });
    }
  }

  return (
    <>
      <PageTitle
        title="Database API"
        hint="Reference for the read-only /api/database/* browser API — the endpoints behind the Data → Database screen. The canonical contract is the OpenAPI 3.1 document below."
      />

      <div className="flex flex-wrap items-center gap-2 mb-5">
        <button className="btn-primary" onClick={download}>
          Download OpenAPI 3.1 (JSON)
        </button>
        <a className="btn-ghost" href={RAW_URL} target="_blank" rel="noopener noreferrer">
          View raw JSON ↗
        </a>
        <Link className="btn-ghost" to="/database">
          Open the Database browser →
        </Link>
      </div>

      <Card title="Overview">
        <div className="text-sm text-ink-secondary space-y-3" style={{ maxWidth: "72ch" }}>
          <p>
            This API powers the portal's read-only database browser. It exposes the
            three Postgres schemas — <Mono>app</Mono>, <Mono>audit</Mono> and{" "}
            <Mono>data</Mono> — for inspection. It is served by the admin portal
            (<Mono>se_engine.admin</Mono>) and is not a public, keyed surface. For
            the programmatic cross-engine API, see{" "}
            <Link to="/api-keys" className="text-accent">API Keys</Link> and the{" "}
            <Mono>/v1</Mono> reference.
          </p>
          <ul className="list-disc pl-5 space-y-1.5">
            <li>
              <b>Read-only by construction.</b> Every query runs under the{" "}
              <Mono>app_admin</Mono> role, which holds <Mono>SELECT</Mono> — and no
              write privileges — on these schemas. There is no write endpoint.
            </li>
            <li>
              <b>Identifier safety.</b> <Mono>schema</Mono> is a closed set;{" "}
              <Mono>table</Mono> and <Mono>order_by</Mono> are resolved against the
              live catalog and re-checked against a strict identifier regex before
              being quoted into SQL. Projection is always <Mono>SELECT *</Mono>.
            </li>
            <li>
              <b>Secret redaction.</b> Columns that look like secrets (
              <Mono>token_hash</Mono>, <Mono>*secret*</Mono>, <Mono>*password*</Mono>,{" "}
              <Mono>*api_key*</Mono>) are returned as <Mono>••••••</Mono>; the masked
              column names appear in each rows response's <Mono>redacted</Mono> array.
            </li>
            <li>
              <b>Audit.</b> <Mono>/rows</Mono> returns row content and writes one{" "}
              <Mono>audit.events</Mono> row per call (<Mono>action=db_browse</Mono>);{" "}
              <Mono>/tree</Mono> and <Mono>/columns</Mono> are not audited.
            </li>
          </ul>
        </div>
      </Card>

      <div className="mt-5">
        <Card title="Base URL & authentication">
          <div className="text-sm text-ink-secondary space-y-2" style={{ maxWidth: "72ch" }}>
            <p>
              Base URL <Mono>{BASE}</Mono> (the edge proxy strips the{" "}
              <Mono>/portal</Mono> prefix). All routes require the portal session
              cookie (<Mono>se_admin_session</Mono>) issued by{" "}
              <Mono>POST /api/login</Mono>; the <Mono>/portal</Mono> surface is
              additionally protected by HTTP basic auth at the edge. A request
              without a valid session returns <Mono>401</Mono>.
            </p>
          </div>
        </Card>
      </div>

      <div className="mt-5 space-y-5">
        {ENDPOINTS.map((e) => (
          <EndpointCard key={e.path} e={e} />
        ))}
      </div>

      <div className="mt-5">
        <Card title="Error envelope">
          <div className="text-sm text-ink-secondary" style={{ maxWidth: "72ch" }}>
            <p className="mb-3">
              Every error is a JSON object with a stable machine{" "}
              <Mono>code</Mono> and a human <Mono>message</Mono> (optionally{" "}
              <Mono>details</Mono>):
            </p>
            <Pre>{`{ "code": "not_found", "message": "no table data.nope" }`}</Pre>
            <p className="mt-3">
              Codes: <Mono>validation</Mono> (400), <Mono>unauthorized</Mono> (401),{" "}
              <Mono>forbidden</Mono> (403), <Mono>not_found</Mono> (404),{" "}
              <Mono>internal</Mono> (500).
            </p>
          </div>
        </Card>
      </div>
    </>
  );
}

function EndpointCard({ e }: { e: Endpoint }) {
  return (
    <div className="card" style={{ minWidth: 0 }}>
      <div className="flex flex-wrap items-center gap-2 mb-1">
        <MethodBadge method={e.method} />
        <code className="font-mono text-sm break-all" style={{ color: "var(--text)" }}>
          {e.path}
        </code>
        {e.audited && <span className="pill-accent">audited</span>}
      </div>
      <div className="text-[15px] font-medium text-ink-primary mb-1">{e.title}</div>
      <p className="text-sm text-ink-secondary mb-3" style={{ maxWidth: "72ch" }}>
        {e.desc}
      </p>

      {e.params && e.params.length > 0 && (
        <div className="mb-3 overflow-x-auto">
          <table className="text-sm border-collapse">
            <thead>
              <tr>
                <ThMini>Parameter</ThMini>
                <ThMini>In</ThMini>
                <ThMini>Type</ThMini>
                <ThMini>Description</ThMini>
              </tr>
            </thead>
            <tbody>
              {e.params.map((p) => (
                <tr key={p.name} style={{ borderTop: "1px solid var(--hairline-soft)" }}>
                  <TdMini>
                    <span className="font-mono">{p.name}</span>
                    {p.required && <span style={{ color: "var(--err-t)" }}> *</span>}
                  </TdMini>
                  <TdMini muted>{p.loc}</TdMini>
                  <TdMini mono muted>{p.type}</TdMini>
                  <TdMini>{p.desc}</TdMini>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="text-xs text-ink-muted mb-1 font-mono uppercase tracking-wider">
        200 response
      </div>
      <Pre>{e.example}</Pre>

      <div className="text-xs text-ink-muted mt-3">
        Errors:{" "}
        {e.errors.map((x, i) => (
          <span key={x}>
            {i > 0 && " · "}
            <span className="font-mono">{x}</span>
          </span>
        ))}
      </div>
    </div>
  );
}

/* ── small presentational helpers ──────────────────────────────────── */

function MethodBadge({ method }: { method: string }) {
  return (
    <span
      className="font-mono text-[11px] font-semibold px-2 py-0.5 rounded"
      style={{ background: "var(--accent-soft)", color: "var(--accent)", border: "1px solid var(--accent-line)" }}
    >
      {method}
    </span>
  );
}

function Mono({ children }: { children: React.ReactNode }) {
  return (
    <code className="font-mono text-[0.86em]" style={{ color: "var(--text-body)" }}>
      {children}
    </code>
  );
}

function Pre({ children }: { children: React.ReactNode }) {
  return (
    <pre
      className="text-xs font-mono overflow-x-auto rounded-md p-3"
      style={{ background: "var(--surface-2)", border: "1px solid var(--hairline)", color: "var(--text-body)" }}
    >
      {children}
    </pre>
  );
}

function ThMini({ children }: { children: React.ReactNode }) {
  return (
    <th
      className="text-left font-mono text-[10px] uppercase tracking-wider whitespace-nowrap"
      style={{ padding: "4px 12px 4px 0", color: "var(--muted)" }}
    >
      {children}
    </th>
  );
}

function TdMini({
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
      style={{ padding: "5px 12px 5px 0", color: muted ? "var(--muted)" : "var(--text-body)", verticalAlign: "top" }}
    >
      {children}
    </td>
  );
}
