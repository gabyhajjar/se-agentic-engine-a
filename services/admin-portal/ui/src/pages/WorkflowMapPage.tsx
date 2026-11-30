import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ErrorBanner, PageTitle } from "../components/Card";
import { useToast } from "../components/Toast";
import { fetchJson, putJson, type ApiError } from "../lib/api";

/* ════════════════════════════════════════════════════════════════════
   Workflow Map — every automation of the platform on one diagram.

   Hand-rolled renderer (no graph library): absolutely-positioned node
   cards over ONE SVG layer that draws rounded orthogonal edges with
   arrowheads. All coordinates are deterministic and live in the
   NODES / EDGES arrays right below.
   ════════════════════════════════════════════════════════════════════ */

const CANVAS_W = 1180;
const CANVAS_H = 920;
const LANE_TOP = 116;
const LANE_H = 776; // 116 .. 892

type LaneId = "conversation" | "data" | "governance" | "serving";

const LANES: Record<
  LaneId,
  { title: string; x: number; w: number; edge: string; text: string; tint: string; line: string }
> = {
  conversation: {
    title: "Conversation",
    x: 16,
    w: 271,
    edge: "#4f7fb0",
    text: "#3f5f82",
    tint: "rgba(79,127,176,0.055)",
    line: "rgba(79,127,176,0.18)",
  },
  data: {
    title: "Data plane",
    x: 299,
    w: 271,
    edge: "#3f9096",
    text: "#2f6f74",
    tint: "rgba(63,144,150,0.055)",
    line: "rgba(63,144,150,0.18)",
  },
  governance: {
    title: "Governance",
    x: 610,
    w: 271,
    edge: "#8f78ad",
    text: "#6b5786",
    tint: "rgba(143,120,173,0.055)",
    line: "rgba(143,120,173,0.18)",
  },
  serving: {
    title: "Serving & upkeep",
    x: 893,
    w: 271,
    edge: "#ab7d6b",
    text: "#8a5c4c",
    tint: "rgba(171,125,107,0.055)",
    line: "rgba(171,125,107,0.18)",
  },
};

type NodeControl =
  | { type: "setting"; key: string; plannedHint?: string }
  | { type: "actions" } // "N enabled / M total" from GET /api/actions
  | { type: "import-maps" } // one toggle row per map from GET /api/import-maps
  | { type: "on-demand"; buttonLabel: string; to: string }
  | { type: "always-on"; note: string };

type MapNode = {
  id: string;
  kind: "workflow" | "anchor";
  lane?: LaneId;
  title: string;
  sub?: string; // anchors only
  desc?: string;
  x: number;
  y: number;
  w: number;
  h: number;
  control?: NodeControl;
  link?: { label: string; to: string };
};

