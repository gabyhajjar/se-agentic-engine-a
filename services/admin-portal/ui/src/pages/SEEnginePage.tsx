import { ROOT } from "../lib/base";
import { useQuery } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ErrorBanner, PageTitle } from "../components/Card";
import { fetchJson, type ApiError } from "../lib/api";

/* ════════════════════════════════════════════════════════════════════
   SE Engine — the platform's layered architecture on one diagram.

   Same renderer as the Workflow Map: absolutely-positioned cards over one
   SVG arrow layer, deterministic coordinates in the NODES / ARROWS arrays.
   Every box is tied to running code three ways — it links to the portal
   section that operates it, shows a live status pill (service health or a
   runtime feature flag), and flashes green when its subsystem acts (the
   same /api/audit/pulse feed the Workflow Map uses).
   ════════════════════════════════════════════════════════════════════ */

const CANVAS_W = 1180;
const CANVAS_H = 806;

const MAIN_X = 16;
const MAIN_W = 950; // right edge 966

// colour families approximating the reference diagram (light-theme tokens)
type Family = { border: string; tint: string; text: string };
const FAM: Record<string, Family> = {
  connector: { border: "#4f7fb0", tint: "rgba(79,127,176,0.07)", text: "#3f5f82" },
  rag: { border: "#8f78ad", tint: "rgba(143,120,173,0.10)", text: "#6b5786" },
  ai: { border: "#4f7fb0", tint: "rgba(79,127,176,0.13)", text: "#365079" },
  orchestration: { border: "#3f9096", tint: "rgba(63,144,150,0.10)", text: "#2f6f74" },
  database: { border: "#c79a52", tint: "rgba(199,154,82,0.13)", text: "#8a6320" },
  rbac: { border: "#8091a6", tint: "rgba(128,145,166,0.11)", text: "#556072" },
  api: { border: "#4f9a72", tint: "rgba(79,154,114,0.11)", text: "#3a6f57" },
  observability: { border: "#9aa4ad", tint: "rgba(154,164,173,0.10)", text: "#5f6870" },
};

type LinkSpec = { label: string; to: string; external?: boolean };
type StatusSpec =
  | { kind: "health"; service: string }
  | { kind: "flag"; key: string }
  | { kind: "none" };

type MapNode = {
  id: string;
  fam: keyof typeof FAM;
  title: string;
  sub?: string;
  desc?: string;
  x: number;
  y: number;
  w: number;
  h: number;
  links: LinkSpec[];
  status: StatusSpec;
  flashId?: string; // which flash-rule bucket lights this node
  glyph?: "db";
  vertical?: boolean; // observability band — centred stack
};

// connector row geometry (4 across MAIN_W)
const C_Y = 48;
const C_H = 94;
const C_W = 227;
const C_X = [16, 257, 498, 739];

