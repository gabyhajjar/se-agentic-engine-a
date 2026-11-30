import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import {
  Card,
  ErrorBanner,
  PageTitle,
  Skeleton,
} from "../components/Card";
import { Drawer } from "../components/Drawer";
import { useToast } from "../components/Toast";
import { fetchJson, postJson, putJson, type ApiError } from "../lib/api";

// ─── contract types ───────────────────────────────────────────────────

type ImportMap = {
  name: string;
  enabled: boolean;
  spec: Record<string, unknown>;
  updated_by: string | null;
  updated_at: string | null;
};

type ImportReport = Record<string, unknown>;

type Job = {
  key: string;
  title: string;
  kind: "background" | "trigger";
  last_run: { ts: string; result: string; summary: string | null } | null;
};

type DemoPrepareReport = {
  anchor: string;
  workbooks_uploaded: string[];
  import_drop_restored: boolean;
  poll: Record<string, unknown>;
  nudge_log_truncated: boolean;
  spaces_deleted: string[];
  dashboard: { id?: string | null; url?: string | null; created?: boolean };
  warnings: string[];
  duration_ms: number;
};

export function WorkflowsPage() {
  return (
    <>
      <PageTitle
        title="Imports & Jobs"
        hint="Import maps (manual SFDC exports → live tables) and the background / runnable jobs the worker owns."
      />
      <div className="grid grid-cols-1 xl:grid-cols-2 gap-4 items-start">
        <ImportsCard />
        <JobsCard />
        <div className="xl:col-span-2">
          <DemoCard />
        </div>
      </div>
    </>
  );
}

// ─── Imports ──────────────────────────────────────────────────────────