const NODES: MapNode[] = [
  // ── external anchors ────────────────────────────────────────────────
  { id: "webex-in", kind: "anchor", title: "Webex Cloud", x: 30, y: 18, w: 204, h: 60 },
  {
    id: "sharepoint",
    kind: "anchor",
    title: "SharePoint workbooks",
    sub: "9 engines · 35 sheets",
    x: 664,
    y: 14,
    w: 336,
    h: 64,
  },
  {
    id: "postgres",
    kind: "anchor",
    title: "Postgres",
    sub: "app · audit · data",
    x: 325,
    y: 712,
    w: 222,
    h: 56,
  },
  {
    id: "ragaas-cloud",
    kind: "anchor",
    title: "CIRCUIT RAGaaS",
    sub: "knowledge collections",
    x: 1012,
    y: 14,
    w: 152,
    h: 64,
  },
  // ── Conversation ────────────────────────────────────────────────────
  {
    id: "chat",
    kind: "workflow",
    lane: "conversation",
    title: "Chat orchestration",
    desc: "Webex DM → LLM tool loop over the action registry; paused messages queue up",
    x: 30,
    y: 178,
    w: 234,
    h: 138,
    control: { type: "setting", key: "features.chat_enabled" },
    link: { label: "chats →", to: "/chats" },
  },
  {
    id: "actions",
    kind: "workflow",
    lane: "conversation",
    title: "Action layer",
    desc: "Executable tools exposed to the LLM, gated per prompt + per permission",
    x: 30,
    y: 364,
    w: 234,
    h: 122,
    control: { type: "actions" },
    link: { label: "per-action switches →", to: "/actions" },
  },
  // ── Data plane ──────────────────────────────────────────────────────
  {
    id: "sync",
    kind: "workflow",
    lane: "data",
    title: "Change detection & ingest",
    desc: "Polls workbook eTags, validates rows against the dictionary (quarantine), upserts data.*",
    x: 313,
    y: 160,
    w: 234,
    h: 128,
    control: { type: "setting", key: "features.sync_enabled" },
    link: { label: "tables →", to: "/tables" },
  },
  {
    id: "writeback",
    kind: "workflow",
    lane: "data",
    title: "Writeback to SharePoint",
    desc: "Chat edits re-authorized and written to the sheets; queued while paused",
    x: 313,
    y: 302,
    w: 234,
    h: 122,
    control: { type: "setting", key: "features.writeback_enabled" },
    link: { label: "queues →", to: "/queues" },
  },
  {
    id: "import",
    kind: "workflow",
    lane: "data",
    title: "SFDC import",
    desc: "Drop-folder exports mapped, validated, dry-runnable; archives to processed/",
    x: 313,
    y: 438,
    w: 234,
    h: 136,
    control: { type: "import-maps" },
    link: { label: "imports & jobs →", to: "/workflows" },
  },
  {
    id: "propagate",
    kind: "workflow",
    lane: "data",
    title: "Dropdown propagation",
    desc: "Taxonomy edits rewrite workbook _Lists dropdowns",
    x: 313,
    y: 588,
    w: 234,
    h: 104,
    control: { type: "on-demand", buttonLabel: "Run from Taxonomies →", to: "/taxonomies" },
  },
  // ── Governance ──────────────────────────────────────────────────────
  {
    id: "rules",
    kind: "workflow",
    lane: "governance",
    title: "Rules & nudges scan",
    desc: "13 declarative rules → SLA findings → governance-space post (cooldown-deduped)",
    x: 624,
    y: 160,
    w: 234,
    h: 118,
    control: { type: "setting", key: "features.nudges_enabled" },
    link: { label: "rules →", to: "/rules" },
  },
  {
    id: "dms",
    kind: "workflow",
    lane: "governance",
    title: "Owner DM fan-out",
    desc: "Each owner additionally gets a grouped DM",
    x: 624,
    y: 290,
    w: 234,
    h: 96,
    // NOTE: default is false — toggling ON must PUT {"value": true}
    // (never DELETE/reset, which would just restore the false default).
    control: { type: "setting", key: "notifications.dm_enabled" },
  },
  {
    id: "digest",
    kind: "workflow",
    lane: "governance",
    title: "Weekly digest",
    desc: "CIRCUIT-drafted weekly summary posted to the governance space",
    x: 624,
    y: 398,
    w: 234,
    h: 112,
    control: {
      type: "setting",
      key: "features.digests_enabled",
      plannedHint: "not yet wired (P8-6)",
    },
  },
  {
    id: "signals",
    kind: "workflow",
    lane: "governance",
    title: "Signals consumer",
    desc: "closed-won win-story DMs + cold-deal triage",
    x: 624,
    y: 522,
    w: 234,
    h: 100,
    control: { type: "setting", key: "features.signals_enabled" },
    link: { label: "interactions →", to: "/interactions" },
  },
  {
    id: "interactions-scanner",
    kind: "workflow",
    lane: "governance",
    title: "Interactions scanner",
    desc: "six matcher legs: annex, insight plays, gap matches, expansion radar, deal guard, booth gate",
    x: 624,
    y: 634,
    w: 234,
    h: 130,
    control: { type: "setting", key: "features.interactions_enabled" },
    link: { label: "interactions →", to: "/interactions" },
  },
  // ── Serving & upkeep ────────────────────────────────────────────────
  {
    id: "mcp",
    kind: "workflow",
    lane: "serving",
    title: "MCP read surface",
    desc: "Read-only tools for external AI clients over the same registry + authz",
    x: 907,
    y: 160,
    w: 234,
    h: 132,
    control: { type: "setting", key: "features.mcp_enabled" },
    link: { label: "tokens →", to: "/tokens" },
  },
  {
    id: "dash",
    kind: "workflow",
    lane: "serving",
    title: "Dashboard rendering",
    desc: "Stored specs re-rendered per request against the read-only role",
    x: 907,
    y: 336,
    w: 234,
    h: 112,
    control: { type: "always-on", note: "always on — read-only" },
  },
  {
    id: "sweep",
    kind: "workflow",
    lane: "serving",
    title: "Dashboard sweep",
    desc: "Hourly cleanup of expired ephemeral dashboards",
    x: 907,
    y: 492,
    w: 234,
    h: 118,
    control: { type: "setting", key: "features.dashboard_sweep_enabled" },
  },
  {
    id: "ragaas",
    kind: "workflow",
    lane: "serving",
    title: "RAGaaS knowledge publisher",
    desc: "Mirrors opted-in tables into CIRCUIT RAGaaS via queue:ragaas; pause stops publishes only, deletes always flow",
    x: 907,
    y: 624,
    w: 234,
    h: 130,
    control: { type: "setting", key: "features.ragaas_ingest_enabled" },
    link: { label: "knowledge →", to: "/knowledge" },
  },
  {
    id: "extapi",
    kind: "workflow",
    lane: "serving",
    title: "Public REST API",
    desc: "/v1 · per-key RBAC — sibling engines call in over the same registry + authz",
    x: 907,
    y: 768,
    w: 234,
    h: 112,
    control: { type: "setting", key: "features.extapi_enabled" },
    link: { label: "api keys →", to: "/api-keys" },
  },
];

