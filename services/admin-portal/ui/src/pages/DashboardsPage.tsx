import { ROOT } from "../lib/base";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Card, ErrorBanner, PageTitle, Skeleton } from "../components/Card";
import { useToast } from "../components/Toast";
import { deleteJson, fetchJson, type ApiError } from "../lib/api";

/* GET /api/dashboards — every dashboard, any visibility; summary is derived
   server-side from the stored spec (block counts + tables queried). */
type Dashboard = {
  id: string;
  title: string;
  summary: string;
  visibility: "public" | "private";
  persistent: boolean;
  expires_at: string | null;
  created_at: string;
  updated_at: string;
  owner_email: string | null;
};

/* GET /api/dashboards/deleted — audit-derived: create_dashboard events whose
   id no longer exists. cause: "admin" (force-deleted) | "expired" (sweep). */
type DeletedDashboard = {
  id: string;
  title: string;
  created_by: string | null;
  created_at: string;
  removed_at: string | null;
  removed_by: string | null;
  cause: "admin" | "expired";
};

function fmt(ts: string | null): string {
  if (!ts) return "—";
  return new Date(ts).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

export function DashboardsPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const [tab, setTab] = useState<"active" | "deleted">("active");

  const active = useQuery<{ dashboards: Dashboard[] }, ApiError>({
    queryKey: ["dashboards"],
    queryFn: () => fetchJson<{ dashboards: Dashboard[] }>("/api/dashboards"),
  });
  const deleted = useQuery<{ deleted: DeletedDashboard[] }, ApiError>({
    queryKey: ["dashboards-deleted"],
    queryFn: () => fetchJson<{ deleted: DeletedDashboard[] }>("/api/dashboards/deleted"),
    enabled: tab === "deleted",
  });

  const forceDelete = useMutation<unknown, ApiError, { id: string; title: string }>({
    mutationFn: ({ id }) => deleteJson(`/api/dashboards/${encodeURIComponent(id)}`),
    onSuccess: (_d, { title }) => {
      qc.invalidateQueries({ queryKey: ["dashboards"] });
      qc.invalidateQueries({ queryKey: ["dashboards-deleted"] });
      toast.push({ kind: "ok", message: `dashboard "${title}" deleted` });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const activeCount = active.data?.dashboards.length;

  return (
    <>
      <PageTitle
        title="Dashboards"
        hint="Every generated dashboard — chat-created and persistent. Active rows link to the live render; the Deleted tab is reconstructed from the audit trail (rows are physically removed on delete/expiry)."
      />

      <div className="flex items-center gap-2 mb-4">
        <button
          className={tab === "active" ? "btn" : "btn-ghost"}
          onClick={() => setTab("active")}
        >
          Active{activeCount !== undefined ? ` (${activeCount})` : ""}
        </button>
        <button
          className={tab === "deleted" ? "btn" : "btn-ghost"}
          onClick={() => setTab("deleted")}
        >
          Deleted
        </button>
      </div>

      {tab === "active" && (
        <Card>
          {active.isLoading && <Skeleton className="h-24" />}
          {active.isError && (
            <ErrorBanner code={active.error.code} message={active.error.message} />
          )}
          {active.data && active.data.dashboards.length === 0 && (
            <p className="text-sm text-ink-muted p-2">
              No dashboards exist right now. Ask the bot to create one, e.g.{" "}
              <code>build me a dashboard of open pipeline by stage</code>.
            </p>
          )}
          {active.data && active.data.dashboards.length > 0 && (
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-ink-muted">
                  <th className="p-2">Dashboard</th>
                  <th className="p-2">Owner</th>
                  <th className="p-2">Visibility</th>
                  <th className="p-2">Lifetime</th>
                  <th className="p-2">Updated</th>
                  <th className="p-2" />
                </tr>
              </thead>
              <tbody>
                {active.data.dashboards.map((d) => (
                  <tr key={d.id} className="border-t border-hairline align-top">
                    <td className="p-2">
                      <a
                        href={`${ROOT}/dash/${d.id}`}
                        target="_blank"
                        rel="noreferrer"
                        className="font-medium"
                        style={{ color: "var(--accent)" }}
                        title={
                          d.visibility === "private"
                            ? "private — renders only for its owner"
                            : "open live dashboard"
                        }
                      >
                        {d.title} ↗
                      </a>
                      <div className="text-xs text-ink-muted mt-0.5">
                        {d.summary || "—"}
                      </div>
                    </td>
                    <td className="p-2 font-mono text-xs">{d.owner_email ?? "—"}</td>
                    <td className="p-2">
                      {d.visibility === "public" ? (
                        <span className="pill-live">PUBLIC</span>
                      ) : (
                        <span className="pill">PRIVATE</span>
                      )}
                    </td>
                    <td className="p-2 text-xs">
                      {d.persistent ? "persistent" : `expires ${fmt(d.expires_at)}`}
                    </td>
                    <td className="p-2 text-xs">{fmt(d.updated_at)}</td>
                    <td className="p-2 text-right">
                      <button
                        className="btn-ghost text-xs"
                        disabled={forceDelete.isPending}
                        onClick={() => {
                          if (window.confirm(`Force-delete dashboard "${d.title}"? The render link stops working immediately.`)) {
                            forceDelete.mutate({ id: d.id, title: d.title });
                          }
                        }}
                      >
                        delete
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Card>
      )}

      {tab === "deleted" && (
        <Card>
          {deleted.isLoading && <Skeleton className="h-24" />}
          {deleted.isError && (
            <ErrorBanner code={deleted.error.code} message={deleted.error.message} />
          )}
          {deleted.data && deleted.data.deleted.length === 0 && (
            <p className="text-sm text-ink-muted p-2">
              Nothing has been deleted yet (or the creations predate the audit trail).
            </p>
          )}
          {deleted.data && deleted.data.deleted.length > 0 && (
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-ink-muted">
                  <th className="p-2">Dashboard</th>
                  <th className="p-2">Created by</th>
                  <th className="p-2">Created</th>
                  <th className="p-2">Removed</th>
                  <th className="p-2">Removed at</th>
                </tr>
              </thead>
              <tbody>
                {deleted.data.deleted.map((d) => (
                  <tr key={d.id} className="border-t border-hairline align-top">
                    <td className="p-2">
                      <span className="font-medium">{d.title}</span>
                      <div className="font-mono text-xs text-ink-muted mt-0.5">{d.id}</div>
                    </td>
                    <td className="p-2 font-mono text-xs">{d.created_by ?? "—"}</td>
                    <td className="p-2 text-xs">{fmt(d.created_at)}</td>
                    <td className="p-2 text-xs">
                      {d.cause === "admin" ? (
                        <>
                          <span className="pill bg-warn/15 text-warn border border-warn/30">ADMIN</span>{" "}
                          <span className="font-mono">{d.removed_by}</span>
                        </>
                      ) : (
                        <span className="pill-disabled">EXPIRED / SWEPT</span>
                      )}
                    </td>
                    <td className="p-2 text-xs">{fmt(d.removed_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Card>
      )}
    </>
  );
}