const NODES: MapNode[] = [
  // ── row 0 · connectors ────────────────────────────────────────────
  {
    id: "sharepoint",
    fam: "connector",
    title: "SharePoint Connector",
    desc: "Sole MS Graph caller · sync detect / ingest / writeback",
    x: C_X[0], y: C_Y, w: C_W, h: C_H,
    links: [{ label: "Tables →", to: "/tables" }],
    status: { kind: "none" },
    flashId: "sync",
  },
  {
    id: "adminportal",
    fam: "connector",
    title: "Administration Portal",
    desc: "This portal · app_admin role",
    x: C_X[1], y: C_Y, w: C_W, h: C_H,
    links: [{ label: "Overview →", to: "/" }],
    status: { kind: "health", service: "admin" },
  },
  {
    id: "dashrenderer",
    fam: "connector",
    title: "Dashboard Renderer",
    desc: "Vega-Lite · read-only role",
    x: C_X[2], y: C_Y, w: C_W, h: C_H,
    links: [{ label: "Dashboards →", to: "/dashboards" }],
    status: { kind: "health", service: "dashboard" },
    flashId: "dash",
  },
  {
    id: "webexbot",
    fam: "connector",
    title: "Webex Bot",
    desc: "recv → XADD → ACK (non-blocking)",
    x: C_X[3], y: C_Y, w: C_W, h: C_H,
    links: [{ label: "Chats →", to: "/chats" }],
    status: { kind: "health", service: "bot-adapter" },
    flashId: "chat",
  },
  // ── row 1 · RAG · AI engine · NLP ─────────────────────────────────
  {
    id: "rag",
    fam: "rag",
    title: "Retrieval Augmented Generation",
    desc: "CIRCUIT RAGaaS knowledge collections",
    x: 16, y: 176, w: 202, h: 134,
    links: [{ label: "Knowledge →", to: "/knowledge" }],
    status: { kind: "flag", key: "features.ragaas_ingest_enabled" },
    flashId: "ragaas",
  },
  {
    id: "aiengine",
    fam: "ai",
    title: "AI Layer — Engine",
    desc: "Agentic orchestrator · prompt select → LLM tool loop → dispatch → authz",
    x: 232, y: 176, w: 502, h: 134,
    links: [{ label: "Prompts →", to: "/prompts" }],
    status: { kind: "health", service: "worker" },
    flashId: "actions",
  },
  {
    id: "nlp",
    fam: "rag",
    title: "Natural Language Processing",
    desc: "Cisco CIRCUIT LLM gateway",
    x: 764, y: 176, w: 202, h: 134,
    links: [{ label: "Settings →", to: "/settings" }],
    status: { kind: "none" },
  },
  // ── row 2 · orchestration ─────────────────────────────────────────
  {
    id: "orchestration",
    fam: "orchestration",
    title: "Automation & Orchestration Layer",
    desc: "Rules · nudges · digests · signals · interactions · imports · sweeps",
    x: MAIN_X, y: 344, w: MAIN_W, h: 84,
    links: [{ label: "Rules →", to: "/rules" }],
    status: { kind: "none" },
    flashId: "orchestration",
  },
  // ── row 3 · database ──────────────────────────────────────────────
  {
    id: "database",
    fam: "database",
    title: "Centralized Database",
    sub: "Database Layer",
    desc: "Postgres · schemas app / audit / data",
    x: MAIN_X, y: 448, w: MAIN_W, h: 106,
    links: [{ label: "Database →", to: "/database" }],
    status: { kind: "none" },
    flashId: "database",
    glyph: "db",
  },
  // ── row 4 · data sanity / RBAC ────────────────────────────────────
  {
    id: "rbac",
    fam: "rbac",
    title: "Data Sanity / RBAC Layer",
    desc: "Dictionary validation · taxonomies · SLAs / users · roles · authz",
    x: MAIN_X, y: 574, w: MAIN_W, h: 88,
    links: [
      { label: "Users", to: "/users" },
      { label: "Taxonomies", to: "/taxonomies" },
      { label: "Keys & SLAs", to: "/dictionary" },
    ],
    status: { kind: "none" },
    flashId: "rbac",
  },
  // ── row 5 · API gateway ───────────────────────────────────────────
  {
    id: "apigateway",
    fam: "api",
    title: "API Gateway",
    desc: "Public /v1 REST + MCP front doors · per-key RBAC",
    x: MAIN_X, y: 682, w: MAIN_W, h: 92,
    links: [{ label: "API Keys →", to: "/api-keys" }],
    status: { kind: "flag", key: "features.extapi_enabled" },
    flashId: "extapi",
  },
  // ── right · observability band ────────────────────────────────────
  {
    id: "observability",
    fam: "observability",
    title: "Observability Layer",
    desc: "Prometheus · Loki · Grafana · audit · health",
    x: 982, y: 176, w: 182, h: 598,
    links: [
      { label: "Audit", to: "/audit" },
      { label: "Grafana ↗", to: "/grafana/", external: true },
    ],
    status: { kind: "none" },
    vertical: true,
  },
];

type Arrow = {
  id: string;
  points: [number, number][];
  color: "grey" | "green";
  label?: { text: string; x: number; y: number; anchor?: "start" | "middle" | "end" };
};