type Pt = readonly [number, number];

type MapEdge = {
  id: string;
  from: string;
  to: string;
  lane: LaneId; // stroke color source
  points: Pt[]; // full orthogonal polyline incl. endpoints on card edges
  dashed?: boolean;
  label?: { text: string; x: number; y: number; anchor?: "start" | "middle" };
};

const EDGES: MapEdge[] = [
  {
    id: "webex-chat",
    from: "webex-in",
    to: "chat",
    lane: "conversation",
    points: [[132, 78], [132, 178]],
    label: { text: "DM", x: 140, y: 126, anchor: "start" },
  },
  {
    id: "chat-actions",
    from: "chat",
    to: "actions",
    lane: "conversation",
    points: [[147, 316], [147, 364]],
    label: { text: "tool calls", x: 157, y: 344, anchor: "start" },
  },
  {
    id: "actions-writeback",
    from: "actions",
    to: "writeback",
    lane: "conversation",
    points: [[264, 420], [291, 420], [291, 363], [313, 363]],
    label: { text: "queue:writeback", x: 302, y: 435 },
  },
  {
    id: "writeback-sharepoint",
    from: "writeback",
    to: "sharepoint",
    lane: "data",
    points: [[547, 332], [578, 332], [578, 46], [664, 46]],
  },
  {
    id: "sharepoint-sync",
    from: "sharepoint",
    to: "sync",
    lane: "data",
    points: [[680, 78], [680, 94], [430, 94], [430, 160]],
    label: { text: "eTag change", x: 500, y: 88 },
  },
  {
    id: "sync-postgres",
    from: "sync",
    to: "postgres",
    lane: "data",
    points: [[547, 240], [558, 240], [558, 744], [547, 744]],
    label: { text: "upsert + quarantine", x: 436, y: 706 },
  },
  {
    id: "import-sharepoint",
    from: "import",
    to: "sharepoint",
    lane: "data",
    points: [[547, 470], [588, 470], [588, 60], [664, 60]],
    label: { text: "sheet rewrite", x: 626, y: 73 },
  },
  {
    id: "sharepoint-import",
    from: "sharepoint",
    to: "import",
    lane: "data",
    dashed: true,
    points: [[740, 78], [740, 100], [598, 100], [598, 496], [547, 496]],
    label: { text: "drop folder", x: 578, y: 510 },
  },
  {
    id: "postgres-rules",
    from: "postgres",
    to: "rules",
    lane: "governance",
    points: [[547, 724], [616, 724], [616, 250], [624, 250]],
    label: { text: "SLA queries", x: 582, y: 716 },
  },
  {
    id: "rules-webex",
    from: "rules",
    to: "webex-in",
    lane: "governance",
    // routes around the top, above the lanes
    points: [[640, 160], [640, 108], [80, 108], [80, 78]],
    label: { text: "space post", x: 360, y: 102 },
  },
  {
    id: "rules-dms",
    from: "rules",
    to: "dms",
    lane: "governance",
    points: [[741, 278], [741, 290]],
  },
  {
    id: "sharepoint-signals",
    from: "sharepoint",
    to: "signals",
    lane: "governance",
    dashed: true,
    // right-of-cards corridor inside the governance lane (x 868)
    points: [[868, 78], [868, 560], [858, 560]],
    label: { text: "importer signals", x: 874, y: 462, anchor: "start" },
  },
  {
    id: "postgres-interactions",
    from: "postgres",
    to: "interactions-scanner",
    lane: "governance",
    points: [[547, 740], [624, 740]],
  },
  {
    id: "signals-webex",
    from: "signals",
    to: "webex-in",
    lane: "governance",
    // shared "DMs & posts" bus: down the inter-lane gap (x 604), across the
    // bottom margin (y 796), up the far-left margin (x 8) into Webex.
    points: [[624, 581], [604, 581], [604, 796], [8, 796], [8, 48], [30, 48]],
    label: { text: "DMs & posts", x: 306, y: 808 },
  },
  {
    id: "interactions-webex",
    from: "interactions-scanner",
    to: "webex-in",
    lane: "governance",
    // joins the signals-webex bus at (604, 690); overlap renders as one line
    points: [[624, 690], [604, 690], [604, 796], [8, 796], [8, 48], [30, 48]],
  },
  {
    id: "postgres-dash",
    from: "postgres",
    to: "dash",
    lane: "serving",
    points: [[436, 768], [436, 782], [887, 782], [887, 392], [907, 392]],
    label: { text: "app_ro", x: 700, y: 776 },
  },
  {
    id: "propagate-sharepoint",
    from: "propagate",
    to: "sharepoint",
    lane: "data",
    points: [[547, 640], [568, 640], [568, 86], [810, 86], [810, 78]],
    label: { text: "_Lists", x: 590, y: 628 },
  },
  {
    id: "postgres-mcp",
    from: "postgres",
    to: "mcp",
    lane: "serving",
    points: [[547, 756], [899, 756], [899, 226], [907, 226]],
    label: { text: "app_mcp", x: 700, y: 750 },
  },
  {
    id: "postgres-extapi",
    from: "postgres",
    to: "extapi",
    lane: "serving",
    // exits the anchor's bottom edge, runs below the existing bus lines
    points: [[500, 768], [500, 820], [907, 820]],
    label: { text: "app_api", x: 700, y: 814 },
  },
  {
    id: "ragaas-cloud-edge",
    from: "ragaas",
    to: "ragaas-cloud",
    lane: "serving",
    // right-margin corridor of the serving lane, up past the lane top
    points: [[1141, 690], [1150, 690], [1150, 100], [1088, 100], [1088, 78]],
    label: { text: "publish / delete", x: 1119, y: 95 },
  },
];

