import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  Card,
  ErrorBanner,
  PageTitle,
  Skeleton,
} from "../components/Card";
import { useToast } from "../components/Toast";
import { fetchJson, postJson, putJson, type ApiError } from "../lib/api";

// ─── contract types ───────────────────────────────────────────────────

type DictKey = {
  name: string;
  pattern: string;
  sql_type: string;
  minted_by: string | null;
  description: string | null;
  updated_by: string | null;
  updated_at: string | null;
};

type SlaParams = number | Record<string, number>;

type SlaRuleRef = {
  rule: string;
  source_table: string;
  date_column: string;
  enabled: boolean;
};

type Sla = {
  name: string;
  params: SlaParams;
  description?: string | null;
  used_by_rules?: SlaRuleRef[];
  updated_by: string | null;
  updated_at: string | null;
};

const SQL_TYPES = ["TEXT", "BIGINT", "NUMERIC", "BOOLEAN", "DATE", "TIMESTAMPTZ"];
const SLUG_RE = /^[a-z0-9][a-z0-9_]{0,62}$/;

export function DictionaryPage() {
  return (
    <>
      <PageTitle
        title="Keys & SLAs"
        hint="Canonical cross-engine identifiers (pattern-validated at ingest) and the SLA thresholds the rules engine reads."
      />
      <div className="grid grid-cols-1 xl:grid-cols-2 gap-4 items-start">
        <KeysCard />
        <SlasCard />
      </div>
    </>
  );
}

// ─── canonical keys ───────────────────────────────────────────────────

