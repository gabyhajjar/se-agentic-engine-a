import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  Card,
  ErrorBanner,
  PageTitle,
  Skeleton,
} from "../components/Card";
import { ProjectChip } from "../components/ProjectChip";
import { useToast } from "../components/Toast";
import { fetchJson, postJson, putJson, type ApiError } from "../lib/api";
import {
  OTHER_PROJECT,
  PROJECT_LABELS,
  chipText,
  projectAccent,
  projectFromSlug,
  type ProjectLabel,
} from "../lib/engines";

// ─── contract types ───────────────────────────────────────────────────

type TaxonomyValue = {
  value: string;
  active: boolean;
  sort: number;
  updated_by: string | null;
};

// Each taxonomy now also carries `used_by` (engine slugs). Tolerate the
// legacy bare-array shape while the backend lands in parallel.
type RawTaxonomy =
  | TaxonomyValue[]
  | { values?: TaxonomyValue[]; used_by?: string[] };

type TaxonomiesResponse = { taxonomies: Record<string, RawTaxonomy> };

type TaxonomyEntry = {
  name: string;
  values: TaxonomyValue[];
  used_by: string[];
  projects: ProjectLabel[]; // deduped, from used_by slugs
};

function normalizeTaxonomy(name: string, raw: RawTaxonomy): TaxonomyEntry {
  const values = Array.isArray(raw) ? raw : raw?.values ?? [];
  const used_by = Array.isArray(raw) ? [] : raw?.used_by ?? [];
  const seen = new Set<number>();
  const projects: ProjectLabel[] = [];
  for (const slug of used_by) {
    const p = projectFromSlug(slug);
    if (!seen.has(p.num)) {
      seen.add(p.num);
      projects.push(p);
    }
  }
  return { name, values, used_by, projects };
}

type Section = {
  id: string;
  title: string;
  showChips: boolean;
  /** stable PROJECT_COLORS accent — neutral slate for shared/unassigned */
  accent: string;
  entries: TaxonomyEntry[];
};

/** Shared first, then P1..P10 (portfolio order), Other, then Unassigned. */
function buildSections(entries: TaxonomyEntry[]): Section[] {
  const shared: TaxonomyEntry[] = [];
  const unassigned: TaxonomyEntry[] = [];
  const byProject = new Map<number, TaxonomyEntry[]>();
  for (const e of entries) {
    if (e.projects.length >= 2) shared.push(e);
    else if (e.projects.length === 0) unassigned.push(e);
    else {
      const num = e.projects[0].num;
      byProject.set(num, [...(byProject.get(num) ?? []), e]);
    }
  }
  const sections: Section[] = [];
  if (shared.length > 0) {
    sections.push({
      id: "shared",
      title: "Shared across projects",
      showChips: true,
      accent: projectAccent(0),
      entries: shared,
    });
  }
  for (const p of [...PROJECT_LABELS, OTHER_PROJECT]) {
    const list = byProject.get(p.num);
    if (list && list.length > 0) {
      sections.push({
        id: `p${p.num}`,
        title: chipText(p),
        showChips: false,
        accent: projectAccent(p.num),
        entries: list,
      });
    }
  }
  if (unassigned.length > 0) {
    sections.push({
      id: "unassigned",
      title: "Unassigned",
      showChips: false,
      accent: projectAccent(0),
      entries: unassigned,
    });
  }
  return sections;
}

type PropagateResponse = {
  ok?: boolean;
  message?: string;
  files: {
    file_id: string;
    ok?: boolean;
    locked?: boolean;
    error?: string;
  }[];
};

const SLUG_RE = /^[a-z0-9][a-z0-9_]{0,62}$/;

export function TaxonomiesPage() {
  const qc = useQueryClient();
  const [modalOpen, setModalOpen] = useState(false);

  const list = useQuery<TaxonomiesResponse, ApiError>({
    queryKey: ["taxonomies"],
    queryFn: () => fetchJson<TaxonomiesResponse>("/api/taxonomies"),
  });

  const names = Object.keys(list.data?.taxonomies ?? {}).sort();
  const sections = buildSections(
    names.map((n) => normalizeTaxonomy(n, list.data!.taxonomies[n])),
  );

  return (
    <>
      <PageTitle
        title="Taxonomies"
        hint="Runtime vocabulary. Values are deactivated, never deleted — ingested rows may reference them. Propagate rewrites the _Lists dropdowns in every workbook using a taxonomy."
      />
      <div className="flex items-center justify-end mb-4">
        <button onClick={() => setModalOpen(true)} className="btn-primary">
          + New taxonomy
        </button>
      </div>

      {list.isLoading && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <Skeleton className="h-40" />
          <Skeleton className="h-40" />
        </div>
      )}
      {list.isError && (
        <ErrorBanner code={list.error.code} message={list.error.message} />
      )}
      {list.data && names.length === 0 && (
        <Card>
          <div className="text-sm text-ink-muted">No taxonomies defined.</div>
        </Card>
      )}
      {list.data &&
        sections.map((sec) => (
          <section key={sec.id} className="mb-7">
            <SectionHeader
              title={sec.title}
              count={sec.entries.length}
              accent={sec.accent}
            />
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4 items-start">
              {sec.entries.map((e) => (
                <TaxonomyCard
                  key={e.name}
                  name={e.name}
                  values={e.values}
                  chips={sec.showChips ? e.projects : undefined}
                  usedBy={e.used_by}
                  accent={sec.accent}
                />
              ))}
            </div>
          </section>
        ))}

      <NewTaxonomyModal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        onCreated={() => qc.invalidateQueries({ queryKey: ["taxonomies"] })}
      />
    </>
  );
}