// inbound-from-top into the 4 connectors + one into RAG from the left;
// green inbound-from-bottom into the API gateway; two into observability.
const ARROWS: Arrow[] = [
  ...C_X.map((cx, i): Arrow => ({
    id: `top-${i}`,
    points: [[cx + C_W / 2, 6], [cx + C_W / 2, C_Y - 2]],
    color: "grey",
  })),
  { id: "rag-in", points: [[0, 243], [14, 243]], color: "grey" },
  {
    id: "top-label",
    points: [],
    color: "grey",
    label: { text: "inbound · Webex · SharePoint · browsers", x: 16, y: 24, anchor: "start" },
  },
  // green fan into the API gateway from below
  ...[150, 340, 490, 640, 830].map((x, i): Arrow => ({
    id: `api-${i}`,
    points: [[x, CANVAS_H - 8], [x, 776]],
    color: "green",
  })),
  {
    id: "api-label",
    points: [],
    color: "green",
    label: { text: "sibling engines → /v1", x: 490, y: CANVAS_H - 14, anchor: "middle" },
  },
  // stack → observability
  { id: "obs-1", points: [[966, 360], [980, 360]], color: "grey" },
  { id: "obs-2", points: [[966, 580], [980, 580]], color: "grey" },
];

const ARROW_COLOR = { grey: "#9aa4ad", green: "#4f9a72" } as const;

/* ── live activity: audit pulse → node flashes (copied from Workflow Map) ── */

const ACTION_NODE_ACTIONS = new Set([
  "query_table", "aggregate", "describe_table", "list_tables",
  "insert_row", "update_row", "delete_row", "bulk_insert",
  "create_dashboard", "get_dashboard", "list_dashboards", "search_knowledge",
]);

const FLASH_RULES: ReadonlyArray<{ node: string; test: (s: string, a: string) => boolean }> = [
  { node: "webexbot", test: (_s, a) => a === "message_handle" },
  { node: "aiengine", test: (_s, a) => ACTION_NODE_ACTIONS.has(a) },
  { node: "sharepoint", test: (_s, a) => a.startsWith("sync_") && a !== "sync_no_change" },
  { node: "sharepoint", test: (_s, a) => a.startsWith("writeback_") || a.startsWith("import_") },
  { node: "ragaas", test: (_s, a) => a.startsWith("ragaas_") || a === "search_knowledge" },
  {
    node: "orchestration",
    test: (_s, a) =>
      a === "nudges_sent" || a === "rules_scan_now" || a.startsWith("signal_") ||
      a.startsWith("interaction_") || a.startsWith("import_") || a === "taxonomy_propagate",
  },
  { node: "dashrenderer", test: (_s, a) => a === "create_dashboard" || a === "get_dashboard" || a === "sweep_dashboards" },
  { node: "apigateway", test: (s, _a) => s === "api-gateway" || s === "mcp-gateway" },
  {
    node: "rbac",
    test: (_s, a) =>
      a === "assign_role" || a === "create_role" || a === "authz_flush" || a === "update_user" ||
      a.startsWith("taxonomy_") || a.startsWith("sla_") || a.startsWith("dictionary_key"),
  },
  { node: "database", test: (_s, a) => ["insert_row", "update_row", "delete_row", "bulk_insert"].includes(a) },
];

const FLASH_CSS = `
@keyframes seg-flash {
  0%, 100% { box-shadow: inset 0 0 0 2.5px rgba(34,197,94,0); }
  50% { box-shadow: inset 0 0 0 2.5px rgba(34,197,94,0.95); }
}
.seg-flash-overlay {
  position: absolute; inset: 0; border-radius: 12px; pointer-events: none;
  animation: seg-flash 0.36s ease-in-out 5;
}`;

type PulseResponse = {
  cursor: number;
  events: { id: number; service: string; action: string; result: string }[];
};
type HealthResponse = { services: { name: string; healthy: boolean }[] };
type SettingLite = { key: string; type: string; value: unknown };