function KeysCard() {
  const qc = useQueryClient();
  const toast = useToast();
  const [editing, setEditing] = useState<string | null>(null);

  const list = useQuery<{ keys: DictKey[] }, ApiError>({
    queryKey: ["dictionary-keys"],
    queryFn: () => fetchJson<{ keys: DictKey[] }>("/api/dictionary/keys"),
  });

  // add form
  const [name, setName] = useState("");
  const [pattern, setPattern] = useState("");
  const [sqlType, setSqlType] = useState("TEXT");
  const [mintedBy, setMintedBy] = useState("");
  const [description, setDescription] = useState("");

  const create = useMutation<unknown, ApiError, void>({
    mutationFn: () =>
      postJson("/api/dictionary/keys", {
        name: name.trim(),
        pattern,
        sql_type: sqlType,
        minted_by: mintedBy.trim() || null,
        description: description.trim() || null,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["dictionary-keys"] });
      toast.push({ kind: "ok", message: `Key ${name.trim()} added` });
      setName("");
      setPattern("");
      setSqlType("TEXT");
      setMintedBy("");
      setDescription("");
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const nameOk = SLUG_RE.test(name.trim());

  return (
    <Card title="Canonical keys" subtitle="shared identifiers across the ten engines">
      <div className="grid grid-cols-2 gap-2 mb-2">
        <input
          className="input font-mono text-xs"
          placeholder="name (slug), e.g. account_id"
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
        <input
          className="input font-mono text-xs"
          placeholder="pattern (regex), e.g. ^ACC-[0-9]{5}$"
          value={pattern}
          onChange={(e) => setPattern(e.target.value)}
        />
        <select
          className="input text-xs"
          value={sqlType}
          onChange={(e) => setSqlType(e.target.value)}
        >
          {SQL_TYPES.map((t) => (
            <option key={t} value={t}>
              {t}
            </option>
          ))}
        </select>
        <input
          className="input text-xs"
          placeholder="minted_by (optional)"
          value={mintedBy}
          onChange={(e) => setMintedBy(e.target.value)}
        />
        <input
          className="input text-xs col-span-2"
          placeholder="description (optional)"
          value={description}
          onChange={(e) => setDescription(e.target.value)}
        />
      </div>
      <div className="flex justify-between items-center mb-4">
        {name !== "" && !nameOk ? (
          <span className="text-xs text-warn">
            Name must be a lowercase slug ([a-z0-9_], max 63).
          </span>
        ) : (
          <span />
        )}
        <button
          onClick={() => create.mutate()}
          disabled={!nameOk || !pattern || create.isPending}
          className="btn-primary text-xs disabled:opacity-40"
        >
          + Add key
        </button>
      </div>

      {list.isLoading && <Skeleton className="h-24" />}
      {list.isError && (
        <ErrorBanner code={list.error.code} message={list.error.message} />
      )}
      {list.data && list.data.keys.length === 0 && (
        <div className="text-sm text-ink-muted">No canonical keys.</div>
      )}
      {list.data && list.data.keys.length > 0 && (
        <ul className="divide-y divide-border-subtle/40">
          {list.data.keys.map((k) =>
            editing === k.name ? (
              <KeyEditRow
                key={k.name}
                k={k}
                onDone={() => setEditing(null)}
              />
            ) : (
              <li key={k.name} className="py-2 flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-sm text-ink-primary">{k.name}</span>
                    <span className="pill-accent text-[10px]">{k.sql_type}</span>
                    {k.minted_by && (
                      <span className="text-[10px] text-ink-muted">
                        minted by {k.minted_by}
                      </span>
                    )}
                  </div>
                  <div className="font-mono text-xs text-ink-secondary truncate">
                    {k.pattern}
                  </div>
                  {k.description && (
                    <div className="text-xs text-ink-muted truncate">{k.description}</div>
                  )}
                </div>
                <button
                  onClick={() => setEditing(k.name)}
                  className="btn-ghost text-xs shrink-0"
                >
                  Edit
                </button>
              </li>
            ),
          )}
        </ul>
      )}
    </Card>
  );
}

function KeyEditRow({ k, onDone }: { k: DictKey; onDone: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [pattern, setPattern] = useState(k.pattern);
  const [mintedBy, setMintedBy] = useState(k.minted_by ?? "");
  const [description, setDescription] = useState(k.description ?? "");

  const save = useMutation<unknown, ApiError, void>({
    mutationFn: () =>
      putJson(`/api/dictionary/keys/${encodeURIComponent(k.name)}`, {
        pattern,
        minted_by: mintedBy.trim() || null,
        description: description.trim() || null,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["dictionary-keys"] });
      toast.push({ kind: "ok", message: `Key ${k.name} updated` });
      onDone();
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  return (
    <li className="py-2">
      <div className="font-mono text-sm text-ink-primary mb-1">{k.name}</div>
      <div className="grid grid-cols-1 gap-2 mb-2">
        <input
          className="input font-mono text-xs"
          value={pattern}
          onChange={(e) => setPattern(e.target.value)}
          placeholder="pattern (regex)"
        />
        <input
          className="input text-xs"
          value={mintedBy}
          onChange={(e) => setMintedBy(e.target.value)}
          placeholder="minted_by"
        />
        <input
          className="input text-xs"
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          placeholder="description"
        />
      </div>
      <div className="flex justify-end gap-2">
        <button onClick={onDone} className="btn-ghost text-xs">
          Cancel
        </button>
        <button
          onClick={() => save.mutate()}
          disabled={!pattern || save.isPending}
          className="btn-primary text-xs disabled:opacity-40"
        >
          {save.isPending ? "Saving…" : "Save"}
        </button>
      </div>
    </li>
  );
}

// ─── SLAs ─────────────────────────────────────────────────────────────

function SlasCard() {
  const list = useQuery<{ slas: Sla[] }, ApiError>({
    queryKey: ["slas"],
    queryFn: () => fetchJson<{ slas: Sla[] }>("/api/slas"),
  });

  return (
    <Card title="SLAs" subtitle="thresholds the rules engine evaluates (days)">
      {list.isLoading && <Skeleton className="h-24" />}
      {list.isError && (
        <ErrorBanner code={list.error.code} message={list.error.message} />
      )}
      {list.data && list.data.slas.length === 0 && (
        <div className="text-sm text-ink-muted">No SLA settings.</div>
      )}
      {list.data && list.data.slas.length > 0 && (
        <div className="space-y-3">
          {list.data.slas.map((s) => (
            <SlaRow key={s.name} sla={s} />
          ))}
        </div>
      )}
    </Card>
  );
}

function SlaRow({ sla }: { sla: Sla }) {
  const qc = useQueryClient();
  const toast = useToast();
  const isMap = typeof sla.params !== "number";
  const rules = sla.used_by_rules ?? [];
  const [editingDesc, setEditingDesc] = useState(false);
  const [desc, setDesc] = useState(sla.description ?? "");
  const [scalar, setScalar] = useState(
    typeof sla.params === "number" ? String(sla.params) : "",
  );
  const [map, setMap] = useState<Record<string, string>>(
    typeof sla.params === "number"
      ? {}
      : Object.fromEntries(
          Object.entries(sla.params).map(([k, v]) => [k, String(v)]),
        ),
  );

  const dirty = isMap
    ? Object.entries(sla.params as Record<string, number>).some(
        ([k, v]) => map[k] !== String(v),
      )
    : scalar !== String(sla.params);

  const valid = isMap
    ? Object.values(map).every((v) => v !== "" && Number(v) >= 0)
    : scalar !== "" && Number(scalar) >= 0;

  const save = useMutation<unknown, ApiError, void>({
    mutationFn: () =>
      putJson(`/api/slas/${encodeURIComponent(sla.name)}`, {
        params: isMap
          ? Object.fromEntries(Object.entries(map).map(([k, v]) => [k, Number(v)]))
          : Number(scalar),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["slas"] });
      toast.push({ kind: "ok", message: `SLA ${sla.name} saved` });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const saveDesc = useMutation<unknown, ApiError, void>({
    mutationFn: () =>
      putJson(`/api/slas/${encodeURIComponent(sla.name)}`, {
        description: desc.trim(),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["slas"] });
      toast.push({ kind: "ok", message: `SLA ${sla.name} description saved` });
      setEditingDesc(false);
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const showNoRuleHint =
    rules.length === 0 && /pending/i.test(sla.description ?? "");

  return (
    <div
      className="pb-3"
      style={{ borderBottom: "1px solid var(--hairline-soft)" }}
    >
      <div className="flex items-center justify-between gap-3 mb-1">
        <div className="min-w-0">
          <span className="font-mono text-sm text-ink-primary">{sla.name}</span>
          {sla.updated_by && (
            <span className="text-[10px] text-ink-muted ml-2">
              set by {sla.updated_by}
            </span>
          )}
        </div>
        <button
          onClick={() => save.mutate()}
          disabled={!dirty || !valid || save.isPending}
          className="btn-primary text-xs disabled:opacity-40 shrink-0"
        >
          {save.isPending ? "Saving…" : "Save"}
        </button>
      </div>

      {/* description — secondary text, pencil toggles inline edit */}
      {editingDesc ? (
        <div className="flex items-center gap-2 mb-2">
          <input
            className="input flex-1 text-xs"
            value={desc}
            autoFocus
            placeholder="description"
            onChange={(e) => setDesc(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !saveDesc.isPending) saveDesc.mutate();
              if (e.key === "Escape") setEditingDesc(false);
            }}
          />
          <button
            onClick={() => saveDesc.mutate()}
            disabled={saveDesc.isPending}
            className="btn-primary text-xs disabled:opacity-40 shrink-0"
          >
            {saveDesc.isPending ? "Saving…" : "Save"}
          </button>
          <button
            onClick={() => setEditingDesc(false)}
            className="btn-ghost text-xs shrink-0"
          >
            Cancel
          </button>
        </div>
      ) : (
        <div className="flex items-start gap-1.5 mb-2">
          <span className="text-xs text-ink-muted min-w-0">
            {sla.description || <i>no description</i>}
          </span>
          <button
            type="button"
            onClick={() => {
              setDesc(sla.description ?? "");
              setEditingDesc(true);
            }}
            className="btn-ghost shrink-0"
            title="Edit description"
            aria-label={`Edit ${sla.name} description`}
            style={{ height: 18, width: 22, padding: 0, fontSize: 11, lineHeight: 1 }}
          >
            ✎
          </button>
        </div>
      )}

      {/* which rules read this threshold */}
      {rules.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 mb-2">
          <span
            className="font-mono text-[9px] uppercase text-ink-muted"
            style={{ letterSpacing: "0.1em" }}
          >
            used by
          </span>
          {rules.map((r) => (
            <span
              key={r.rule}
              className={`${r.enabled ? "pill-accent" : "pill-disabled"} font-mono`}
              style={{ fontSize: 10 }}
              title={
                r.enabled
                  ? `rule ${r.rule} scans ${r.source_table}.${r.date_column}`
                  : `rule ${r.rule} is disabled`
              }
            >
              {r.rule} · {r.source_table}.{r.date_column}
              {!r.enabled && " (off)"}
            </span>
          ))}
        </div>
      )}
      {showNoRuleHint && (
        <div
          className="font-mono text-[10px] text-ink-muted mb-2"
          title="No rule currently reads this SLA"
        >
          no active rule
        </div>
      )}

      {isMap ? (
        <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
          {Object.keys(map).map((severity) => (
            <label key={severity} className="block">
              <span className="text-xs text-ink-muted font-mono">{severity}</span>
              <input
                type="number"
                min={0}
                className="input w-full mt-1 font-mono text-xs"
                value={map[severity]}
                onChange={(e) =>
                  setMap((m) => ({ ...m, [severity]: e.target.value }))
                }
              />
            </label>
          ))}
        </div>
      ) : (
        <input
          type="number"
          min={0}
          className="input w-32 font-mono text-xs"
          value={scalar}
          onChange={(e) => setScalar(e.target.value)}
        />
      )}
    </div>
  );
}