/**
 * Lane-style section header: small caps + count in the project accent,
 * over a subtle full-width color-mix band (Workflow-Map lane-tint
 * technique) so sections separate at a glance.
 */
function SectionHeader({
  title,
  count,
  accent,
}: {
  title: string;
  count: number;
  accent: string;
}) {
  return (
    <div
      className="flex items-center gap-3 mb-3"
      style={{
        padding: "6px 10px",
        borderRadius: 8,
        background: `color-mix(in srgb, ${accent} 7%, transparent)`,
      }}
    >
      <span
        style={{
          font: "500 10px/1 var(--font-mono)",
          textTransform: "uppercase",
          letterSpacing: "0.12em",
          color: accent,
          whiteSpace: "nowrap",
        }}
      >
        {title}
      </span>
      <span
        style={{
          font: "500 10px/1 var(--font-mono)",
          color: `color-mix(in srgb, ${accent} 55%, transparent)`,
        }}
      >
        {count}
      </span>
      <span
        aria-hidden
        style={{
          flex: 1,
          height: 1,
          background: `color-mix(in srgb, ${accent} 20%, transparent)`,
        }}
      />
    </div>
  );
}

function TaxonomyCard({
  name,
  values,
  chips,
  usedBy,
  accent,
}: {
  name: string;
  values: TaxonomyValue[];
  chips?: ProjectLabel[];
  usedBy: string[];
  accent: string;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const [newValue, setNewValue] = useState("");

  const addValue = useMutation<unknown, ApiError, string>({
    mutationFn: (value) =>
      postJson(`/api/taxonomies/${encodeURIComponent(name)}/values`, { value }),
    onSuccess: (_d, value) => {
      qc.invalidateQueries({ queryKey: ["taxonomies"] });
      setNewValue("");
      toast.push({ kind: "ok", message: `${name}: ${value} added` });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const setActive = useMutation<unknown, ApiError, { value: string; active: boolean }>({
    mutationFn: ({ value, active }) =>
      putJson(
        `/api/taxonomies/${encodeURIComponent(name)}/values/${encodeURIComponent(value)}`,
        { active },
      ),
    onSuccess: (_d, { value, active }) => {
      qc.invalidateQueries({ queryKey: ["taxonomies"] });
      toast.push({
        kind: "ok",
        message: `${name}: ${value} ${active ? "activated" : "deactivated"}`,
      });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const propagate = useMutation<PropagateResponse, ApiError, void>({
    mutationFn: () =>
      postJson<PropagateResponse>(
        `/api/taxonomies/${encodeURIComponent(name)}/propagate`,
      ),
    onSuccess: (d) => {
      const ok = d.files.filter((f) => f.ok).length;
      if (d.ok === false) {
        // A locked workbook (open in Excel) is a real failure, not silent success.
        toast.push({
          kind: "error",
          message:
            d.message ??
            `${name}: ${d.files.length - ok}/${d.files.length} workbook(s) could not be updated`,
        });
        return;
      }
      toast.push({
        kind: "ok",
        message: `${name}: dropdowns propagated — ${ok}/${d.files.length} workbook${
          d.files.length === 1 ? "" : "s"
        } updated`,
      });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const activeCount = values.filter((v) => v.active).length;
  const valueOk = SLUG_RE.test(newValue.trim());

  return (
    // Cool Mist card with a project identity: 3px accent left border +
    // a very light color-mix header tint. Reinforcement only — the
    // section label / chips still name the project.
    <div
      className="card overflow-hidden"
      style={{ padding: 0, borderLeft: `3px solid ${accent}` }}
    >
      <div
        className="flex items-baseline justify-between gap-3"
        style={{
          padding: "14px 20px 11px",
          background: `color-mix(in srgb, ${accent} 6%, transparent)`,
          borderBottom: `1px solid color-mix(in srgb, ${accent} 12%, transparent)`,
        }}
      >
        <div className="min-w-0">
          <div className="eyebrow truncate" style={{ color: accent }}>
            {name}
          </div>
          <div className="text-[13px] text-ink-secondary mt-1 truncate">
            {activeCount} active / {values.length} total
          </div>
        </div>
        <div className="shrink-0">
          <button
            onClick={() => propagate.mutate()}
            disabled={propagate.isPending}
            className="btn-ghost text-xs disabled:opacity-40"
            title="Rewrite _Lists dropdowns in every workbook using this taxonomy"
          >
            {propagate.isPending ? "Propagating…" : "Propagate"}
          </button>
        </div>
      </div>
      <div style={{ padding: "14px 20px 20px" }}>
        {chips && chips.length > 0 && (
          <div className="flex flex-wrap gap-1.5 mb-2.5">
            {chips.map((p) => (
              <ProjectChip
                key={p.num}
                project={p}
                title={usedBy
                  .filter((s) => projectFromSlug(s).num === p.num)
                  .join(", ")}
              />
            ))}
          </div>
        )}
        <div className="flex flex-wrap gap-1.5 mb-3">
          {values.map((v) => (
            <button
              key={v.value}
              type="button"
              onClick={() => setActive.mutate({ value: v.value, active: !v.active })}
              disabled={setActive.isPending}
              className={`pill cursor-pointer text-xs ${
                v.active
                  ? ""
                  : "bg-bg-raised text-ink-muted border border-border-subtle/60 line-through"
              }`}
              style={
                v.active
                  ? {
                      color: accent,
                      background: `color-mix(in srgb, ${accent} 10%, transparent)`,
                      borderColor: `color-mix(in srgb, ${accent} 30%, transparent)`,
                    }
                  : undefined
              }
              title={
                (v.active ? "Click to deactivate" : "Click to activate") +
                (v.updated_by ? ` · last set by ${v.updated_by}` : "")
              }
            >
              {v.value}
            </button>
          ))}
        </div>
        <div className="flex gap-2">
          <input
            className="input flex-1 font-mono text-xs"
            placeholder="new_value_slug"
            value={newValue}
            onChange={(e) => setNewValue(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && valueOk) addValue.mutate(newValue.trim());
            }}
          />
          <button
            onClick={() => addValue.mutate(newValue.trim())}
            disabled={!valueOk || addValue.isPending}
            className="btn-primary text-xs disabled:opacity-40"
          >
            + Add
          </button>
        </div>
        {newValue !== "" && !valueOk && (
          <div className="text-xs text-warn mt-1">
            Values must be lowercase slugs ([a-z0-9_], max 63).
          </div>
        )}
      </div>
    </div>
  );
}

// ─── new-taxonomy modal ───────────────────────────────────────────────

function NewTaxonomyModal({
  open,
  onClose,
  onCreated,
}: {
  open: boolean;
  onClose: () => void;
  onCreated: () => void;
}) {
  const toast = useToast();
  const [name, setName] = useState("");
  const [valuesText, setValuesText] = useState("");

  const values = valuesText
    .split(/[\n,]/)
    .map((s) => s.trim())
    .filter((s) => s !== "");
  const nameOk = SLUG_RE.test(name.trim());
  const valuesOk = values.length > 0 && values.every((v) => SLUG_RE.test(v));

  const create = useMutation<unknown, ApiError, void>({
    mutationFn: () => postJson("/api/taxonomies", { name: name.trim(), values }),
    onSuccess: () => {
      toast.push({ kind: "ok", message: `Taxonomy ${name.trim()} created` });
      onCreated();
      setName("");
      setValuesText("");
      onClose();
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-40 flex items-center justify-center p-4"
      role="dialog"
      aria-modal="true"
      aria-label="New taxonomy"
    >
      <div
        className="absolute inset-0"
        style={{
          background: "rgba(58,82,97,0.28)",
          backdropFilter: "blur(3px)",
          WebkitBackdropFilter: "blur(3px)",
        }}
        onClick={onClose}
        aria-hidden
      />
      <div
        className="relative w-full max-w-md rounded-xl p-5"
        style={{
          background: "var(--surface)",
          border: "1px solid var(--hairline)",
          boxShadow: "var(--shadow-pop)",
        }}
      >
        <div className="flex items-center justify-between mb-3">
          <h2 className="text-[15px] font-semibold text-ink-primary m-0">
            New taxonomy
          </h2>
          <button
            onClick={onClose}
            className="btn-ghost"
            style={{ width: 34, padding: 0 }}
            aria-label="Close"
          >
            ×
          </button>
        </div>
        <label className="block mb-3">
          <span className="text-xs text-ink-muted">name (slug)</span>
          <input
            className="input w-full mt-1 font-mono"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="deal_stage"
          />
        </label>
        <label className="block mb-3">
          <span className="text-xs text-ink-muted">
            initial values (one per line or comma-separated slugs)
          </span>
          <textarea
            className="input w-full mt-1 font-mono text-xs"
            rows={6}
            value={valuesText}
            onChange={(e) => setValuesText(e.target.value)}
            placeholder={"prospecting\nqualified\nproposal\nclosed_won"}
          />
        </label>
        {(name !== "" && !nameOk) || (valuesText !== "" && !valuesOk) ? (
          <div className="text-xs text-warn mb-3">
            Name and every value must be lowercase slugs ([a-z0-9_], max 63).
          </div>
        ) : null}
        <div className="flex justify-end gap-2">
          <button onClick={onClose} className="btn-ghost">
            Cancel
          </button>
          <button
            onClick={() => create.mutate()}
            disabled={!nameOk || !valuesOk || create.isPending}
            className="btn-primary disabled:opacity-40"
          >
            {create.isPending ? "Creating…" : "Create"}
          </button>
        </div>
      </div>
    </div>
  );
}
