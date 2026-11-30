import { type CSSProperties, useEffect, useRef, useState } from "react";
import { Link, NavLink, useLocation, useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { fetchJson, postJson } from "../lib/api";

// Per-menu accent trio → the CSS custom props the .cm-* classes read.
type Accent = { a: string; d: string; s: string };
const ACCENTS = {
  overview: { a: "var(--m-overview-a)", d: "var(--m-overview-d)", s: "var(--m-overview-s)" },
  seengine: { a: "var(--m-seengine-a)", d: "var(--m-seengine-d)", s: "var(--m-seengine-s)" },
  data: { a: "var(--m-data-a)", d: "var(--m-data-d)", s: "var(--m-data-s)" },
  identity: { a: "var(--m-identity-a)", d: "var(--m-identity-d)", s: "var(--m-identity-s)" },
  runtime: { a: "var(--m-runtime-a)", d: "var(--m-runtime-d)", s: "var(--m-runtime-s)" },
  settings: { a: "var(--m-settings-a)", d: "var(--m-settings-d)", s: "var(--m-settings-s)" },
  workflows: { a: "var(--m-workflows-a)", d: "var(--m-workflows-d)", s: "var(--m-workflows-s)" },
} satisfies Record<string, Accent>;

type AccentKey = keyof typeof ACCENTS;

type SubItem = { to: string; label: string; desc: string };
type NavEntry =
  | { kind: "single"; to: string; label: string; end?: boolean; accent: AccentKey }
  | { kind: "group"; label: string; accent: AccentKey; items: SubItem[] };

// Real routes, colored per menu. Structure and targets are unchanged from the
// prior nav — only the presentation is Cool Mist.
const NAV: NavEntry[] = [
  { kind: "single", to: "/", label: "Overview", end: true, accent: "overview" },
  { kind: "single", to: "/se-engine", label: "SE Engine", accent: "seengine" },
  {
    kind: "group",
    label: "Data",
    accent: "data",
    items: [
      { to: "/tables", label: "Tables", desc: "Registry + sync controls" },
      { to: "/database", label: "Database", desc: "Read-only Postgres browser" },
      { to: "/taxonomies", label: "Taxonomies", desc: "Vocabulary values + propagation" },
      { to: "/dictionary", label: "Keys & SLAs", desc: "Canonical keys + SLA thresholds" },
      { to: "/fabric", label: "Join Fabric", desc: "The keys that connect the ten engines" },
      { to: "/knowledge", label: "Knowledge", desc: "RAGaaS collections — opt-in, templates, access" },
      { to: "/prompts", label: "Prompts", desc: "Library viewer + reload" },
    ],
  },
  {
    kind: "group",
    label: "Actions & Workflows",
    accent: "workflows",
    items: [
      {
        to: "/interactions",
        label: "Interactions",
        desc: "The 14 cross-project interactions — described and controlled",
      },
      { to: "/actions", label: "Actions", desc: "Registry + enable toggles" },
      { to: "/rules", label: "Rules", desc: "Nudge / escalation rules" },
      { to: "/workflows", label: "Imports & Jobs", desc: "Import maps + job triggers" },
      { to: "/workflows/map", label: "Workflow Map", desc: "Every automation on one diagram" },
    ],
  },
  {
    kind: "group",
    label: "Identity",
    accent: "identity",
    items: [
      { to: "/users", label: "Users & roles", desc: "Auth + permissions" },
      { to: "/tokens", label: "API Tokens", desc: "MCP access tokens" },
      { to: "/api-keys", label: "API Keys", desc: "Cross-engine /v1 REST keys" },
    ],
  },
  {
    kind: "group",
    label: "Runtime",
    accent: "runtime",
    items: [
      { to: "/queues", label: "Queues", desc: "Streams + DLQ inspector" },
      { to: "/dashboards", label: "Dashboards", desc: "Generated dashboards — live + deleted" },
      { to: "/audit", label: "Audit", desc: "Event log search" },
      { to: "/chats", label: "Chats", desc: "Webex history viewer" },
    ],
  },
  { kind: "single", to: "/settings", label: "Settings", accent: "settings" },
];

type HealthResponse = { services: { name: string; healthy: boolean }[] };
type Me = { actor_email: string | null; build: { git_sha: string; service: string } };

function accentStyle(x: Accent): CSSProperties {
  return { "--c-a": x.a, "--c-d": x.d, "--c-s": x.s } as CSSProperties;
}

export function TopNav() {
  const health = useQuery<HealthResponse>({
    queryKey: ["health"],
    queryFn: () => fetchJson<HealthResponse>("/api/health"),
    refetchInterval: 30_000,
  });
  const me = useQuery<Me>({
    queryKey: ["me"],
    queryFn: () => fetchJson<Me>("/api/me"),
    staleTime: 60_000,
  });

  const unhealthy = health.data?.services.filter((s) => !s.healthy).length ?? 0;
  const state = !health.data ? "warn" : unhealthy === 0 ? "ok" : unhealthy < 3 ? "warn" : "err";
  const statusText = !health.data
    ? "Probing services…"
    : unhealthy === 0
    ? "All systems nominal"
    : `${unhealthy} degraded`;

  const searchRef = useRef<HTMLInputElement | null>(null);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        searchRef.current?.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  return (
    <header className="cm-nav sticky top-0" style={{ zIndex: 30 }}>
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only text-xs text-accent underline absolute left-3 top-3 z-50"
      >
        Skip to content
      </a>
      <BrandMark sha={me.data?.build.git_sha} />
      <nav className="cm-menubar" aria-label="Main">
        {NAV.map((item) =>
          item.kind === "single" ? (
            <SingleLink key={item.label} item={item} />
          ) : (
            <GroupMenu key={item.label} item={item} />
          ),
        )}
      </nav>
      <div style={{ flex: 1 }} />
      <div className="flex items-center" style={{ gap: 14 }}>
        <div className="cm-search hidden lg:flex">
          <SearchIcon />
          <input ref={searchRef} placeholder="Search…" aria-label="Search" spellCheck={false} />
          <span className="kbd">⌘K</span>
        </div>
        <span className="status-pill" data-state={state} title={statusText}>
          <i className="dot pulse-slow" />
          <span className="hidden md:inline">{statusText}</span>
        </span>
        <ActorPill email={me.data?.actor_email ?? null} />
      </div>
    </header>
  );
}

function SingleLink({ item }: { item: Extract<NavEntry, { kind: "single" }> }) {
  const loc = useLocation();
  const active = item.end ? loc.pathname === item.to : loc.pathname.startsWith(item.to);
  return (
    <div className="cm-item" style={accentStyle(ACCENTS[item.accent])}>
      <NavLink
        to={item.to}
        end={item.end}
        className="cm-trigger"
        data-active={active ? "true" : undefined}
      >
        <span className="cm-dot" />
        {item.label}
      </NavLink>
    </div>
  );
}

function GroupMenu({ item }: { item: Extract<NavEntry, { kind: "group" }> }) {
  const [open, setOpen] = useState(false);
  const loc = useLocation();
  const closeTimer = useRef<number | null>(null);
  const groupActive = item.items.some((sub) => loc.pathname.startsWith(sub.to));

  function show() {
    if (closeTimer.current) {
      window.clearTimeout(closeTimer.current);
      closeTimer.current = null;
    }
    setOpen(true);
  }
  // ~90ms grace delay so the pointer can travel diagonally into the panel.
  function scheduleHide() {
    if (closeTimer.current) window.clearTimeout(closeTimer.current);
    closeTimer.current = window.setTimeout(() => setOpen(false), 90);
  }

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  return (
    <div
      className="cm-item"
      data-open={open}
      style={accentStyle(ACCENTS[item.accent])}
      onMouseEnter={show}
      onMouseLeave={scheduleHide}
      onFocus={show}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node)) scheduleHide();
      }}
    >
      <button
        type="button"
        className="cm-trigger"
        aria-haspopup="menu"
        aria-expanded={open}
        data-active={groupActive ? "true" : undefined}
        onClick={() => setOpen(true)}
      >
        <span className="cm-dot" />
        {item.label}
        <Caret />
      </button>
      <div className="cm-menu" role="menu">
        {item.items.map((sub) => {
          const active = loc.pathname.startsWith(sub.to);
          return (
            <NavLink
              key={sub.to}
              to={sub.to}
              role="menuitem"
              className="cm-row"
              data-active={active ? "true" : undefined}
              onClick={() => setOpen(false)}
            >
              <span className="cm-dot" />
              <span>
                <span className="cm-label">{sub.label}</span>
                <span className="cm-desc" style={{ display: "block", marginTop: 1 }}>
                  {sub.desc}
                </span>
              </span>
            </NavLink>
          );
        })}
      </div>
    </div>
  );
}

