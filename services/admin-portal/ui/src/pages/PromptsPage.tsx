import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import {
  Card,
  ErrorBanner,
  PageTitle,
  Skeleton,
} from "../components/Card";
import { useToast } from "../components/Toast";
import { fetchJson, postJson, putJson, type ApiError } from "../lib/api";

type SystemPrompt = {
  content: string;
  source: "file" | "default";
  path: string;
  size_bytes: number;
  sha256: string;
};

function SystemPromptEditor() {
  const qc = useQueryClient();
  const toast = useToast();
  const [draft, setDraft] = useState<string | null>(null);

  const query = useQuery<SystemPrompt, ApiError>({
    queryKey: ["prompts", "system"],
    queryFn: () => fetchJson<SystemPrompt>("/api/prompts/system"),
  });

  // Seed the editor once the current prompt loads (without clobbering edits).
  useEffect(() => {
    if (query.data && draft === null) setDraft(query.data.content);
  }, [query.data, draft]);

  const save = useMutation<{ note?: string }, ApiError, string>({
    mutationFn: (content) => putJson("/api/prompts/system", { content }),
    onSuccess: (r) => {
      qc.invalidateQueries({ queryKey: ["prompts", "system"] });
      toast.push({ kind: "ok", message: r.note ?? "System prompt saved" });
    },
    onError: (e) =>
      toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const reload = useMutation<{ status?: string; chars?: number }, ApiError, void>({
    mutationFn: () => postJson("/api/prompts/reload"),
    onSuccess: (r) =>
      toast.push({
        kind: "ok",
        message: `Reloaded into engine${r.chars ? ` (${r.chars} chars)` : ""}`,
      }),
    onError: (e) =>
      toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const dirty = query.data != null && draft != null && draft !== query.data.content;

  return (
    <Card
      title="System prompt"
      subtitle={
        query.data
          ? `${query.data.source === "file" ? "Editing saved file" : "Showing bundled default (unsaved)"} · ${query.data.path}`
          : undefined
      }
    >
      {query.isLoading && <Skeleton className="h-40" />}
      {query.isError && (
        <ErrorBanner code={query.error.code} message={query.error.message} />
      )}
      {query.data && draft != null && (
        <>
          <textarea
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            spellCheck={false}
            className="w-full h-[46vh] text-xs font-mono bg-bg-raised/60 p-3 rounded border border-border-subtle/40 resize-y"
          />
          <div className="flex items-center gap-3 mt-3">
            <button
              onClick={() => draft != null && save.mutate(draft)}
              disabled={save.isPending || !dirty}
              className="btn-primary"
            >
              {save.isPending ? "Saving…" : "Save"}
            </button>
            <button
              onClick={() => reload.mutate()}
              disabled={reload.isPending || dirty}
              title={dirty ? "Save your changes first" : "Load the saved prompt into the live LLM"}
              className="btn-ghost"
            >
              {reload.isPending ? "Reloading…" : "Reload into engine"}
            </button>
            {dirty && (
              <span className="text-xs text-ink-muted">
                Unsaved changes — Save, then Reload into engine.
              </span>
            )}
          </div>
        </>
      )}
    </Card>
  );
}

type Prompt = {
  id: string;
  path: string;
  size_bytes?: number;
  yaml?: string;
  error?: string;
};

type ListResponse = {
  prompts: Prompt[];
  git_sha: string | null;
  mounted: boolean;
  message?: string;
};

export function PromptsPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const [selected, setSelected] = useState<string | null>(null);

  const list = useQuery<ListResponse, ApiError>({
    queryKey: ["prompts"],
    queryFn: () => fetchJson<ListResponse>("/api/prompts"),
  });

  const reload = useMutation<unknown, ApiError, void>({
    mutationFn: () => postJson("/api/prompts/reload"),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["prompts"] });
      toast.push({ kind: "ok", message: "Prompt library reloaded" });
    },
    onError: (e) =>
      toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const current = list.data?.prompts.find((p) => p.id === selected);

  return (
    <>
      <PageTitle
        title="Prompts"
        hint="Edit the CIRCUIT system prompt, then reload it into the engine"
      />

      <div className="mb-6">
        <SystemPromptEditor />
      </div>

      <div className="flex items-center justify-between mb-4">
        <div className="text-sm text-ink-muted">
          Prompt library (YAML){" "}
          {list.data?.git_sha ? `· /srv/prompts @ ${list.data.git_sha}` : ""}
        </div>
        <button
          onClick={() => reload.mutate()}
          disabled={reload.isPending}
          className="btn-primary"
        >
          {reload.isPending ? "Reloading…" : "Reload from disk"}
        </button>
      </div>

      {list.isLoading && <Skeleton className="h-24" />}
      {list.isError && (
        <ErrorBanner code={list.error.code} message={list.error.message} />
      )}

      {list.data && !list.data.mounted && (
        <Card>
          <div className="text-sm text-ink-muted">
            {list.data.message ?? "/srv/prompts not mounted."} Mount the
            prompt-library volume into <code className="font-mono">/srv/prompts</code>{" "}
            in <code className="font-mono">compose.yml</code> to enable this view.
          </div>
        </Card>
      )}

      {list.data && list.data.mounted && list.data.prompts.length === 0 && (
        <Card>
          <div className="text-sm text-ink-muted">
            No YAML prompts found under /srv/prompts.
          </div>
        </Card>
      )}

      {list.data && list.data.prompts.length > 0 && (
        <div className="grid grid-cols-1 lg:grid-cols-[280px_1fr] gap-4">
          <Card title="Library" subtitle={`${list.data.prompts.length} prompts`}>
            <ul className="divide-y divide-border-subtle/40 max-h-[60vh] overflow-y-auto">
              {list.data.prompts.map((p) => (
                <li key={p.id}>
                  <button
                    onClick={() => setSelected(p.id)}
                    className={`block w-full text-left py-2 px-2 -mx-2 rounded ${
                      selected === p.id
                        ? "bg-accent/10 text-accent"
                        : "hover:bg-bg-raised/60"
                    }`}
                  >
                    <div className="text-sm font-mono truncate">{p.id}</div>
                    <div className="text-xs text-ink-muted truncate">
                      {p.path}
                    </div>
                  </button>
                </li>
              ))}
            </ul>
          </Card>
          <Card
            title={current?.id ?? "Pick a prompt"}
            subtitle={current?.path}
          >
            {!current && (
              <div className="text-sm text-ink-muted">
                Select a prompt from the left to view its YAML.
              </div>
            )}
            {current?.error && (
              <ErrorBanner code="read_failed" message={current.error} />
            )}
            {current?.yaml && (
              <pre className="text-xs font-mono whitespace-pre-wrap overflow-auto max-h-[60vh] bg-bg-raised/60 p-3 rounded">
                {current.yaml}
              </pre>
            )}
          </Card>
        </div>
      )}
    </>
  );
}
