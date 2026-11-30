import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  Card,
  ErrorBanner,
  PageTitle,
  Skeleton,
} from "../components/Card";
import { Drawer } from "../components/Drawer";
import { useToast } from "../components/Toast";
import { fetchJson, postJson, type ApiError } from "../lib/api";

type QueueGroup = { name: string; pending: number };
type QueueRow = { name: string; length: number; groups: QueueGroup[] };
type DLQRow = { name: string; length: number };
type QueuesResponse = { queues: QueueRow[]; dlq: DLQRow[] };

type DLQEntry = { id: string; fields: Record<string, string> };

export function QueuesPage() {
  const data = useQuery<QueuesResponse, ApiError>({
    queryKey: ["queues"],
    queryFn: () => fetchJson<QueuesResponse>("/api/queues"),
    refetchInterval: 5_000,
  });

  const [inspecting, setInspecting] = useState<string | null>(null);

  return (
    <>
      <PageTitle title="Queues" hint="Stream depths + DLQ inspector." />
      {data.isLoading && <Skeleton className="h-24" />}
      {data.isError && (
        <ErrorBanner code={data.error.code} message={data.error.message} />
      )}
      {data.data && (
        <>
          <div className="text-xs uppercase tracking-widest text-ink-muted mb-2">
            Streams
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4 mb-6">
            {data.data.queues.map((q) => (
              <Card key={q.name} title={q.name}>
                <div className="text-3xl font-mono text-accent">
                  {q.length.toLocaleString()}
                </div>
                <div className="text-xs text-ink-muted mt-2">
                  {q.groups.length === 0 && "no consumers"}
                  {q.groups.map((g) => (
                    <div key={g.name}>
                      {g.name}:{" "}
                      <span className={g.pending > 0 ? "text-warn" : ""}>
                        {g.pending} pending
                      </span>
                    </div>
                  ))}
                </div>
              </Card>
            ))}
          </div>

          <div className="text-xs uppercase tracking-widest text-ink-muted mb-2">
            Dead-letter queues
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
            {data.data.dlq.map((d) => (
              <Card key={d.name} title={d.name}>
                <div
                  className={`text-3xl font-mono ${
                    d.length > 0 ? "text-danger" : "text-accent"
                  }`}
                >
                  {d.length.toLocaleString()}
                </div>
                {d.length > 0 && (
                  <button
                    className="btn-ghost text-xs mt-2"
                    onClick={() => setInspecting(d.name)}
                  >
                    Inspect →
                  </button>
                )}
              </Card>
            ))}
          </div>
        </>
      )}

      <DLQInspector
        stream={inspecting}
        onClose={() => setInspecting(null)}
      />
    </>
  );
}

function DLQInspector({
  stream,
  onClose,
}: {
  stream: string | null;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const entries = useQuery<{ stream: string; entries: DLQEntry[] }, ApiError>({
    queryKey: ["dlq-entries", stream],
    queryFn: () =>
      fetchJson<{ stream: string; entries: DLQEntry[] }>(
        `/api/dlq/${encodeURIComponent(stream!)}/entries?count=50`,
      ),
    enabled: !!stream,
  });
  const replay = useMutation<unknown, ApiError, string>({
    mutationFn: (entryId) =>
      postJson(`/api/dlq/${encodeURIComponent(stream!)}/replay`, {
        entry_id: entryId,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["dlq-entries", stream] });
      qc.invalidateQueries({ queryKey: ["queues"] });
      toast.push({ kind: "ok", message: "Replayed to parent stream" });
    },
    onError: (e) =>
      toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });
  return (
    <Drawer
      open={!!stream}
      onClose={onClose}
      title={stream ? `Inspect ${stream}` : ""}
    >
      {entries.isLoading && <Skeleton className="h-24" />}
      {entries.isError && (
        <ErrorBanner code={entries.error.code} message={entries.error.message} />
      )}
      {entries.data && entries.data.entries.length === 0 && (
        <div className="text-sm text-ink-muted">Empty.</div>
      )}
      {entries.data && entries.data.entries.length > 0 && (
        <ul className="space-y-3">
          {entries.data.entries.map((e) => (
            <li key={e.id} className="card p-3">
              <div className="flex items-center justify-between mb-2">
                <span className="font-mono text-xs text-ink-secondary">
                  {e.id}
                </span>
                <button
                  onClick={() => replay.mutate(e.id)}
                  disabled={replay.isPending}
                  className="btn-primary text-xs disabled:opacity-40"
                >
                  Replay
                </button>
              </div>
              <pre className="text-xs font-mono whitespace-pre-wrap text-ink-secondary">
                {JSON.stringify(e.fields, null, 2)}
              </pre>
            </li>
          ))}
        </ul>
      )}
    </Drawer>
  );
}
