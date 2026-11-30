import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { useEffect, useMemo, useState } from "react";
import { ErrorBanner, Skeleton } from "../components/Card";
import { fetchJson, type ApiError } from "../lib/api";

type QueuesResponse = {
  queues: { name: string; length: number; groups: { name: string; pending: number }[] }[];
  dlq: { name: string; length: number }[];
};
type HealthResponse = {
  services: { name: string; healthy: boolean; extra?: Record<string, unknown> }[];
};
type AuditEvent = {
  id: number;
  ts: string;
  actor_email: string | null;
  service: string;
  action: string;
  resource: string | null;
  result: string;
};
type AuditResponse = { events: AuditEvent[]; has_more: boolean };
type ChatThread = {
  webex_thread_id: string;
  person_email: string;
  last_text: string;
  last_ts: string;
  turn_count: number;
};
type Me = { actor_email: string | null; build: { git_sha: string; service: string } };

type Snapshot = { depth: number; pending: number; dlq: number; health: number };
const MAX_SAMPLES = 48;

export function HomePage() {
  const queues = useQuery<QueuesResponse, ApiError>({
    queryKey: ["queues"],
    queryFn: () => fetchJson<QueuesResponse>("/api/queues"),
    refetchInterval: 10_000,
  });
  const health = useQuery<HealthResponse, ApiError>({
    queryKey: ["health"],
    queryFn: () => fetchJson<HealthResponse>("/api/health"),
    refetchInterval: 30_000,
  });
  const audit = useQuery<AuditResponse, ApiError>({
    queryKey: ["audit", "home"],
    queryFn: () => fetchJson<AuditResponse>(`/api/audit?from=${dayAgoIso()}&limit=10`),
    refetchInterval: 30_000,
  });
  const threads = useQuery<{ threads: ChatThread[] }, ApiError>({
    queryKey: ["threads"],
    queryFn: () => fetchJson<{ threads: ChatThread[] }>("/api/chat/threads"),
    staleTime: 60_000,
  });
  const me = useQuery<Me>({
    queryKey: ["me"],
    queryFn: () => fetchJson<Me>("/api/me"),
    staleTime: 60_000,
  });

  // ── Derived KPIs from the real data the page already loads ────────────
  const totalDepth = queues.data?.queues.reduce((a, q) => a + q.length, 0) ?? null;
  const totalPending =
    queues.data?.queues.reduce((a, q) => a + q.groups.reduce((s, g) => s + g.pending, 0), 0) ?? null;
  const totalDlq = queues.data?.dlq.reduce((a, d) => a + d.length, 0) ?? null;
  const healthyCount = health.data?.services.filter((s) => s.healthy).length ?? null;
  const totalServices = health.data?.services.length ?? null;
  const healthPct =
    healthyCount !== null && totalServices ? Math.round((healthyCount / totalServices) * 100) : null;

  // ── Rolling session history feeds the sparklines + the chart ──────────
  const [series, setSeries] = useState<Snapshot[]>([]);
  useEffect(() => {
    if (!queues.data && !health.data) return;
    setSeries((prev) => {
      const snap: Snapshot = {
        depth: totalDepth ?? 0,
        pending: totalPending ?? 0,
        dlq: totalDlq ?? 0,
        health: healthPct ?? 0,
      };
      const next = [...prev, snap];
      return next.length > MAX_SAMPLES ? next.slice(-MAX_SAMPLES) : next;
    });
    // Sample once per successful refetch of either source.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [queues.dataUpdatedAt, health.dataUpdatedAt]);

  const depthHist = useMemo(() => series.map((s) => s.depth), [series]);
  const pendingHist = useMemo(() => series.map((s) => s.pending), [series]);
  const dlqHist = useMemo(() => series.map((s) => s.dlq), [series]);
  const healthHist = useMemo(() => series.map((s) => s.health), [series]);

  const updatedAt = Math.max(queues.dataUpdatedAt || 0, health.dataUpdatedAt || 0);
  const secondsAgo = updatedAt ? Math.max(0, Math.round((Date.now() - updatedAt) / 1000)) : null;

  function refreshAll() {
    queues.refetch();
    health.refetch();
    audit.refetch();
    threads.refetch();
  }

  return (
    <>
      {/* ── Sub-header ─────────────────────────────────────────────── */}
      <div className="flex items-center gap-4" style={{ marginBottom: 20 }}>
        <div>
          <h1
            className="font-serif"
            style={{ margin: 0, fontSize: 28, fontWeight: 400, letterSpacing: "-0.01em", color: "var(--text)" }}
          >
            Overview
          </h1>
          <div className="eyebrow" style={{ marginTop: 4 }}>
            SE-ENGINE / PROD / {me.data?.actor_email?.split("@")[0]?.toUpperCase() ?? "ADMIN"}
          </div>
        </div>
        <div style={{ flex: 1 }} />
        <span className="font-mono" style={{ fontSize: 11, color: "var(--faint)" }}>
          {secondsAgo === null ? "syncing…" : `Updated ${secondsAgo}s ago`}
        </span>
        <button className="btn-primary" onClick={refreshAll} style={{ gap: 7 }}>
          <RefreshIcon />
          Refresh
        </button>
      </div>

      {/* ── KPI row ────────────────────────────────────────────────── */}
      <div className="grid" style={{ gridTemplateColumns: "repeat(4, 1fr)", gap: 18, marginBottom: 20 }}>
        <KpiTile
          label="Stream depth"
          value={totalDepth?.toLocaleString() ?? "—"}
          delta={deltaOf(depthHist)}
          positiveIsGood={false}
          values={depthHist}
          delay={0}
        />
        <KpiTile
          label="Services healthy"
          value={
            healthyCount !== null && totalServices !== null ? `${healthyCount}/${totalServices}` : "—"
          }
          delta={deltaOf(healthHist)}
          positiveIsGood
          values={healthHist}
          delay={0.06}
        />
        <KpiTile
          label="PEL pending"
          value={totalPending?.toLocaleString() ?? "—"}
          delta={deltaOf(pendingHist)}
          positiveIsGood={false}
          values={pendingHist}
          delay={0.12}
        />
        <KpiTile
          label="DLQ depth"
          value={totalDlq?.toLocaleString() ?? "—"}
          delta={deltaOf(dlqHist)}
          positiveIsGood={false}
          values={dlqHist}
          delay={0.18}
        />
      </div>

      {/* ── Chart card ─────────────────────────────────────────────── */}
      <div style={{ marginBottom: 20 }}>
        {queues.isError ? (
          <ErrorBanner code={queues.error.code} message={queues.error.message} />
        ) : (
          <ChartCard values={depthHist} loading={queues.isLoading && series.length === 0} />
        )}
      </div>

      {/* ── Bottom row: recent activity + service health ───────────── */}
      <div className="flex flex-col lg:flex-row" style={{ gap: 18 }}>
        <RecentActivity
          events={audit.data?.events ?? null}
          loading={audit.isLoading}
          error={audit.error}
        />
        <ServiceHealth
          services={health.data?.services ?? null}
          loading={health.isLoading}
          threadCount={threads.data?.threads.length ?? null}
        />
      </div>
    </>
  );
}

// ─── KPI tile ─────────────────────────────────────────────────────────

function KpiTile({
  label,
  value,
  delta,
  positiveIsGood,
  values,
  delay,
}: {
  label: string;
  value: string;
  delta: number | null;
  positiveIsGood: boolean;
  values: number[];
  delay: number;
}) {
  const good = delta === null ? true : positiveIsGood ? delta >= 0 : delta <= 0;
  const deltaColor =
    delta === null || delta === 0 ? "var(--muted)" : good ? "var(--ok-t)" : "var(--err-t)";
  const deltaText =
    delta === null ? "" : delta === 0 ? "steady" : `${delta > 0 ? "+" : ""}${delta.toLocaleString()}`;
  return (
    <div className="card float-up" style={{ padding: "17px 20px", animationDelay: `${delay}s` }}>
      <div className="flex items-center justify-between" style={{ gap: 8 }}>
        <span
          style={{
            font: "500 10px/1 var(--font-mono)",
            letterSpacing: "0.13em",
            textTransform: "uppercase",
            color: "var(--faint)",
          }}
        >
          {label}
        </span>
        <Spark values={values} />
      </div>
      <div className="flex items-baseline gap-2" style={{ marginTop: 12 }}>
        <span style={{ font: "400 32px/1 var(--font-serif)", color: "var(--text)" }}>{value}</span>
        {deltaText && (
          <span style={{ font: "500 11.5px/1 var(--font-sans)", color: deltaColor }}>{deltaText}</span>
        )}
      </div>
    </div>
  );
}

function Spark({ values }: { values: number[] }) {
  const pts = useMemo(() => sparkPoints(values, 60, 22), [values]);
  return (
    <svg width="60" height="22" viewBox="0 0 60 22" fill="none" aria-hidden style={{ color: "#9fb8c8", flexShrink: 0 }}>
      <polyline
        points={pts}
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

// ─── Chart card ───────────────────────────────────────────────────────

function ChartCard({ values, loading }: { values: number[]; loading: boolean }) {
  const max = values.length ? Math.max(...values) : 0;
  const dmax = Math.max(1, Math.ceil(max * 1.15));
  const path = useMemo(() => smoothPath(values, 1080, 240, 20, 24, dmax), [values, dmax]);

  return (
    <div className="card" style={{ padding: "22px 24px 16px" }}>
      <div className="flex items-end justify-between" style={{ marginBottom: 14, gap: 12 }}>
        <div>
          <div style={{ font: "400 19px/1.1 var(--font-serif)", color: "var(--text)" }}>Stream depth</div>
          <div className="eyebrow" style={{ marginTop: 4 }}>total xlen sampled this session</div>
        </div>
        <span className="pill-pending">
          <i className="dot-running" style={{ width: 6, height: 6, borderRadius: "50%", background: "var(--run-dot)", marginRight: 6, display: "inline-block" }} />
          live
        </span>
      </div>
      {loading ? (
        <Skeleton className="h-[210px]" />
      ) : (
        <div className="flex" style={{ gap: 12 }}>
          <div
            style={{
              display: "flex",
              flexDirection: "column",
              justifyContent: "space-between",
              height: 210,
              padding: "14px 0 22px",
              width: 40,
              textAlign: "right",
              font: "400 10px/1 var(--font-mono)",
              color: "var(--faint-2)",
              flexShrink: 0,
            }}
          >
            <span>{fmtCompact(dmax)}</span>
            <span>{fmtCompact(Math.round(dmax / 2))}</span>
            <span>0</span>
          </div>
          <div style={{ flex: 1, minWidth: 0 }}>
            <svg
              width="100%"
              height="210"
              viewBox="0 0 1080 240"
              preserveAspectRatio="none"
              style={{ display: "block", overflow: "visible" }}
              aria-hidden
            >
              <defs>
                <linearGradient id="cm-area" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0" stopColor="#9fb8c8" stopOpacity="0.34" />
                  <stop offset="1" stopColor="#9fb8c8" stopOpacity="0" />
                </linearGradient>
              </defs>
              <line x1="0" y1="20" x2="1080" y2="20" stroke="#eef3f6" strokeWidth="1" />
              <line x1="0" y1="118" x2="1080" y2="118" stroke="#eef3f6" strokeWidth="1" />
              <line x1="0" y1="216" x2="1080" y2="216" stroke="#e0e9ee" strokeWidth="1" />
              {path.area && <path d={path.area} fill="url(#cm-area)" />}
              {path.line && (
                <path
                  d={path.line}
                  fill="none"
                  stroke="#5c7b8e"
                  strokeWidth="2.2"
                  strokeLinejoin="round"
                  strokeLinecap="round"
                  vectorEffect="non-scaling-stroke"
                />
              )}
            </svg>
            <div
              className="flex justify-between"
              style={{ paddingTop: 8, font: "400 10px/1 var(--font-mono)", color: "var(--faint-2)" }}
            >
              <span>{values.length > 1 ? "earlier" : "start"}</span>
              <span>now</span>
            </div>
          </div>
        </div>
      )}
      {!loading && values.length < 2 && (
        <div className="text-xs text-ink-muted" style={{ marginTop: 8 }}>
          Building history — the curve fills in as queues are polled (~10s cadence).
        </div>
      )}
    </div>
  );
}

// ─── Bottom row panels ────────────────────────────────────────────────

function RecentActivity({
  events,
  loading,
  error,
}: {
  events: AuditEvent[] | null;
  loading: boolean;
  error: ApiError | null;
}) {
  return (
    <div className="card" style={{ flex: 1.7, minWidth: 0, padding: "18px 22px" }}>
      <div className="flex items-center justify-between" style={{ marginBottom: 10, gap: 12 }}>
        <span style={{ font: "400 18px/1.1 var(--font-serif)", color: "var(--text)" }}>Recent activity</span>
        <Link to="/audit" className="font-mono" style={{ fontSize: 11.5, color: "var(--muted)" }}>
          View all →
        </Link>
      </div>
      {loading && <Skeleton className="h-24" />}
      {error && <ErrorBanner code={error.code} message={error.message} />}
      {events && events.length === 0 && (
        <div className="text-sm text-ink-muted" style={{ padding: "8px 0" }}>
          No events in the last 24h.
        </div>
      )}
      {events && events.length > 0 && (
        <ul>
          {events.slice(0, 7).map((e, i) => (
            <li
              key={e.id}
              className="grid items-center"
              style={{
                gridTemplateColumns: "72px 1fr auto",
                gap: 12,
                padding: "9px 0",
                borderTop: i === 0 ? "none" : "1px solid var(--hairline-soft)",
              }}
            >
              <span className="font-mono" style={{ fontSize: 11, color: "var(--faint)" }}>
                {formatShortTime(e.ts)}
              </span>
              <span className="truncate" style={{ fontSize: 12.5, color: "var(--text-body)" }}>
                <span style={{ color: "var(--accent)" }}>{e.action}</span>
                <span style={{ color: "var(--muted)" }}>
                  {" "}· {e.service} · {e.actor_email ?? "system"}
                  {e.resource ? ` · ${e.resource}` : ""}
                </span>
              </span>
              <ResultPill result={e.result} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function ServiceHealth({
  services,
  loading,
  threadCount,
}: {
  services: { name: string; healthy: boolean }[] | null;
  loading: boolean;
  threadCount: number | null;
}) {
  return (
    <div className="card" style={{ flex: 1, minWidth: 0, padding: "18px 22px" }}>
      <div className="flex items-baseline justify-between" style={{ marginBottom: 14, gap: 12 }}>
        <span style={{ font: "400 18px/1.1 var(--font-serif)", color: "var(--text)" }}>Service health</span>
        {threadCount !== null && (
          <span className="font-mono" style={{ fontSize: 11, color: "var(--faint)" }}>
            {threadCount} thread{threadCount === 1 ? "" : "s"} · 24h
          </span>
        )}
      </div>
      {loading && <Skeleton className="h-24" />}
      {services && services.length === 0 && (
        <div className="text-sm text-ink-muted">No services reporting.</div>
      )}
      {services && services.length > 0 && (
        <div className="flex flex-col" style={{ gap: 13 }}>
          {services.map((s) => (
            <div key={s.name} className="flex flex-col" style={{ gap: 7 }}>
              <div className="flex items-center justify-between">
                <span style={{ font: "500 13px/1 var(--font-sans)", color: "var(--text-body)" }}>{s.name}</span>
                <span
                  className="font-mono"
                  style={{ fontSize: 10.5, color: s.healthy ? "var(--faint)" : "var(--err-t)" }}
                >
                  {s.healthy ? "healthy" : "down"}
                </span>
              </div>
              <div className="bar">
                <i
                  style={{
                    width: s.healthy ? "100%" : "38%",
                    background: s.healthy
                      ? "linear-gradient(90deg, #9fb8c8, #6b8a9e)"
                      : "linear-gradient(90deg, #c59a8d, #ab766a)",
                  }}
                />
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function ResultPill({ result }: { result: string }) {
  if (result === "ok") return <span className="pill-live">ok</span>;
  if (result === "denied") return <span className="pill-pending">denied</span>;
  return (
    <span className="pill" style={{ color: "var(--err-t)", borderColor: "#e8d8d2", background: "var(--err-bg)" }}>
      {result}
    </span>
  );
}

function RefreshIcon() {
  return (
    <svg width="13" height="13" viewBox="0 0 14 14" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden>
      <path d="M12 7a5 5 0 1 1-1.5-3.6" strokeLinecap="round" />
      <path d="M12 2.2 V4.4 H9.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

// ─── helpers ──────────────────────────────────────────────────────────

function deltaOf(values: number[]): number | null {
  if (values.length < 2) return null;
  return values[values.length - 1] - values[values.length - 2];
}

function sparkPoints(values: number[], w: number, h: number): string {
  if (values.length === 0) return `0,${h / 2} ${w},${h / 2}`;
  const max = Math.max(...values);
  const min = Math.min(...values);
  const span = Math.max(1, max - min);
  const n = values.length;
  const step = n > 1 ? w / (n - 1) : w;
  return values
    .map((v, i) => {
      const x = i * step;
      const y = 3 + (1 - (v - min) / span) * (h - 6);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
}

// Catmull-Rom → cubic-bézier smoothing (ported from the Cool Mist reference).
function smoothPath(
  vals: number[],
  w: number,
  h: number,
  pt: number,
  pb: number,
  dmax: number,
): { line: string; area: string } {
  const n = vals.length;
  if (n === 0) return { line: "", area: "" };
  const xs = (i: number) => 4 + (w - 8) * (n > 1 ? i / (n - 1) : 0);
  const ys = (v: number) => h - pb - (h - pt - pb) * (Math.min(v, dmax) / dmax);
  const p = vals.map((v, i) => [xs(i), ys(v)] as const);
  if (n === 1) {
    const y = p[0][1].toFixed(1);
    return { line: `M0,${y} L${w},${y}`, area: `M0,${y} L${w},${y} L${w},${h - pb} L0,${h - pb} Z` };
  }
  let d = `M${p[0][0].toFixed(1)},${p[0][1].toFixed(1)}`;
  for (let i = 0; i < p.length - 1; i++) {
    const a = p[i - 1] || p[i];
    const b = p[i];
    const c = p[i + 1];
    const e = p[i + 2] || c;
    d +=
      ` C${(b[0] + (c[0] - a[0]) / 6).toFixed(1)},${(b[1] + (c[1] - a[1]) / 6).toFixed(1)}` +
      ` ${(c[0] - (e[0] - b[0]) / 6).toFixed(1)},${(c[1] - (e[1] - b[1]) / 6).toFixed(1)}` +
      ` ${c[0].toFixed(1)},${c[1].toFixed(1)}`;
  }
  const area = `${d} L${xs(n - 1).toFixed(1)},${h - pb} L${xs(0).toFixed(1)},${h - pb} Z`;
  return { line: d, area };
}

function fmtCompact(n: number): string {
  if (n >= 1000) return `${(n / 1000).toFixed(n >= 10000 ? 0 : 1)}k`;
  return String(n);
}

function dayAgoIso(): string {
  return new Date(Date.now() - 24 * 3600_000).toISOString();
}

function formatShortTime(iso: string): string {
  const d = new Date(iso);
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${hh}:${mm}`;
}