function BrandMark({ sha }: { sha: string | undefined }) {
  const short = sha ? sha.slice(0, 7) : null;
  return (
    <Link to="/" className="cm-brand" aria-label="SE Agentic Engine — home">
      <div className="mark">SE</div>
      <div>
        <div className="name">Agentic Engine</div>
        <div className="env">{short ? `PROD · ${short}` : "PROD"}</div>
      </div>
    </Link>
  );
}

function ActorPill({ email }: { email: string | null }) {
  const nav = useNavigate();
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  async function onLogout() {
    setBusy(true);
    try {
      await postJson("/api/logout");
    } catch {
      /* even if the call fails, reset client state and bounce to login */
    }
    qc.clear();
    nav("/login", { replace: true });
  }
  const initials = email
    ? email
        .split("@")[0]
        .replace(/[^a-zA-Z]/g, "")
        .slice(0, 2)
        .toUpperCase() || "SE"
    : "…";
  return (
    <div className="hidden md:flex items-center gap-2">
      <span className="cm-avatar" title={email ?? undefined}>
        {initials}
      </span>
      <span className="text-[11.5px] font-mono text-ink-muted hidden xl:inline">
        {email ?? "…"}
      </span>
      <button
        type="button"
        onClick={onLogout}
        disabled={busy || !email}
        className="btn-ghost"
        title="Sign out"
        style={{ height: 30, padding: "0 11px", fontSize: 12 }}
      >
        {busy ? "…" : "Sign out"}
      </button>
    </div>
  );
}

function Caret() {
  return (
    <svg
      className="cm-caret"
      width="11"
      height="11"
      viewBox="0 0 12 12"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      aria-hidden
    >
      <path d="M2.5 4.5 L6 8 L9.5 4.5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function SearchIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 18 18" fill="none" stroke="var(--faint)" strokeWidth="1.6" aria-hidden>
      <circle cx="8" cy="8" r="5.4" />
      <line x1="12" y1="12" x2="15.6" y2="15.6" strokeLinecap="round" />
    </svg>
  );
}
