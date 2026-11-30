import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  Card,
  ErrorBanner,
  PageTitle,
  Skeleton,
} from "../components/Card";
import { useToast } from "../components/Toast";
import { fetchJson, putJson, type ApiError } from "../lib/api";

type ActionInfo = {
  name: string;
  description: string;
  verb: string;
  permission_template: string;
  side_effects: string[] | null;
  enabled: boolean;
  input_schema: Record<string, unknown> | null;
};

export function ActionsPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const [expanded, setExpanded] = useState<string | null>(null);

  const list = useQuery<{ actions: ActionInfo[] }, ApiError>({
    queryKey: ["actions"],
    queryFn: () => fetchJson<{ actions: ActionInfo[] }>("/api/actions"),
  });

  const toggle = useMutation<unknown, ApiError, { name: string; enabled: boolean }>({
    mutationFn: ({ name, enabled }) =>
      putJson(`/api/actions/${encodeURIComponent(name)}`, { enabled }),
    onSuccess: (_d, { name, enabled }) => {
      qc.invalidateQueries({ queryKey: ["actions"] });
      toast.push({
        kind: "ok",
        message: `${name} ${enabled ? "enabled" : "disabled"} — applies live`,
      });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  return (
    <>
      <PageTitle
        title="Actions"
        hint="Executable capabilities exposed to the LLM. Disabling an action removes it from every prompt's tool list at the next turn — no restart."
      />

      {list.isLoading && (
        <Card>
          <Skeleton className="h-8 mb-2" />
          <Skeleton className="h-8 mb-2" />
          <Skeleton className="h-8" />
        </Card>
      )}
      {list.isError && (
        <ErrorBanner code={list.error.code} message={list.error.message} />
      )}
      {list.data && list.data.actions.length === 0 && (
        <Card>
          <div className="text-sm text-ink-muted">No actions registered.</div>
        </Card>
      )}
      {list.data && list.data.actions.length > 0 && (
        <Card>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-xs uppercase tracking-wider text-ink-muted">
                  <th className="text-left py-2 pr-4">Name</th>
                  <th className="text-left py-2 pr-4">Verb</th>
                  <th className="text-left py-2 pr-4">Description</th>
                  <th className="text-left py-2 pr-4">Side effects</th>
                  <th className="text-right py-2">Enabled</th>
                </tr>
              </thead>
              <tbody>
                {list.data.actions.map((a) => (
                  <ActionRow
                    key={a.name}
                    action={a}
                    expanded={expanded === a.name}
                    onToggleExpand={() =>
                      setExpanded(expanded === a.name ? null : a.name)
                    }
                    onSetEnabled={(enabled) =>
                      toggle.mutate({ name: a.name, enabled })
                    }
                    busy={toggle.isPending}
                  />
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </>
  );
}

function ActionRow({
  action,
  expanded,
  onToggleExpand,
  onSetEnabled,
  busy,
}: {
  action: ActionInfo;
  expanded: boolean;
  onToggleExpand: () => void;
  onSetEnabled: (enabled: boolean) => void;
  busy: boolean;
}) {
  return (
    <>
      <tr
        onClick={onToggleExpand}
        className="border-t border-border-subtle/40 cursor-pointer hover:bg-bg-raised/40"
      >
        <td className="py-2 pr-4 font-mono">
          <span className="text-ink-muted mr-1">{expanded ? "▾" : "▸"}</span>
          {action.name}
        </td>
        <td className="py-2 pr-4">
          <span className="pill-accent">{action.verb}</span>
        </td>
        <td className="py-2 pr-4 text-ink-secondary">
          <div className="truncate max-w-[360px]" title={action.description}>
            {action.description}
          </div>
        </td>
        <td className="py-2 pr-4">
          <div className="flex flex-wrap gap-1">
            {(action.side_effects ?? []).length === 0 && (
              <span className="text-xs text-ink-muted">none</span>
            )}
            {(action.side_effects ?? []).map((s) => (
              <span
                key={s}
                className="pill bg-warn/10 text-warn border border-warn/30 text-[10px]"
              >
                {s}
              </span>
            ))}
          </div>
        </td>
        <td
          className="py-2 text-right"
          onClick={(e) => e.stopPropagation()}
        >
          <label className="inline-flex items-center gap-2 cursor-pointer">
            <span
              className={
                action.enabled ? "pill-live" : "pill-disabled"
              }
            >
              {action.enabled ? "enabled" : "disabled"}
            </span>
            <input
              type="checkbox"
              checked={action.enabled}
              disabled={busy}
              onChange={(e) => onSetEnabled(e.target.checked)}
              style={{ accentColor: "var(--accent)", width: 16, height: 16 }}
            />
          </label>
        </td>
      </tr>
      {expanded && (
        <tr>
          <td colSpan={5} className="bg-bg-raised/30 p-3">
            <div className="text-xs text-ink-muted mb-1">description:</div>
            <p className="text-xs text-ink-secondary mb-3 whitespace-pre-wrap max-w-[80ch]">
              {action.description}
            </p>
            <div className="text-xs text-ink-muted mb-1">
              permission_template:{" "}
              <span className="font-mono text-ink-secondary">
                {action.permission_template}
              </span>
            </div>
            <div className="text-xs text-ink-muted mb-1">input_schema:</div>
            <pre className="text-xs font-mono whitespace-pre-wrap text-ink-secondary overflow-x-auto">
              {JSON.stringify(action.input_schema, null, 2)}
            </pre>
          </td>
        </tr>
      )}
    </>
  );
}