/* ── live activity: audit pulse → node flashes ─────────────────────────
   Every platform action writes audit.events in-tx; /api/audit/pulse tails
   it by id-cursor (no audit row of its own). Each matched node flashes
   green 5 times. sync_no_change is deliberately excluded: it fires every
   poll cycle and would blink the sync box nonstop while meaning "idle". */

const ACTION_NODE_ACTIONS = new Set([
  "query_table", "aggregate", "describe_table", "list_tables",
  "insert_row", "update_row", "delete_row", "bulk_insert",
  "create_dashboard", "get_dashboard", "list_dashboards", "search_knowledge",
]);

const FLASH_RULES: ReadonlyArray<{
  node: string;
  test: (service: string, action: string) => boolean;
}> = [
  { node: "chat", test: (_s, a) => a === "message_handle" },
  { node: "actions", test: (_s, a) => ACTION_NODE_ACTIONS.has(a) },
  { node: "sync", test: (_s, a) => a.startsWith("sync_") && a !== "sync_no_change" },
  { node: "writeback", test: (_s, a) => a.startsWith("writeback_") },
  { node: "import", test: (_s, a) => a.startsWith("import_") },
  { node: "propagate", test: (_s, a) => a === "taxonomy_propagate" },
  { node: "rules", test: (_s, a) => a === "nudges_sent" || a === "rules_scan_now" },
  { node: "dms", test: (_s, a) => a === "nudges_sent" },
  { node: "digest", test: (_s, a) => a === "mbr_digest" || a === "mbr_run" },
  { node: "signals", test: (_s, a) => a.startsWith("signal_") },
  { node: "interactions-scanner", test: (_s, a) => a.startsWith("interaction_") },
  { node: "mcp", test: (s, _a) => s === "mcp-gateway" },
  { node: "extapi", test: (s, _a) => s === "api-gateway" },
  { node: "ragaas", test: (_s, a) => a.startsWith("ragaas_") },
  { node: "dash", test: (_s, a) => a === "create_dashboard" || a === "get_dashboard" },
  { node: "sweep", test: (_s, a) => a === "sweep_dashboards" },
];