function roundedPath(pts: [number, number][], r = 8): string {
  if (pts.length < 2) return "";
  let d = `M ${pts[0][0]} ${pts[0][1]}`;
  for (let i = 1; i < pts.length - 1; i++) {
    const [px, py] = pts[i - 1];
    const [cx, cy] = pts[i];
    const [nx, ny] = pts[i + 1];
    const inLen = Math.hypot(cx - px, cy - py);
    const outLen = Math.hypot(nx - cx, ny - cy);
    const rr = Math.min(r, inLen / 2, outLen / 2);
    const bx = cx - ((cx - px) / inLen) * rr;
    const by = cy - ((cy - py) / inLen) * rr;
    const ax = cx + ((nx - cx) / outLen) * rr;
    const ay = cy + ((ny - cy) / outLen) * rr;
    d += ` L ${bx} ${by} Q ${cx} ${cy} ${ax} ${ay}`;
  }
  const [ex, ey] = pts[pts.length - 1];
  d += ` L ${ex} ${ey}`;
  return d;
}

/* ── the page ──────────────────────────────────────────────────────── */

export function SEEnginePage() {
  const pulseCursor = useRef<number | null>(null);
  const [flashes, setFlashes] = useState<Record<string, number>>({});

  useQuery<number, ApiError>({
    queryKey: ["audit-pulse"],
    queryFn: async () => {
      const url =
        pulseCursor.current === null
          ? "/api/audit/pulse"
          : `/api/audit/pulse?after=${pulseCursor.current}`;
      const first = pulseCursor.current === null;
      const data = await fetchJson<PulseResponse>(url);
      pulseCursor.current = data.cursor;
      if (!first && data.events.length > 0) {
        const hit = new Set<string>();
        for (const ev of data.events)
          for (const rule of FLASH_RULES)
            if (rule.test(ev.service, ev.action)) hit.add(rule.node);
        if (hit.size > 0)
          setFlashes((prev) => {
            const next = { ...prev };
            for (const n of hit) next[n] = (next[n] ?? 0) + 1;
            return next;
          });
      }
      return data.cursor;
    },
    refetchInterval: 2000,
    refetchIntervalInBackground: false,
    retry: false,
  });

  const healthQ = useQuery<HealthResponse, ApiError>({
    queryKey: ["health"],
    queryFn: () => fetchJson<HealthResponse>("/api/health"),
    refetchInterval: 30_000,
  });
  const settingsQ = useQuery<{ settings: SettingLite[] }, ApiError>({
    queryKey: ["settings"],
    queryFn: () => fetchJson<{ settings: SettingLite[] }>("/api/settings"),
  });

  const health = new Map((healthQ.data?.services ?? []).map((s) => [s.name, s.healthy]));
  const settings = new Map((settingsQ.data?.settings ?? []).map((s) => [s.key, s]));

  return (
    <>
      <PageTitle
        title="SE Engine"
        hint="The platform's architecture on one diagram. Every box is a live part of the system — click it to jump to the portal section that operates it. Boxes show service health or a runtime feature flag, and flash green when that subsystem is doing something right now."
      />

      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 mb-4">
        <Legend />
      </div>

      {(healthQ.isError || settingsQ.isError) && (
        <div className="mb-4">
          <ErrorBanner
            code="degraded"
            message="Some live signals are unavailable — status pills may show blank; navigation still works."
          />
        </div>
      )}

      <div className="card" style={{ padding: 12 }}>
        <div style={{ overflowX: "auto" }}>
          <div style={{ position: "relative", width: CANVAS_W, height: CANVAS_H, margin: "0 auto" }}>
            {/* arrows */}
            <svg
              width={CANVAS_W}
              height={CANVAS_H}
              viewBox={`0 0 ${CANVAS_W} ${CANVAS_H}`}
              style={{ position: "absolute", inset: 0, pointerEvents: "none" }}
              aria-hidden
            >
              <defs>
                {(["grey", "green"] as const).map((c) => (
                  <marker
                    key={c}
                    id={`seg-arrow-${c}`}
                    viewBox="0 0 10 10"
                    refX="9"
                    refY="5"
                    markerWidth="7"
                    markerHeight="7"
                    orient="auto"
                  >
                    <path d="M 0 0 L 10 5 L 0 10 z" fill={ARROW_COLOR[c]} />
                  </marker>
                ))}
              </defs>
              {ARROWS.filter((a) => a.points.length >= 2).map((a) => (
                <path
                  key={a.id}
                  d={roundedPath(a.points)}
                  fill="none"
                  stroke={ARROW_COLOR[a.color]}
                  strokeWidth={1.6}
                  opacity={0.75}
                  markerEnd={`url(#seg-arrow-${a.color})`}
                />
              ))}
              {ARROWS.filter((a) => a.label).map((a) => (
                <text
                  key={`${a.id}-label`}
                  x={a.label!.x}
                  y={a.label!.y}
                  textAnchor={a.label!.anchor ?? "middle"}
                  fontSize={9.5}
                  fontFamily="var(--font-mono)"
                  fill={ARROW_COLOR[a.color]}
                >
                  {a.label!.text}
                </text>
              ))}
            </svg>

            {/* cards */}
            <style>{FLASH_CSS}</style>
            {NODES.map((n) => (
              <NodeCard
                key={n.id}
                node={n}
                flashNonce={flashes[n.id] ?? 0}
                health={health}
                healthLoading={healthQ.isLoading}
                settings={settings}
                settingsLoading={settingsQ.isLoading}
              />
            ))}
          </div>
        </div>
      </div>
    </>
  );
}

