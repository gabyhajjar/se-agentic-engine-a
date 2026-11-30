import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Card, ErrorBanner, PageTitle, Skeleton } from "../components/Card";
import { useToast } from "../components/Toast";
import { fetchJson, putJson, type ApiError } from "../lib/api";

// ─── contract types (/api/ragaas-flags, P8-7 R1.6) ────────────────────

type RagaasFlags = {
  table_name: string;
  opt_in: boolean;
  collection: string;
  title_template: string;
  doc_template: string;
  description_template: string;
  row_filter: Array<Record<string, unknown>>;
  accesslevel: string[];
  doctype: string;
  last_synced_at: string | null;
  updated_at: string | null;
};

export function KnowledgePage() {
  return (
    <>
      <PageTitle
        title="Knowledge Collections"
        hint="Per-table RAGaaS opt-in: what gets published to CIRCUIT retrieval, how it renders, and who may retrieve it. Publishing is gated by features.ragaas_ingest_enabled."
      />
      <FlagsCard />
    </>
  );
}

function FlagsCard() {
  const [editing, setEditing] = useState<string | null>(null);

  const list = useQuery<{ flags: RagaasFlags[] }, ApiError>({
    queryKey: ["ragaas-flags"],
    queryFn: () => fetchJson<{ flags: RagaasFlags[] }>("/api/ragaas-flags"),
  });

  return (
    <Card
      title="RAGaaS collections"
      subtitle="seeded from dictionary/ ragaas: blocks; portal-owned from then on"
    >
      {list.isLoading && <Skeleton className="h-24" />}
      {list.isError && (
        <ErrorBanner code={list.error.code} message={list.error.message} />
      )}
      {list.data && list.data.flags.length === 0 && (
        <div className="text-sm text-ink-muted">
          No collections yet — add a <code>ragaas:</code> block to a table in{" "}
          <code>dictionary/tables/</code> (see dictionary/README.md).
        </div>
      )}
      {list.data && list.data.flags.length > 0 && (
        <ul className="divide-y divide-border-subtle/40">
          {list.data.flags.map((f) =>
            editing === f.table_name ? (
              <FlagsEditRow
                key={f.table_name}
                f={f}
                onDone={() => setEditing(null)}
              />
            ) : (
              <FlagsRow
                key={f.table_name}
                f={f}
                onEdit={() => setEditing(f.table_name)}
              />
            ),
          )}
        </ul>
      )}
    </Card>
  );
}

function FlagsRow({ f, onEdit }: { f: RagaasFlags; onEdit: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();

  const toggle = useMutation<unknown, ApiError, boolean>({
    mutationFn: (opt_in) =>
      putJson(`/api/ragaas-flags/${f.table_name}`, { opt_in }),
    onSuccess: (_d, opt_in) => {
      qc.invalidateQueries({ queryKey: ["ragaas-flags"] });
      toast.push({
        kind: "ok",
        message: opt_in
          ? `${f.table_name} opted in`
          : `${f.table_name} opted out — its documents will be removed`,
      });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  return (
    <li className="py-2 flex items-start justify-between gap-2">
      <div className="min-w-0">
        <div className="flex items-center gap-2">
          <span className="font-mono text-sm">{f.table_name}</span>
          <span className="text-xs text-ink-muted">→ {f.collection}</span>
          {f.opt_in ? (
            <span className="text-xs px-1.5 rounded bg-ok/10 text-ok">on</span>
          ) : (
            <span className="text-xs px-1.5 rounded bg-border-subtle/40 text-ink-muted">
              off
            </span>
          )}
          {f.opt_in && f.last_synced_at === null && (
            <span className="text-xs px-1.5 rounded bg-warn/10 text-warn">
              re-sync required
            </span>
          )}
        </div>
        <div className="text-xs text-ink-muted mt-0.5 truncate">
          retrieve: {f.accesslevel.length ? f.accesslevel.join(", ") : "nobody (empty accesslevel)"}
          {f.row_filter.length > 0 && ` · row filter: ${JSON.stringify(f.row_filter)}`}
        </div>
      </div>
      <div className="flex items-center gap-2 shrink-0">
        <button onClick={onEdit} className="btn-ghost text-xs">
          Edit
        </button>
        <button
          onClick={() => toggle.mutate(!f.opt_in)}
          disabled={toggle.isPending}
          className="btn-ghost text-xs disabled:opacity-40"
        >
          {f.opt_in ? "Opt out" : "Opt in"}
        </button>
      </div>
    </li>
  );
}

function FlagsEditRow({ f, onDone }: { f: RagaasFlags; onDone: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [titleTemplate, setTitleTemplate] = useState(f.title_template);
  const [docTemplate, setDocTemplate] = useState(f.doc_template);
  const [accesslevel, setAccesslevel] = useState(f.accesslevel.join(", "));

  const save = useMutation<{ resync_required: boolean }, ApiError, void>({
    mutationFn: () =>
      putJson(`/api/ragaas-flags/${f.table_name}`, {
        title_template: titleTemplate,
        doc_template: docTemplate,
        accesslevel: accesslevel
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean),
      }),
    onSuccess: (d) => {
      qc.invalidateQueries({ queryKey: ["ragaas-flags"] });
      toast.push({
        kind: "ok",
        message: d.resync_required
          ? `${f.table_name} saved — re-publish required (Run backfill once R2 lands)`
          : `${f.table_name} saved`,
      });
      onDone();
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  return (
    <li className="py-3 space-y-2">
      <div className="font-mono text-sm">{f.table_name}</div>
      <input
        className="input font-mono text-xs w-full"
        placeholder="title_template — {column} placeholders; must render non-empty"
        value={titleTemplate}
        onChange={(e) => setTitleTemplate(e.target.value)}
      />
      <textarea
        className="input font-mono text-xs w-full h-28"
        placeholder="doc_template — row → markdown"
        value={docTemplate}
        onChange={(e) => setDocTemplate(e.target.value)}
      />
      <input
        className="input font-mono text-xs w-full"
        placeholder="accesslevel — comma-separated app roles allowed to retrieve"
        value={accesslevel}
        onChange={(e) => setAccesslevel(e.target.value)}
      />
      <div className="flex justify-end gap-2">
        <button onClick={onDone} className="btn-ghost text-xs">
          Cancel
        </button>
        <button
          onClick={() => save.mutate()}
          disabled={
            !titleTemplate.trim() || !docTemplate.trim() || save.isPending
          }
          className="btn-primary text-xs disabled:opacity-40"
        >
          Save
        </button>
      </div>
    </li>
  );
}