type PulseResponse = {
  cursor: number;
  events: { id: number; service: string; action: string; result: string }[];
};

const FLASH_CSS = `
@keyframes wfm-flash {
  0%, 100% { box-shadow: inset 0 0 0 2.5px rgba(34,197,94,0); background-color: rgba(34,197,94,0); }
  50% { box-shadow: inset 0 0 0 2.5px rgba(34,197,94,0.95); background-color: rgba(34,197,94,0.14); }
}
.wfm-flash-overlay {
  position: absolute; inset: 0; border-radius: 12px; pointer-events: none;
  animation: wfm-flash 0.36s ease-in-out 5;
}`;

/* ── geometry: rounded orthogonal path ─────────────────────────────── */

function roundedPath(pts: Pt[], r = 9): string {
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

/* ── backend contracts (subset) ────────────────────────────────────── */

type RuntimeSettingLite = { key: string; type: string; value: unknown };
type ActionLite = { name: string; enabled: boolean };
type ImportMapLite = { name: string; enabled: boolean };

type PillState = "on" | "paused" | "planned" | "ondemand" | "na" | "loading";

function StatusPill({ state }: { state: PillState }) {
  switch (state) {
    case "on":
      return <span className="pill-live">ON</span>;
    case "paused":
      return <span className="pill bg-warn/15 text-warn border border-warn/30">PAUSED</span>;
    case "planned":
      return <span className="pill-disabled">PLANNED</span>;
    case "ondemand":
      return <span className="pill">ON-DEMAND</span>;
    case "loading":
      return <span className="pill-disabled">…</span>;
    default:
      return <span className="pill-disabled">—</span>;
  }
}

function Switch({
  checked,
  disabled,
  title,
  ariaLabel,
  onChange,
}: {
  checked: boolean;
  disabled?: boolean;
  title?: string;
  ariaLabel: string;
  onChange?: (v: boolean) => void;
}) {
  return (
    <input
      type="checkbox"
      checked={checked}
      disabled={disabled}
      title={title}
      aria-label={ariaLabel}
      onChange={(e) => onChange?.(e.target.checked)}
      style={{
        accentColor: "var(--accent)",
        width: 15,
        height: 15,
        cursor: disabled ? "not-allowed" : "pointer",
        flexShrink: 0,
      }}
    />
  );
}

/* ── the page ──────────────────────────────────────────────────────── */

export function WorkflowMapPage() {
  const qc = useQueryClient();
  const toast = useToast();

  // live activity: poll the audit pulse every 2s while the page is visible;
  // first response only sets the cursor so history never flashes.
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
        for (const ev of data.events) {
          for (const rule of FLASH_RULES) {
            if (rule.test(ev.service, ev.action)) hit.add(rule.node);
          }
        }
        if (hit.size > 0) {
          setFlashes((prev) => {
            const next = { ...prev };
            for (const n of hit) next[n] = (next[n] ?? 0) + 1;
            return next;
          });
        }
      }
      return data.cursor;
    },
    refetchInterval: 2000,
    refetchIntervalInBackground: false,
    retry: false,
  });

  const settingsQ = useQuery<{ settings: RuntimeSettingLite[] }, ApiError>({
    queryKey: ["settings"],
    queryFn: () => fetchJson<{ settings: RuntimeSettingLite[] }>("/api/settings"),
  });
  const actionsQ = useQuery<{ actions: ActionLite[] }, ApiError>({
    queryKey: ["actions"],
    queryFn: () => fetchJson<{ actions: ActionLite[] }>("/api/actions"),
  });
  const importMapsQ = useQuery<{ maps: ImportMapLite[] }, ApiError>({
    queryKey: ["import-maps"],
    queryFn: () => fetchJson<{ maps: ImportMapLite[] }>("/api/import-maps"),
  });

  // bool runtime settings: always PUT an explicit value (never DELETE —
  // notifications.dm_enabled defaults to false, so a reset would turn it OFF).
  const settingToggle = useMutation<
    unknown,
    ApiError,
    { key: string; title: string; value: boolean }
  >({
    mutationFn: ({ key, value }) =>
      putJson(`/api/settings/${encodeURIComponent(key)}`, { value }),
    onSuccess: (_d, v) => {
      qc.invalidateQueries({ queryKey: ["settings"] });
      qc.invalidateQueries({ queryKey: ["runtime-settings"] }); // keep Settings page fresh too
      toast.push({
        kind: "ok",
        message: `${v.title} ${v.value ? "enabled" : "paused"} — applies live`,
      });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const importToggle = useMutation<unknown, ApiError, { name: string; enabled: boolean }>({
    mutationFn: ({ name, enabled }) =>
      putJson(`/api/import-maps/${encodeURIComponent(name)}`, { enabled }),
    onSuccess: (_d, { name, enabled }) => {
      qc.invalidateQueries({ queryKey: ["import-maps"] });
      toast.push({ kind: "ok", message: `import map ${name} ${enabled ? "enabled" : "disabled"}` });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const settingsMap = new Map<string, RuntimeSettingLite>(
    (settingsQ.data?.settings ?? []).map((s) => [s.key, s]),
  );

  return (
    <>
      <PageTitle
        title="Workflow Map"
        hint="Every automation of the platform on one diagram — its trigger path and its live kill-switch. Toggles apply immediately, no restart. Import runs and job history live in Imports & Jobs."
      />

      <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
        <Legend />
        <Link to="/workflows" className="btn-ghost text-xs">
          Imports &amp; Jobs →
        </Link>
      </div>

      {settingsQ.isError && (
        <div className="mb-4">
          <ErrorBanner
            code={settingsQ.error.code}
            message={`runtime settings unavailable — switches shown disabled (${settingsQ.error.message})`}
          />
        </div>
      )}

      <div className="card" style={{ padding: 12 }}>
        <div style={{ overflowX: "auto" }}>
          <div
            style={{ position: "relative", width: CANVAS_W, height: CANVAS_H, margin: "0 auto" }}
          >
            {/* layer 1: lane backgrounds */}
            {(Object.keys(LANES) as LaneId[]).map((id) => {
              const l = LANES[id];
              return (
                <div
                  key={id}
                  style={{
                    position: "absolute",
                    left: l.x,
                    top: LANE_TOP,
                    width: l.w,
                    height: LANE_H,
                    background: l.tint,
                    border: `1px solid ${l.line}`,
                    borderRadius: 14,
                  }}
                >
                  <div
                    style={{
                      padding: "9px 14px",
                      font: "500 10px/1 var(--font-mono)",
                      textTransform: "uppercase",
                      letterSpacing: "0.12em",
                      color: l.text,
                    }}
                  >
                    {l.title}
                  </div>
                </div>
              );
            })}

            {/* layer 2: edges */}
            <svg
              width={CANVAS_W}
              height={CANVAS_H}
              viewBox={`0 0 ${CANVAS_W} ${CANVAS_H}`}
              style={{ position: "absolute", inset: 0, pointerEvents: "none" }}
              aria-hidden
            >
              <defs>
                {(Object.keys(LANES) as LaneId[]).map((id) => (
                  <marker
                    key={id}
                    id={`wfm-arrow-${id}`}
                    viewBox="0 0 10 10"
                    refX="9"
                    refY="5"
                    markerWidth="7"
                    markerHeight="7"
                    orient="auto"
                  >
                    <path d="M 0 0 L 10 5 L 0 10 z" fill={LANES[id].edge} />
                  </marker>
                ))}
              </defs>
              {EDGES.map((e) => (
                <path
                  key={e.id}
                  d={roundedPath(e.points)}
                  fill="none"
                  stroke={LANES[e.lane].edge}
                  strokeWidth={1.6}
                  strokeDasharray={e.dashed ? "5 4" : undefined}
                  opacity={0.9}
                  markerEnd={`url(#wfm-arrow-${e.lane})`}
                />
              ))}
              {EDGES.filter((e) => e.label).map((e) => (
                <text
                  key={`${e.id}-label`}
                  x={e.label!.x}
                  y={e.label!.y}
                  textAnchor={e.label!.anchor ?? "middle"}
                  fontSize={9.5}
                  fontFamily="var(--font-mono)"
                  letterSpacing="0.02em"
                  fill={LANES[e.lane].text}
                  stroke="var(--surface)"
                  strokeWidth={3.5}
                  strokeLinejoin="round"
                  paintOrder="stroke"
                >
                  {e.label!.text}
                </text>
              ))}
            </svg>

            {/* layer 3: node cards */}
            <style>{FLASH_CSS}</style>
            {NODES.map((n) =>
              n.kind === "anchor" ? (
                <AnchorCard key={n.id} node={n} />
              ) : (
                <WorkflowCard
                  key={n.id}
                  node={n}
                  flashNonce={flashes[n.id] ?? 0}
                  settingsMap={settingsMap}
                  settingsLoading={settingsQ.isLoading}
                  settingBusy={settingToggle.isPending}
                  onToggleSetting={(key, title, value) =>
                    settingToggle.mutate({ key, title, value })
                  }
                  actions={actionsQ.data?.actions ?? null}
                  actionsLoading={actionsQ.isLoading}
                  maps={importMapsQ.data?.maps ?? null}
                  mapsLoading={importMapsQ.isLoading}
                  importBusy={importToggle.isPending}
                  onToggleMap={(name, enabled) => importToggle.mutate({ name, enabled })}
                />
              ),
            )}
          </div>
        </div>
      </div>
    </>
  );
}

/* ── legend ────────────────────────────────────────────────────────── */

function Legend() {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
      {(Object.keys(LANES) as LaneId[]).map((id) => (
        <span key={id} className="inline-flex items-center gap-1.5 text-xs text-ink-muted">
          <i
            style={{
              width: 8,
              height: 8,
              borderRadius: "50%",
              background: LANES[id].edge,
              display: "inline-block",
            }}
          />
          {LANES[id].title}
        </span>
      ))}
      <span className="inline-flex items-center gap-2">
        <StatusPill state="on" />
        <StatusPill state="paused" />
        <StatusPill state="planned" />
      </span>
      <span className="text-xs text-ink-muted font-mono">
        dashed = drop folder / importer signals
      </span>
      <span className="inline-flex items-center gap-1.5 text-xs text-ink-muted font-mono">
        <i
          style={{
            width: 8,
            height: 8,
            borderRadius: 2,
            background: "rgba(34,197,94,0.9)",
            display: "inline-block",
          }}
        />
        green flash = doing it right now
      </span>
    </div>
  );
}

/* ── node cards ────────────────────────────────────────────────────── */

function AnchorCard({ node }: { node: MapNode }) {
  return (
    <div
      style={{
        position: "absolute",
        left: node.x,
        top: node.y,
        width: node.w,
        height: node.h,
        background: "var(--surface-2)",
        border: "1.5px dashed var(--faint-2)",
        borderRadius: 12,
        padding: "8px 14px",
        display: "flex",
        flexDirection: "column",
        justifyContent: "center",
        gap: 2,
      }}
    >
      <div
        style={{
          font: "500 8.5px/1 var(--font-mono)",
          textTransform: "uppercase",
          letterSpacing: "0.14em",
          color: "var(--faint)",
        }}
      >
        external
      </div>
      <div style={{ font: "500 12.5px/1.25 var(--font-sans)", color: "var(--text-body)" }}>
        {node.title}
        {node.sub && (
          <span style={{ font: "400 10px/1 var(--font-mono)", color: "var(--muted)", marginLeft: 7 }}>
            {node.sub}
          </span>
        )}
      </div>
    </div>
  );
}

function WorkflowCard({
  node,
  flashNonce,
  settingsMap,
  settingsLoading,
  settingBusy,
  onToggleSetting,
  actions,
  actionsLoading,
  maps,
  mapsLoading,
  importBusy,
  onToggleMap,
}: {
  node: MapNode;
  flashNonce: number;
  settingsMap: Map<string, RuntimeSettingLite>;
  settingsLoading: boolean;
  settingBusy: boolean;
  onToggleSetting: (key: string, title: string, value: boolean) => void;
  actions: ActionLite[] | null;
  actionsLoading: boolean;
  maps: ImportMapLite[] | null;
  mapsLoading: boolean;
  importBusy: boolean;
  onToggleMap: (name: string, enabled: boolean) => void;
}) {
  const lane = LANES[node.lane ?? "conversation"];
  const c = node.control;

  let pill: PillState = "na";
  let controlEl: React.ReactNode = null;

  if (c?.type === "setting") {
    const s = settingsMap.get(c.key);
    const present = s !== undefined;
    const value = present && Boolean(s.value);
    pill = settingsLoading
      ? "loading"
      : c.plannedHint
      ? "planned"
      : !present
      ? "na"
      : value
      ? "on"
      : "paused";
    controlEl = (
      <span className="inline-flex items-center gap-2 min-w-0">
        <Switch
          checked={value}
          disabled={!present || settingBusy || settingsLoading}
          title={!present && !settingsLoading ? "switch not available" : c.key}
          ariaLabel={`${node.title} switch`}
          onChange={(v) => onToggleSetting(c.key, node.title, v)}
        />
        <span
          className="font-mono truncate"
          style={{ fontSize: 9, color: "var(--faint)" }}
          title={c.key}
        >
          {!present && !settingsLoading ? "switch not available" : c.key.split(".").pop()}
        </span>
      </span>
    );
  } else if (c?.type === "actions") {
    const total = actions?.length ?? 0;
    const enabled = actions?.filter((a) => a.enabled).length ?? 0;
    pill = actionsLoading || !actions ? "loading" : enabled > 0 ? "on" : "paused";
    controlEl = (
      <span className="font-mono" style={{ fontSize: 10, color: "var(--text-body)" }}>
        {actions ? `${enabled} enabled / ${total} total` : "…"}
      </span>
    );
  } else if (c?.type === "import-maps") {
    const anyEnabled = (maps ?? []).some((m) => m.enabled);
    pill = mapsLoading || !maps ? "loading" : maps.length === 0 ? "na" : anyEnabled ? "on" : "paused";
    controlEl = (
      <div style={{ maxHeight: 40, overflowY: "auto", flex: 1, minWidth: 0 }}>
        {maps && maps.length === 0 && (
          <span style={{ fontSize: 9.5, color: "var(--faint)" }}>no import maps yet</span>
        )}
        {(maps ?? []).map((m) => (
          <label
            key={m.name}
            className="flex items-center gap-2 cursor-pointer"
            style={{ padding: "1px 0" }}
          >
            <Switch
              checked={m.enabled}
              disabled={importBusy}
              ariaLabel={`import map ${m.name} switch`}
              onChange={(v) => onToggleMap(m.name, v)}
            />
            <span
              className="font-mono truncate"
              style={{ fontSize: 9.5, color: "var(--text-body)" }}
              title={m.name}
            >
              {m.name}
            </span>
          </label>
        ))}
        {!maps && mapsLoading && (
          <span style={{ fontSize: 9.5, color: "var(--faint)" }}>loading maps…</span>
        )}
      </div>
    );
  } else if (c?.type === "on-demand") {
    pill = "ondemand";
    controlEl = (
      <Link
        to={c.to}
        className="btn-ghost"
        style={{ height: 24, padding: "0 9px", fontSize: 10.5 }}
      >
        {c.buttonLabel}
      </Link>
    );
  } else if (c?.type === "always-on") {
    pill = "on";
    controlEl = (
      <span className="font-mono" style={{ fontSize: 9.5, color: "var(--muted)" }}>
        {c.note}
      </span>
    );
  }

  const title =
    c?.type === "actions" && actions ? `${node.title} (${actions.length} tools)` : node.title;

  const plannedHint = c?.type === "setting" ? c.plannedHint : undefined;

  return (
    <div
      style={{
        position: "absolute",
        left: node.x,
        top: node.y,
        width: node.w,
        height: node.h,
        background: "var(--surface)",
        border: "1px solid var(--hairline)",
        borderTop: `2px solid ${lane.edge}`,
        borderRadius: 12,
        boxShadow: "var(--shadow-card)",
        padding: "9px 12px 10px",
        display: "flex",
        flexDirection: "column",
        gap: 4,
        overflow: "hidden",
      }}
    >
      {/* key remount restarts the 5-blink animation on every new activity burst */}
      {flashNonce > 0 && <div key={flashNonce} className="wfm-flash-overlay" aria-hidden />}
      <div className="flex items-start justify-between gap-2">
        <span
          style={{
            font: "500 12.5px/1.25 var(--font-sans)",
            color: "var(--text)",
            minWidth: 0,
          }}
        >
          {title}
        </span>
        <span style={{ flexShrink: 0 }}>
          <StatusPill state={pill} />
        </span>
      </div>
      {node.desc && (
        <p
          style={{
            margin: 0,
            font: "400 10.5px/1.35 var(--font-sans)",
            color: "var(--muted)",
          }}
        >
          {node.desc}
        </p>
      )}
      {plannedHint && (
        <span
          className="font-mono"
          title={plannedHint}
          style={{ fontSize: 9, color: "var(--faint)" }}
        >
          ⚠ {plannedHint}
        </span>
      )}
      <div
        className="flex items-center justify-between gap-2"
        style={{ marginTop: "auto", minHeight: 22 }}
      >
        {controlEl}
        {node.link && (
          <Link
            to={node.link.to}
            className="font-mono"
            style={{ fontSize: 10, color: "var(--accent)", whiteSpace: "nowrap", flexShrink: 0 }}
          >
            {node.link.label}
          </Link>
        )}
      </div>
    </div>
  );
}