/* ── legend ────────────────────────────────────────────────────────── */

function Legend() {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-ink-muted">
      <span className="inline-flex items-center gap-2">
        <StatusPill state="up" />
        <StatusPill state="on" />
        <StatusPill state="paused" />
      </span>
      <span className="inline-flex items-center gap-1.5 font-mono">
        <i style={{ width: 8, height: 8, borderRadius: 2, background: "rgba(34,197,94,0.9)", display: "inline-block" }} />
        green flash = doing it right now
      </span>
      <span className="font-mono">click any box → its portal section</span>
    </div>
  );
}

/* ── status pill (re-authored for health / flag states) ─────────────── */

type PillState = "up" | "down" | "on" | "paused" | "loading" | "none";

function StatusPill({ state }: { state: PillState }) {
  switch (state) {
    case "up":
      return <span className="pill-live">UP</span>;
    case "on":
      return <span className="pill-live">ON</span>;
    case "paused":
      return <span className="pill bg-warn/15 text-warn border border-warn/30">PAUSED</span>;
    case "down":
      return (
        <span className="pill" style={{ color: "var(--err-t)", borderColor: "#e8d8d2", background: "var(--err-bg)" }}>
          DOWN
        </span>
      );
    case "loading":
      return <span className="pill-disabled">…</span>;
    default:
      return null;
  }
}

function statusState(
  node: MapNode,
  health: Map<string, boolean>,
  healthLoading: boolean,
  settings: Map<string, SettingLite>,
  settingsLoading: boolean,
): PillState {
  if (node.status.kind === "health") {
    if (healthLoading) return "loading";
    const v = health.get(node.status.service);
    if (v === undefined) return "none";
    return v ? "up" : "down";
  }
  if (node.status.kind === "flag") {
    if (settingsLoading) return "loading";
    const s = settings.get(node.status.key);
    if (s === undefined) return "none";
    return Boolean(s.value) ? "on" : "paused";
  }
  return "none";
}

/* ── node card ─────────────────────────────────────────────────────── */

