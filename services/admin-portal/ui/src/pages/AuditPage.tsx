import { BASE } from "../lib/base";
import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import {
  Card,
  ErrorBanner,
  PageTitle,
  Skeleton,
} from "../components/Card";
import { fetchJson, type ApiError } from "../lib/api";

type AuditEvent = {
  id: number;
  ts: string;
  request_id: string;
  actor_email: string | null;
  service: string;
  action: string;
  resource: string | null;
  result: "ok" | "denied" | "error";
  payload: Record<string, unknown> | null;
  error: string | null;
};

type AuditResponse = {
  events: AuditEvent[];
  oldest_id: number | null;
  has_more: boolean;
};

const SERVICES = [
  "",
  "worker",
  "admin-portal",
  "adapter",
  "dashboard",
  "mcp-gateway",
];

export function AuditPage() {
  const [filters, setFilters] = useState({
    actor_email: "",
    service: "",
    action: "",
    result: "",
    resource: "",
  });
  const [expanded, setExpanded] = useState<number | null>(null);

  const qs = useMemo(() => {
    const params = new URLSearchParams();
    if (filters.actor_email) params.set("actor_email", filters.actor_email);
    if (filters.service) params.set("service", filters.service);
    if (filters.action) params.set("action", filters.action);
    if (filters.result) params.set("result", filters.result);
    if (filters.resource) params.set("resource", filters.resource);
    params.set("limit", "200");
    return params.toString();
  }, [filters]);

  const data = useQuery<AuditResponse, ApiError>({
    queryKey: ["audit", qs],
    queryFn: () => fetchJson<AuditResponse>(`/api/audit?${qs}`),
  });

  const csvHref = `${BASE}/api/audit.csv?${qs}`;

  function setF(key: keyof typeof filters, value: string) {
    setFilters((prev) => ({ ...prev, [key]: value }));
  }

  return (
    <>
      <PageTitle title="Audit" hint="Filterable audit log." />

      <Card title="Filters">
        <div className="grid grid-cols-1 md:grid-cols-5 gap-2">
          <input
            className="input"
            placeholder="actor email…"
            value={filters.actor_email}
            onChange={(e) => setF("actor_email", e.target.value)}
          />
          <select
            className="input"
            value={filters.service}
            onChange={(e) => setF("service", e.target.value)}
          >
            {SERVICES.map((s) => (
              <option key={s} value={s}>
                {s || "all services"}
              </option>
            ))}
          </select>
          <input
            className="input"
            placeholder="action…"
            value={filters.action}
            onChange={(e) => setF("action", e.target.value)}
          />
          <select
            className="input"
            value={filters.result}
            onChange={(e) => setF("result", e.target.value)}
          >
            <option value="">any result</option>
            <option value="ok">ok</option>
            <option value="denied">denied</option>
            <option value="error">error</option>
          </select>
          <input
            className="input"
            placeholder="resource…"
            value={filters.resource}
            onChange={(e) => setF("resource", e.target.value)}
          />
        </div>
        <div className="flex justify-end mt-3">
          <a href={csvHref} className="btn-ghost text-xs">
            Export CSV
          </a>
        </div>
      </Card>

      <div className="mt-4">
        {data.isLoading && <Skeleton className="h-24" />}
        {data.isError && (
          <ErrorBanner code={data.error.code} message={data.error.message} />
        )}
        {data.data && data.data.events.length === 0 && (
          <Card>
            <div className="text-sm text-ink-muted">No matching events.</div>
          </Card>
        )}
        {data.data && data.data.events.length > 0 && (
          <Card>
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead className="text-ink-muted">
                  <tr>
                    <th className="text-left py-2 pr-3">ts</th>
                    <th className="text-left py-2 pr-3">service</th>
                    <th className="text-left py-2 pr-3">action</th>
                    <th className="text-left py-2 pr-3">actor</th>
                    <th className="text-left py-2 pr-3">resource</th>
                    <th className="text-left py-2 pr-3">result</th>
                  </tr>
                </thead>
                <tbody>
                  {data.data.events.map((e) => (
                    <>
                      <tr
                        key={e.id}
                        onClick={() =>
                          setExpanded(expanded === e.id ? null : e.id)
                        }
                        className="border-t border-border-subtle/40 cursor-pointer hover:bg-bg-raised/40"
                      >
                        <td className="py-2 pr-3 text-ink-muted font-mono">
                          {new Date(e.ts).toLocaleString()}
                        </td>
                        <td className="py-2 pr-3 font-mono">{e.service}</td>
                        <td className="py-2 pr-3 text-accent">{e.action}</td>
                        <td className="py-2 pr-3 font-mono">
                          {e.actor_email ?? "—"}
                        </td>
                        <td className="py-2 pr-3 font-mono truncate max-w-[200px]">
                          {e.resource ?? "—"}
                        </td>
                        <td className="py-2 pr-3">
                          <ResultPill result={e.result} />
                        </td>
                      </tr>
                      {expanded === e.id && (
                        <tr key={`${e.id}-detail`}>
                          <td colSpan={6} className="bg-bg-raised/30 p-3">
                            <div className="text-xs text-ink-muted mb-1">
                              request_id:{" "}
                              <span className="font-mono text-ink-secondary">
                                {e.request_id}
                              </span>
                            </div>
                            {e.error && (
                              <div className="text-xs text-danger mb-2">
                                error: {e.error}
                              </div>
                            )}
                            <pre className="text-xs font-mono whitespace-pre-wrap text-ink-secondary">
                              {JSON.stringify(e.payload, null, 2)}
                            </pre>
                          </td>
                        </tr>
                      )}
                    </>
                  ))}
                </tbody>
              </table>
            </div>
            {data.data.has_more && (
              <div className="text-xs text-ink-muted mt-3 text-center">
                Showing 200 most-recent. Tighten filters to narrow.
              </div>
            )}
          </Card>
        )}
      </div>
    </>
  );
}

function ResultPill({ result }: { result: string }) {
  if (result === "ok") return <span className="pill-live">ok</span>;
  if (result === "denied")
    return (
      <span className="pill bg-warn/15 text-warn border border-warn/30">
        denied
      </span>
    );
  return (
    <span className="pill bg-danger/15 text-danger border border-danger/30">
      {result}
    </span>
  );
}