function ImportsCard() {
  const qc = useQueryClient();
  const toast = useToast();
  const [editing, setEditing] = useState<{ name: string | null } | null>(null);
  const [report, setReport] = useState<{ map: string; dryRun: boolean; body: ImportReport } | null>(
    null,
  );

  const list = useQuery<{ maps: ImportMap[] }, ApiError>({
    queryKey: ["import-maps"],
    queryFn: () => fetchJson<{ maps: ImportMap[] }>("/api/import-maps"),
  });

  const toggle = useMutation<unknown, ApiError, { name: string; enabled: boolean }>({
    mutationFn: ({ name, enabled }) =>
      putJson(`/api/import-maps/${encodeURIComponent(name)}`, { enabled }),
    onSuccess: (_d, { name, enabled }) => {
      qc.invalidateQueries({ queryKey: ["import-maps"] });
      toast.push({ kind: "ok", message: `${name} ${enabled ? "enabled" : "disabled"}` });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const run = useMutation<ImportReport, ApiError, { name: string; dryRun: boolean }>({
    mutationFn: ({ name, dryRun }) =>
      postJson<ImportReport>(`/api/import-maps/${encodeURIComponent(name)}/run`, {
        dry_run: dryRun,
      }),
    onSuccess: (body, { name, dryRun }) => {
      setReport({ map: name, dryRun, body });
      qc.invalidateQueries({ queryKey: ["workflows"] });
      toast.push({
        kind: "ok",
        message: dryRun ? `${name} dry-run complete` : `${name} import complete`,
      });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  return (
    <Card
      title="Import maps"
      subtitle="header → column mappings for file imports"
      actions={
        <button onClick={() => setEditing({ name: null })} className="btn-primary text-xs">
          + New map
        </button>
      }
    >
      {list.isLoading && <Skeleton className="h-24" />}
      {list.isError && (
        <ErrorBanner code={list.error.code} message={list.error.message} />
      )}
      {list.data && list.data.maps.length === 0 && (
        <div className="text-sm text-ink-muted">No import maps.</div>
      )}
      {list.data && list.data.maps.length > 0 && (
        <ul className="divide-y divide-border-subtle/40">
          {list.data.maps.map((m) => (
            <li key={m.name} className="py-2">
              <div className="flex items-center justify-between gap-2">
                <div className="min-w-0">
                  <div className="font-mono text-sm text-ink-primary truncate">
                    {m.name}
                  </div>
                  <div className="text-xs text-ink-muted truncate">
                    → {String(m.spec["target_table"] ?? "?")}
                    {m.updated_by && <span> · updated by {m.updated_by}</span>}
                  </div>
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  <label
                    className="inline-flex items-center gap-1 cursor-pointer mr-1"
                    title={m.enabled ? "enabled" : "disabled"}
                  >
                    <input
                      type="checkbox"
                      checked={m.enabled}
                      disabled={toggle.isPending}
                      onChange={(e) =>
                        toggle.mutate({ name: m.name, enabled: e.target.checked })
                      }
                      style={{ accentColor: "var(--accent)", width: 15, height: 15 }}
                    />
                  </label>
                  <button
                    onClick={() => setEditing({ name: m.name })}
                    className="btn-ghost text-xs"
                  >
                    Edit
                  </button>
                  <button
                    onClick={() => run.mutate({ name: m.name, dryRun: true })}
                    disabled={run.isPending}
                    className="btn-ghost text-xs disabled:opacity-40"
                  >
                    Dry-run
                  </button>
                  <button
                    onClick={() => {
                      if (
                        window.confirm(
                          `Run import "${m.name}" for real? Rows will be written to the target table.`,
                        )
                      )
                        run.mutate({ name: m.name, dryRun: false });
                    }}
                    disabled={run.isPending || !m.enabled}
                    className="btn-primary text-xs disabled:opacity-40"
                    title={m.enabled ? undefined : "map is disabled"}
                  >
                    Run
                  </button>
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}

      <ImportMapEditor
        state={editing}
        maps={list.data?.maps ?? []}
        onClose={() => setEditing(null)}
        onSaved={() => qc.invalidateQueries({ queryKey: ["import-maps"] })}
      />

      <Drawer
        open={report !== null}
        onClose={() => setReport(null)}
        title={
          report
            ? `${report.dryRun ? "Dry-run" : "Import"} report — ${report.map}`
            : ""
        }
      >
        {report && (
          <>
            {report.dryRun && (
              <div className="text-xs text-ink-muted mb-3">
                Dry run — nothing was written.
              </div>
            )}
            <pre className="card p-3 text-xs font-mono whitespace-pre-wrap overflow-auto">
              {JSON.stringify(report.body, null, 2)}
            </pre>
          </>
        )}
      </Drawer>
    </Card>
  );
}

function ImportMapEditor({
  state,
  maps,
  onClose,
  onSaved,
}: {
  state: { name: string | null } | null;
  maps: ImportMap[];
  onClose: () => void;
  onSaved: () => void;
}) {
  const toast = useToast();
  const open = state !== null;
  const isEdit = !!state?.name;
  const existing = maps.find((m) => m.name === state?.name) ?? null;

  const [name, setName] = useState("");
  const [specText, setSpecText] = useState("{}");
  const [enabled, setEnabled] = useState(true);
  const [jsonError, setJsonError] = useState<string | null>(null);
  const [seededFor, setSeededFor] = useState<string | null>(null);

  // Seed the form when the drawer target changes (controlled useState,
  // re-seeded per open target).
  const targetKey = state ? state.name ?? "__new__" : null;
  if (open && targetKey !== seededFor) {
    setSeededFor(targetKey);
    setName(existing?.name ?? "");
    setSpecText(
      existing ? JSON.stringify(existing.spec, null, 2) : '{\n  "target_table": "",\n  "header_map": {}\n}',
    );
    setEnabled(existing?.enabled ?? true);
    setJsonError(null);
  }
  if (!open && seededFor !== null) setSeededFor(null);

  const save = useMutation<unknown, ApiError, void>({
    mutationFn: () => {
      const spec = JSON.parse(specText) as Record<string, unknown>;
      return isEdit
        ? putJson(`/api/import-maps/${encodeURIComponent(state!.name!)}`, {
            spec,
            enabled,
          })
        : postJson("/api/import-maps", { name, spec, enabled });
    },
    onSuccess: () => {
      toast.push({ kind: "ok", message: `${isEdit ? state!.name : name} saved` });
      onSaved();
      onClose();
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  function onSpecChange(text: string) {
    setSpecText(text);
    try {
      JSON.parse(text);
      setJsonError(null);
    } catch (err) {
      setJsonError(err instanceof Error ? err.message : "invalid JSON");
    }
  }

  return (
    <Drawer
      open={open}
      onClose={onClose}
      title={isEdit ? `Edit import map: ${state?.name}` : "New import map"}
    >
      <div className="space-y-4">
        {!isEdit && (
          <label className="block">
            <span className="text-xs text-ink-muted">name (slug)</span>
            <input
              className="input w-full mt-1 font-mono"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </label>
        )}
        <label className="flex items-center gap-2 text-xs cursor-pointer">
          <input
            type="checkbox"
            checked={enabled}
            onChange={(e) => setEnabled(e.target.checked)}
          />
          enabled
        </label>
        <div>
          <div className="text-xs text-ink-muted mb-1">
            spec (JSON — must contain <span className="font-mono">target_table</span>{" "}
            and <span className="font-mono">header_map</span>)
          </div>
          <textarea
            className="input w-full font-mono text-xs"
            rows={18}
            spellCheck={false}
            value={specText}
            onChange={(e) => onSpecChange(e.target.value)}
          />
          {jsonError && (
            <div className="text-xs text-danger mt-1">JSON error: {jsonError}</div>
          )}
        </div>
        <div className="flex justify-end">
          <button
            onClick={() => save.mutate()}
            disabled={save.isPending || !!jsonError || (!isEdit && !name)}
            className="btn-primary disabled:opacity-40"
          >
            {save.isPending ? "Saving…" : "Save"}
          </button>
        </div>
      </div>
    </Drawer>
  );
}

// ─── Jobs ─────────────────────────────────────────────────────────────

function JobsCard() {
  const toast = useToast();
  const jobs = useQuery<{ jobs: Job[] }, ApiError>({
    queryKey: ["workflows"],
    queryFn: () => fetchJson<{ jobs: Job[] }>("/api/workflows"),
    refetchInterval: 30_000,
  });

  const scanNow = useMutation<unknown, ApiError, void>({
    mutationFn: () => postJson("/api/rules/scan-now"),
    onSuccess: () => toast.push({ kind: "ok", message: "Rules scan triggered" }),
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });
  const reloadPrompts = useMutation<unknown, ApiError, void>({
    mutationFn: () => postJson("/api/prompts/reload"),
    onSuccess: () => toast.push({ kind: "ok", message: "Prompts reloaded" }),
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  return (
    <Card
      title="Jobs"
      subtitle="worker roles + runnable triggers"
      actions={
        <div className="flex gap-1">
          <button
            onClick={() => scanNow.mutate()}
            disabled={scanNow.isPending}
            className="btn-ghost text-xs disabled:opacity-40"
          >
            {scanNow.isPending ? "…" : "Run rules scan"}
          </button>
          <button
            onClick={() => reloadPrompts.mutate()}
            disabled={reloadPrompts.isPending}
            className="btn-ghost text-xs disabled:opacity-40"
          >
            {reloadPrompts.isPending ? "…" : "Reload prompts"}
          </button>
        </div>
      }
    >
      {jobs.isLoading && <Skeleton className="h-24" />}
      {jobs.isError && (
        <ErrorBanner code={jobs.error.code} message={jobs.error.message} />
      )}
      {jobs.data && jobs.data.jobs.length === 0 && (
        <div className="text-sm text-ink-muted">No jobs reported.</div>
      )}
      {jobs.data && jobs.data.jobs.length > 0 && (
        <ul className="divide-y divide-border-subtle/40">
          {jobs.data.jobs.map((j) => (
            <li key={j.key} className="py-2 flex items-center justify-between gap-3">
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <span className="text-sm text-ink-primary">{j.title}</span>
                  <span
                    className={`pill text-[10px] ${
                      j.kind === "background"
                        ? "bg-bg-raised text-ink-muted border border-border-subtle/60"
                        : "bg-accent/10 text-accent border border-accent/30"
                    }`}
                  >
                    {j.kind}
                  </span>
                </div>
                <div className="text-xs text-ink-muted font-mono truncate">{j.key}</div>
              </div>
              <div className="text-right shrink-0">
                <LastRunBadge lastRun={j.last_run} />
              </div>
            </li>
          ))}
        </ul>
      )}
      <div className="text-xs text-ink-muted mt-3">
        Failed runs dead-letter into the DLQ streams —{" "}
        <Link to="/queues" className="text-accent underline">
          inspect queues →
        </Link>
      </div>
    </Card>
  );
}

// ─── Demo ─────────────────────────────────────────────────────────────

function DemoCard() {
  const toast = useToast();
  const [recreateDashboard, setRecreateDashboard] = useState(false);
  const [report, setReport] = useState<DemoPrepareReport | null>(null);

  const prepare = useMutation<DemoPrepareReport, ApiError, void>({
    mutationFn: () =>
      postJson<DemoPrepareReport>("/api/demo/prepare", {
        recreate_dashboard: recreateDashboard,
      }),
    onSuccess: (body) => {
      setReport(body);
      toast.push(
        body.warnings.length > 0
          ? {
              kind: "error",
              message: `Demo prepared with ${body.warnings.length} warning(s)`,
            }
          : { kind: "ok", message: `Demo prepared — anchor ${body.anchor}` },
      );
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  return (
    <Card
      title="Daily Brief demo"
      subtitle="one-click reset: regenerate the pilot workbooks at today's clock, upload, poll, re-arm nudges, delete demo spaces, seed the dashboard"
      actions={
        <div className="flex items-center gap-3">
          <label className="inline-flex items-center gap-1.5 text-xs text-ink-muted cursor-pointer">
            <input
              type="checkbox"
              checked={recreateDashboard}
              disabled={prepare.isPending}
              onChange={(e) => setRecreateDashboard(e.target.checked)}
              style={{ accentColor: "var(--accent)", width: 15, height: 15 }}
            />
            recreate dashboard
          </label>
          <button
            onClick={() => {
              if (
                window.confirm(
                  "Prepare for the demo? This OVERWRITES the pilot workbooks on SharePoint with freshly generated data anchored to now, and deletes bot-created demo spaces. Takes a few minutes.",
                )
              )
                prepare.mutate();
            }}
            disabled={prepare.isPending}
            className="btn-primary text-xs disabled:opacity-40"
          >
            {prepare.isPending ? "Preparing…" : "Prepare for the demo"}
          </button>
        </div>
      }
    >
      {prepare.isPending && (
        <div className="flex items-center gap-3">
          <Skeleton className="h-3 w-3 rounded-full shrink-0" />
          <div className="text-sm text-ink-muted">
            Regenerating and uploading 9 workbooks, then polling — this runs for a
            few minutes. Leave this page open.
          </div>
        </div>
      )}
      {!prepare.isPending && !report && (
        <div className="text-sm text-ink-muted">
          Resets the Daily Brief story to the current wall clock. Tick “recreate
          dashboard” after a dashboard-spec change to drop and reseed it.
        </div>
      )}
      {!prepare.isPending && report && (
        <div className="space-y-3">
          {report.warnings.length > 0 && (
            <div
              role="alert"
              className="rounded-xl p-4 border border-warn/40 bg-warn/10"
            >
              <div className="font-mono text-[10px] uppercase tracking-[0.12em] text-warn">
                {report.warnings.length} warning{report.warnings.length === 1 ? "" : "s"}
              </div>
              <ul className="text-sm text-ink-primary mt-1 list-disc pl-5 space-y-0.5">
                {report.warnings.map((w, i) => (
                  <li key={i}>{w}</li>
                ))}
              </ul>
            </div>
          )}
          <dl className="grid grid-cols-2 md:grid-cols-4 gap-3">
            <div>
              <dt className="text-xs text-ink-muted">anchor</dt>
              <dd className="font-mono text-sm text-ink-primary">{report.anchor}</dd>
            </div>
            <div>
              <dt className="text-xs text-ink-muted">workbooks uploaded</dt>
              <dd className="font-mono text-sm text-ink-primary">
                {report.workbooks_uploaded.length}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-ink-muted">spaces deleted</dt>
              <dd className="font-mono text-sm text-ink-primary">
                {report.spaces_deleted.length}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-ink-muted">duration</dt>
              <dd className="font-mono text-sm text-ink-primary">
                {(report.duration_ms / 1000).toFixed(1)}s
              </dd>
            </div>
          </dl>
          <div>
            <div className="text-xs text-ink-muted">dashboard</div>
            {report.dashboard?.id ? (
              <div className="text-sm">
                <span className="font-mono text-ink-primary">{report.dashboard.id}</span>
                {report.dashboard.created && (
                  <span className="pill text-[10px] ml-2 bg-accent/10 text-accent border border-accent/30">
                    created
                  </span>
                )}
                {report.dashboard.url && (
                  <a
                    href={report.dashboard.url}
                    target="_blank"
                    rel="noreferrer"
                    className="text-accent underline ml-2 break-all"
                  >
                    open →
                  </a>
                )}
              </div>
            ) : (
              <div className="text-sm text-ink-muted">not reported</div>
            )}
          </div>
        </div>
      )}
    </Card>
  );
}

function LastRunBadge({ lastRun }: { lastRun: Job["last_run"] }) {
  if (!lastRun) return <span className="pill-disabled">never ran</span>;
  const pill =
    lastRun.result === "ok" ? (
      <span className="pill-live">ok</span>
    ) : lastRun.result === "denied" ? (
      <span className="pill bg-warn/15 text-warn border border-warn/30">denied</span>
    ) : (
      <span className="pill bg-danger/15 text-danger border border-danger/30">
        {lastRun.result}
      </span>
    );
  return (
    <div>
      <div className="flex items-center justify-end gap-2">
        {pill}
        <span className="text-xs text-ink-muted font-mono">
          {new Date(lastRun.ts).toLocaleString()}
        </span>
      </div>
      {lastRun.summary && (
        <div
          className="text-xs text-ink-muted mt-0.5 truncate max-w-[280px]"
          title={lastRun.summary}
        >
          {lastRun.summary}
        </div>
      )}
    </div>
  );
}