function NodeCard({
  node,
  flashNonce,
  health,
  healthLoading,
  settings,
  settingsLoading,
}: {
  node: MapNode;
  flashNonce: number;
  health: Map<string, boolean>;
  healthLoading: boolean;
  settings: Map<string, SettingLite>;
  settingsLoading: boolean;
}) {
  const navigate = useNavigate();
  const fam = FAM[node.fam];
  const pill = statusState(node, health, healthLoading, settings, settingsLoading);

  const primary = node.links[0];
  const goPrimary = () => {
    if (!primary) return;
    if (primary.external) window.open(ROOT + primary.to, "_blank", "noopener,noreferrer");
    else navigate(primary.to);
  };

  return (
    <div
      role="link"
      tabIndex={0}
      aria-label={`${node.title} — open ${primary?.label ?? ""}`}
      onClick={goPrimary}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          goPrimary();
        }
      }}
      className="seg-card"
      style={{
        position: "absolute",
        left: node.x,
        top: node.y,
        width: node.w,
        height: node.h,
        background: fam.tint,
        border: `1px solid var(--hairline)`,
        borderTop: `2.5px solid ${fam.border}`,
        borderRadius: 12,
        boxShadow: "var(--shadow-card)",
        padding: "9px 12px 8px",
        display: "flex",
        flexDirection: "column",
        gap: 3,
        cursor: "pointer",
        overflow: "hidden",
        justifyContent: node.vertical ? "center" : "flex-start",
        textAlign: node.vertical ? "center" : "left",
      }}
    >
      {flashNonce > 0 && <div key={flashNonce} className="seg-flash-overlay" aria-hidden />}

      <div className="flex items-start justify-between gap-2" style={{ justifyContent: node.vertical ? "center" : "space-between" }}>
        <span style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
          {node.glyph === "db" && <DbGlyph color={fam.border} />}
          <span style={{ font: "600 13px/1.2 var(--font-sans)", color: fam.text }}>
            {node.title}
            {node.sub && (
              <span style={{ display: "block", font: "400 11px/1.2 var(--font-sans)", color: fam.text, opacity: 0.75 }}>
                {node.sub}
              </span>
            )}
          </span>
        </span>
        {pill !== "none" && (
          <span style={{ flexShrink: 0 }}>
            <StatusPill state={pill} />
          </span>
        )}
      </div>

      {node.desc && (
        <p style={{ margin: 0, font: "400 10.5px/1.35 var(--font-sans)", color: "var(--muted)" }}>
          {node.desc}
        </p>
      )}

      <div
        className="flex flex-wrap items-center gap-1.5"
        style={{ marginTop: "auto", justifyContent: node.vertical ? "center" : "flex-start" }}
      >
        {node.links.map((l) =>
          l.external ? (
            <a
              key={l.to}
              href={ROOT + l.to}
              target="_blank"
              rel="noopener noreferrer"
              onClick={(e) => e.stopPropagation()}
              className="seg-chip"
            >
              {l.label}
            </a>
          ) : (
            <Link
              key={l.to}
              to={l.to}
              onClick={(e) => e.stopPropagation()}
              className="seg-chip"
            >
              {l.label}
            </Link>
          ),
        )}
      </div>

      <style>{CHIP_CSS}</style>
    </div>
  );
}

const CHIP_CSS = `
.seg-chip {
  font: 500 10.5px/1 var(--font-mono);
  color: var(--accent);
  padding: 3px 8px;
  border: 1px solid var(--accent-line);
  border-radius: 999px;
  background: var(--surface);
  white-space: nowrap;
  transition: background 0.12s;
}
.seg-chip:hover { background: var(--accent-soft); }
.seg-card:hover { box-shadow: var(--shadow-pop); transform: translateY(-1px); transition: transform 0.12s, box-shadow 0.12s; }
`;

function DbGlyph({ color }: { color: string }) {
  return (
    <svg width="20" height="22" viewBox="0 0 20 22" fill="none" stroke={color} strokeWidth="1.4" aria-hidden style={{ flexShrink: 0 }}>
      <ellipse cx="10" cy="4" rx="8" ry="3" />
      <path d="M2 4 v14 c0 1.7 3.6 3 8 3 s8 -1.3 8 -3 V4" />
      <path d="M2 11 c0 1.7 3.6 3 8 3 s8 -1.3 8 -3" />
    </svg>
  );
}
