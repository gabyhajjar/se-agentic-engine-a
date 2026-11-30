import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import {
  Card,
  ErrorBanner,
  PageTitle,
  Skeleton,
} from "../components/Card";
import { Drawer } from "../components/Drawer";
import { useToast } from "../components/Toast";
import {
  deleteJson,
  fetchJson,
  postJson,
  putJson,
  type ApiError,
} from "../lib/api";

// ─── contract types ───────────────────────────────────────────────────

const FILTER_OPS = [
  "eq",
  "ne",
  "lt",
  "lte",
  "gt",
  "gte",
  "in",
  "not_in",
  "like",
  "is_null",
  "is_not_null",
] as const;
type FilterOp = (typeof FILTER_OPS)[number];

type RuleFilter = { column: string; op: FilterOp; value?: unknown };

const FAMILIES = ["date_threshold", "anti_join", "join"] as const;
type RuleFamily = (typeof FAMILIES)[number];

type Rule = {
  name: string;
  enabled: boolean;
  description: string | null;
  family: RuleFamily;
  source_table: string;
  id_column: string;
  display_column: string | null;
  account_column: string | null;
  owner_column: string | null;
  date_column: string | null; // null only for family anti_join (anti-side clock)
  extra_column: string | null;
  severity_column: string | null;
  filters: RuleFilter[];
  threshold_days: number | null;
  sla_ref: string | null;
  inclusive: boolean;
  marker: string;
  escalate: boolean;
  escalate_values: string[] | null;
  entity_prefix: string | null;
  line_template: string;
  sort: number;
  anti_table: string | null;
  anti_join_source_column: string | null;
  anti_join_target_column: string | null;
  anti_filters: RuleFilter[] | null;
  anti_date_column: string | null;
  join_table: string | null;
  join_source_column: string | null;
  join_target_column: string | null;
  join_filters: RuleFilter[] | null;
  join_display_column: string | null;
  updated_by?: string | null;
  updated_at?: string | null;
};

type Finding = {
  rule: string;
  entity_key: string;
  line: string;
  owner_email: string | null;
  escalation: boolean;
  days: number | null;
};

type RegistryTable = {
  internal_name: string;
  status: string;
  columns: { name: string }[];
};

type SlaRow = { name: string };

const PLACEHOLDERS = [
  "id",
  "display",
  "account",
  "owner",
  "severity",
  "date",
  "days",
  "limit",
  "extra",
] as const;

const INTERNAL_COLUMNS = ["_id", "_source_row", "_ingested_at", "_row_hash"];

const SLUG_RE = /^[a-z0-9][a-z0-9_]{0,62}$/;

// ─── page ─────────────────────────────────────────────────────────────

export function RulesPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const [editing, setEditing] = useState<
    { mode: "create" } | { mode: "edit"; rule: Rule; autoPreview?: boolean } | null
  >(null);

  const list = useQuery<{ rules: Rule[] }, ApiError>({
    queryKey: ["rules"],
    queryFn: () => fetchJson<{ rules: Rule[] }>("/api/rules"),
  });

  const toggle = useMutation<unknown, ApiError, { name: string; enabled: boolean }>({
    mutationFn: ({ name, enabled }) =>
      putJson(`/api/rules/${encodeURIComponent(name)}/enabled`, { enabled }),
    onSuccess: (_d, { name, enabled }) => {
      qc.invalidateQueries({ queryKey: ["rules"] });
      toast.push({ kind: "ok", message: `${name} ${enabled ? "enabled" : "disabled"}` });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const remove = useMutation<unknown, ApiError, string>({
    mutationFn: (name) => deleteJson(`/api/rules/${encodeURIComponent(name)}`),
    onSuccess: (_d, name) => {
      qc.invalidateQueries({ queryKey: ["rules"] });
      toast.push({ kind: "ok", message: `${name} deleted` });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const scanNow = useMutation<unknown, ApiError, void>({
    mutationFn: () => postJson("/api/rules/scan-now"),
    onSuccess: () => toast.push({ kind: "ok", message: "Rules scan triggered" }),
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  return (
    <>
      <PageTitle
        title="Rules"
        hint="Declarative nudge / escalation rules the rules engine evaluates on schedule. Edits apply at the next scan."
      />
      <div className="flex items-center justify-end gap-2 mb-4">
        <button
          onClick={() => scanNow.mutate()}
          disabled={scanNow.isPending}
          className="btn-ghost disabled:opacity-40"
        >
          {scanNow.isPending ? "Scanning…" : "Scan now"}
        </button>
        <button onClick={() => setEditing({ mode: "create" })} className="btn-primary">
          + New rule
        </button>
      </div>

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
      {list.data && list.data.rules.length === 0 && (
        <Card>
          <div className="text-center py-8 text-ink-muted">
            <div className="text-sm mb-3">No rules defined.</div>
            <button onClick={() => setEditing({ mode: "create" })} className="btn-primary">
              Create your first rule
            </button>
          </div>
        </Card>
      )}
      {list.data && list.data.rules.length > 0 && (
        <Card>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-xs uppercase tracking-wider text-ink-muted">
                  <th className="text-left py-2 pr-4">Name</th>
                  <th className="text-left py-2 pr-4">Table</th>
                  <th className="text-left py-2 pr-4">Threshold</th>
                  <th className="text-left py-2 pr-4">Sort</th>
                  <th className="text-left py-2 pr-4">Enabled</th>
                  <th className="text-right py-2">Actions</th>
                </tr>
              </thead>
              <tbody>
                {list.data.rules.map((r) => (
                  <tr key={r.name} className="border-t border-border-subtle/40">
                    <td className="py-2 pr-4">
                      <div className="font-mono">
                        {r.name}
                        {r.family && r.family !== "date_threshold" && (
                          <span className="pill-accent text-[10px] ml-2 align-middle">
                            {r.family}
                          </span>
                        )}
                      </div>
                      {r.description && (
                        <div
                          className="text-xs text-ink-muted truncate max-w-[280px]"
                          title={r.description}
                        >
                          {r.description}
                        </div>
                      )}
                    </td>
                    <td className="py-2 pr-4 font-mono text-xs">{r.source_table}</td>
                    <td className="py-2 pr-4 text-xs">
                      {r.sla_ref ? (
                        <span className="pill-accent">sla: {r.sla_ref}</span>
                      ) : (
                        <span className="font-mono text-ink-secondary">
                          {r.threshold_days ?? "—"} days
                        </span>
                      )}
                    </td>
                    <td className="py-2 pr-4 font-mono text-xs text-ink-muted">
                      {r.sort}
                    </td>
                    <td className="py-2 pr-4">
                      <label className="inline-flex items-center gap-2 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={r.enabled}
                          disabled={toggle.isPending}
                          onChange={(e) =>
                            toggle.mutate({ name: r.name, enabled: e.target.checked })
                          }
                          style={{ accentColor: "var(--accent)", width: 15, height: 15 }}
                        />
                        <span className={r.enabled ? "pill-live" : "pill-disabled"}>
                          {r.enabled ? "on" : "off"}
                        </span>
                      </label>
                    </td>
                    <td className="py-2 text-right whitespace-nowrap">
                      <button
                        onClick={() =>
                          setEditing({ mode: "edit", rule: r, autoPreview: true })
                        }
                        className="btn-ghost text-xs mr-1"
                      >
                        Preview
                      </button>
                      <button
                        onClick={() => setEditing({ mode: "edit", rule: r })}
                        className="btn-ghost text-xs mr-1"
                      >
                        Edit
                      </button>
                      <button
                        onClick={() => {
                          if (window.confirm(`Delete rule "${r.name}"? This cannot be undone.`))
                            remove.mutate(r.name);
                        }}
                        className="btn-danger text-xs"
                      >
                        Delete
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      <RuleEditor
        state={editing}
        onClose={() => setEditing(null)}
        onSaved={() => qc.invalidateQueries({ queryKey: ["rules"] })}
      />
    </>
  );
}

// ─── drawer editor ────────────────────────────────────────────────────

type FilterDraft = { column: string; op: FilterOp; value: string };

type RuleDraft = {
  name: string;
  description: string;
  family: RuleFamily;
  source_table: string;
  id_column: string;
  display_column: string;
  account_column: string;
  owner_column: string;
  date_column: string;
  extra_column: string;
  severity_column: string;
  filters: FilterDraft[];
  thresholdMode: "days" | "sla";
  threshold_days: string;
  sla_ref: string;
  inclusive: boolean;
  marker: string;
  escalate: boolean;
  escalate_values: string;
  entity_prefix: string;
  line_template: string;
  sort: string;
  anti_table: string;
  anti_join_source_column: string;
  anti_join_target_column: string;
  anti_filters: FilterDraft[];
  anti_date_column: string;
  join_table: string;
  join_source_column: string;
  join_target_column: string;
  join_filters: FilterDraft[];
  join_display_column: string;
};

const EMPTY_DRAFT: RuleDraft = {
  name: "",
  description: "",
  family: "date_threshold",
  source_table: "",
  id_column: "",
  display_column: "",
  account_column: "",
  owner_column: "",
  date_column: "",
  extra_column: "",
  severity_column: "",
  filters: [],
  thresholdMode: "days",
  threshold_days: "",
  sla_ref: "",
  inclusive: false,
  marker: "⚪",
  escalate: false,
  escalate_values: "",
  entity_prefix: "",
  line_template: "",
  sort: "0",
  anti_table: "",
  anti_join_source_column: "",
  anti_join_target_column: "",
  anti_filters: [],
  anti_date_column: "",
  join_table: "",
  join_source_column: "",
  join_target_column: "",
  join_filters: [],
  join_display_column: "",
};

function filterDrafts(filters: RuleFilter[] | null | undefined): FilterDraft[] {
  return (filters ?? []).map((f) => ({
    column: f.column,
    op: f.op,
    value: filterValueToString(f.value),
  }));
}

function draftFromRule(r: Rule): RuleDraft {
  return {
    name: r.name,
    description: r.description ?? "",
    family: r.family ?? "date_threshold",
    source_table: r.source_table,
    id_column: r.id_column,
    display_column: r.display_column ?? "",
    account_column: r.account_column ?? "",
    owner_column: r.owner_column ?? "",
    date_column: r.date_column ?? "",
    extra_column: r.extra_column ?? "",
    severity_column: r.severity_column ?? "",
    filters: filterDrafts(r.filters),
    thresholdMode: r.sla_ref ? "sla" : "days",
    threshold_days: r.threshold_days != null ? String(r.threshold_days) : "",
    sla_ref: r.sla_ref ?? "",
    inclusive: r.inclusive,
    marker: r.marker,
    escalate: r.escalate,
    escalate_values: (r.escalate_values ?? []).join(", "),
    entity_prefix: r.entity_prefix ?? "",
    line_template: r.line_template,
    sort: String(r.sort),
    anti_table: r.anti_table ?? "",
    anti_join_source_column: r.anti_join_source_column ?? "",
    anti_join_target_column: r.anti_join_target_column ?? "",
    anti_filters: filterDrafts(r.anti_filters),
    anti_date_column: r.anti_date_column ?? "",
    join_table: r.join_table ?? "",
    join_source_column: r.join_source_column ?? "",
    join_target_column: r.join_target_column ?? "",
    join_filters: filterDrafts(r.join_filters),
    join_display_column: r.join_display_column ?? "",
  };
}

function filterValueToString(v: unknown): string {
  if (v == null) return "";
  if (Array.isArray(v)) return v.map((x) => String(x)).join(", ");
  return String(v);
}

function coerceScalar(s: string): unknown {
  const t = s.trim();
  if (t === "true") return true;
  if (t === "false") return false;
  if (t !== "" && !Number.isNaN(Number(t))) return Number(t);
  return t;
}

function serializeFilter(f: FilterDraft): RuleFilter {
  if (f.op === "is_null" || f.op === "is_not_null") {
    return { column: f.column, op: f.op };
  }
  if (f.op === "in" || f.op === "not_in") {
    return {
      column: f.column,
      op: f.op,
      value: f.value
        .split(",")
        .map((s) => s.trim())
        .filter((s) => s !== "")
        .map(coerceScalar),
    };
  }
  return { column: f.column, op: f.op, value: coerceScalar(f.value) };
}

function tableColumnOptions(
  tables: RegistryTable[] | undefined,
  name: string,
): string[] {
  const t = tables?.find((x) => x.internal_name === name);
  return [...(t?.columns.map((c) => c.name) ?? []), ...INTERNAL_COLUMNS];
}

function filtersValid(filters: FilterDraft[]): boolean {
  return filters.every(
    (f) =>
      !!f.column &&
      (f.op === "is_null" || f.op === "is_not_null" || f.value.trim() !== ""),
  );
}

function buildRuleBody(d: RuleDraft): Record<string, unknown> {
  const body: Record<string, unknown> = {
    description: d.description.trim() || null,
    family: d.family,
    source_table: d.source_table,
    id_column: d.id_column,
    display_column: d.display_column.trim() || null,
    account_column: d.account_column.trim() || null,
    owner_column: d.owner_column.trim() || null,
    // anti_join may keep its clock on the anti side; blank → null there.
    date_column:
      d.family === "anti_join" ? d.date_column.trim() || null : d.date_column,
    extra_column: d.extra_column.trim() || null,
    severity_column: d.severity_column.trim() || null,
    filters: d.filters.map(serializeFilter),
    inclusive: d.inclusive,
    marker: d.marker || "⚪",
    escalate: d.escalate,
    escalate_values: d.escalate
      ? d.escalate_values
          .split(",")
          .map((s) => s.trim())
          .filter((s) => s !== "")
      : null,
    entity_prefix: d.entity_prefix.trim() || null,
    line_template: d.line_template,
    sort: Number(d.sort) || 0,
  };
  // Exactly one of threshold_days / sla_ref (contract).
  if (d.thresholdMode === "days") body.threshold_days = Number(d.threshold_days);
  else body.sla_ref = d.sla_ref;
  // Family fields ride only with their own family (contract: rejected elsewhere).
  if (d.family === "anti_join") {
    body.anti_table = d.anti_table;
    body.anti_join_source_column = d.anti_join_source_column;
    body.anti_join_target_column = d.anti_join_target_column;
    body.anti_filters = d.anti_filters.map(serializeFilter);
    body.anti_date_column = d.anti_date_column.trim() || null;
  } else if (d.family === "join") {
    body.join_table = d.join_table;
    body.join_source_column = d.join_source_column;
    body.join_target_column = d.join_target_column;
    body.join_filters = d.join_filters.map(serializeFilter);
    body.join_display_column = d.join_display_column;
  }
  return body;
}

function RuleEditor({
  state,
  onClose,
  onSaved,
}: {
  state: { mode: "create" } | { mode: "edit"; rule: Rule; autoPreview?: boolean } | null;
  onClose: () => void;
  onSaved: () => void;
}) {
  const toast = useToast();
  const open = state !== null;
  const editRule = state?.mode === "edit" ? state.rule : null;
  const isEdit = editRule !== null;
  const [draft, setDraft] = useState<RuleDraft>(EMPTY_DRAFT);
  const [findings, setFindings] = useState<Finding[] | null>(null);

  // Seed the draft each time the drawer opens.
  useEffect(() => {
    if (!state) return;
    setFindings(null);
    setDraft(state.mode === "edit" ? draftFromRule(state.rule) : EMPTY_DRAFT);
  }, [state]);

  const tables = useQuery<{ tables: RegistryTable[] }, ApiError>({
    queryKey: ["tables", "live"],
    queryFn: () => fetchJson<{ tables: RegistryTable[] }>("/api/tables?status=live"),
    enabled: open,
  });
  const slas = useQuery<{ slas: SlaRow[] }, ApiError>({
    queryKey: ["slas"],
    queryFn: () => fetchJson<{ slas: SlaRow[] }>("/api/slas"),
    enabled: open,
  });

  const columnOptions = useMemo(
    () => tableColumnOptions(tables.data?.tables, draft.source_table),
    [tables.data, draft.source_table],
  );
  const antiColumnOptions = useMemo(
    () => tableColumnOptions(tables.data?.tables, draft.anti_table),
    [tables.data, draft.anti_table],
  );
  const joinColumnOptions = useMemo(
    () => tableColumnOptions(tables.data?.tables, draft.join_table),
    [tables.data, draft.join_table],
  );

  const save = useMutation<unknown, ApiError, void>({
    mutationFn: () => {
      const body = buildRuleBody(draft);
      return isEdit
        ? putJson(`/api/rules/${encodeURIComponent(draft.name)}`, body)
        : postJson("/api/rules", { name: draft.name, ...body });
    },
    onSuccess: () => {
      toast.push({ kind: "ok", message: `${draft.name} saved` });
      onSaved();
      onClose();
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const preview = useMutation<{ findings: Finding[] }, ApiError, string>({
    mutationFn: (name) =>
      postJson<{ findings: Finding[] }>(
        `/api/rules/${encodeURIComponent(name)}/preview`,
      ),
    onSuccess: (d) => setFindings(d.findings),
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  // Auto-run preview when opened from a list row's Preview button.
  useEffect(() => {
    if (state?.mode === "edit" && state.autoPreview) {
      preview.mutate(state.rule.name);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [state]);

  function patch(p: Partial<RuleDraft>) {
    setDraft((d) => ({ ...d, ...p }));
  }
  function insertPlaceholder(ph: string) {
    patch({ line_template: draft.line_template + `{${ph}}` });
  }

  const placeholders: string[] =
    draft.family === "join" ? [...PLACEHOLDERS, "jdisplay"] : [...PLACEHOLDERS];

  const familyValid =
    draft.family === "anti_join"
      ? !!draft.anti_table &&
        !!draft.anti_join_source_column &&
        !!draft.anti_join_target_column &&
        // one aging mode: anti_date_column (anti side) or date_column (source)
        (!!draft.anti_date_column.trim() || !!draft.date_column) &&
        filtersValid(draft.anti_filters)
      : draft.family === "join"
      ? !!draft.join_table &&
        !!draft.join_source_column &&
        !!draft.join_target_column &&
        !!draft.join_display_column &&
        filtersValid(draft.join_filters)
      : true;

  const valid =
    (isEdit || SLUG_RE.test(draft.name)) &&
    !!draft.source_table &&
    !!draft.id_column &&
    (draft.family === "anti_join" || !!draft.date_column) &&
    familyValid &&
    !!draft.line_template &&
    (draft.thresholdMode === "days"
      ? draft.threshold_days !== "" && Number(draft.threshold_days) >= 0
      : !!draft.sla_ref) &&
    filtersValid(draft.filters);

  return (
    <Drawer
      open={open}
      onClose={onClose}
      title={editRule ? `Edit rule: ${editRule.name}` : "New rule"}
    >
      <div className="space-y-4">
        <div className="grid grid-cols-2 gap-3">
          <label className="block">
            <span className="text-xs text-ink-muted">name (slug)</span>
            <input
              className="input w-full mt-1 font-mono"
              value={draft.name}
              disabled={isEdit}
              onChange={(e) => patch({ name: e.target.value })}
            />
          </label>
          <label className="block">
            <span className="text-xs text-ink-muted">source_table (live)</span>
            <select
              className="input w-full mt-1 font-mono"
              value={draft.source_table}
              onChange={(e) => patch({ source_table: e.target.value })}
            >
              <option value="">— pick a table —</option>
              {tables.data?.tables.map((t) => (
                <option key={t.internal_name} value={t.internal_name}>
                  {t.internal_name}
                </option>
              ))}
            </select>
          </label>
          <label className="block">
            <span className="text-xs text-ink-muted">family</span>
            <select
              className="input w-full mt-1 font-mono"
              value={draft.family}
              onChange={(e) => patch({ family: e.target.value as RuleFamily })}
            >
              {FAMILIES.map((f) => (
                <option key={f} value={f}>
                  {f}
                </option>
              ))}
            </select>
          </label>
          <label className="block">
            <span className="text-xs text-ink-muted">description</span>
            <input
              className="input w-full mt-1"
              value={draft.description}
              onChange={(e) => patch({ description: e.target.value })}
            />
          </label>
        </div>

        <datalist id="rule-column-options">
          {columnOptions.map((c) => (
            <option key={c} value={c} />
          ))}
        </datalist>

        <div>
          <div className="text-xs text-ink-muted mb-1">Columns</div>
          <div className="grid grid-cols-2 gap-2">
            {(
              [
                ["id_column", true],
                // anti_join may keep its clock on the anti side instead
                ["date_column", draft.family !== "anti_join"],
                ["display_column", false],
                ["account_column", false],
                ["owner_column", false],
                ["extra_column", false],
                ["severity_column", false],
              ] as [keyof RuleDraft, boolean][]
            ).map(([field, required]) => (
              <label key={field} className="block">
                <span className="text-xs text-ink-muted font-mono">
                  {field}
                  {required ? " *" : ""}
                </span>
                <input
                  className="input w-full mt-1 font-mono text-xs"
                  list="rule-column-options"
                  value={draft[field] as string}
                  onChange={(e) => patch({ [field]: e.target.value } as Partial<RuleDraft>)}
                />
              </label>
            ))}
          </div>
        </div>

        <div>
          <div className="text-xs text-ink-muted mb-1">Filters</div>
          {draft.filters.length === 0 && (
            <div className="text-xs text-ink-muted mb-2">
              No filters — every row is considered.
            </div>
          )}
          <FilterRowsEditor
            filters={draft.filters}
            listId="rule-column-options"
            onChange={(filters) => patch({ filters })}
          />
        </div>

        {draft.family === "anti_join" && (
          <fieldset className="border border-border-loud rounded-lg p-3 space-y-3">
            <legend className="text-xs text-ink-muted px-1 font-mono">
              anti_join — source rows lacking a match
            </legend>
            <datalist id="rule-anti-column-options">
              {antiColumnOptions.map((c) => (
                <option key={c} value={c} />
              ))}
            </datalist>
            <div className="grid grid-cols-2 gap-2">
              <label className="block">
                <span className="text-xs text-ink-muted font-mono">anti_table *</span>
                <select
                  className="input w-full mt-1 font-mono text-xs"
                  value={draft.anti_table}
                  onChange={(e) => patch({ anti_table: e.target.value })}
                >
                  <option value="">— pick a table —</option>
                  {tables.data?.tables.map((t) => (
                    <option key={t.internal_name} value={t.internal_name}>
                      {t.internal_name}
                    </option>
                  ))}
                </select>
              </label>
              <label className="block">
                <span className="text-xs text-ink-muted font-mono">
                  anti_join_source_column *
                </span>
                <input
                  className="input w-full mt-1 font-mono text-xs"
                  list="rule-column-options"
                  value={draft.anti_join_source_column}
                  onChange={(e) =>
                    patch({ anti_join_source_column: e.target.value })
                  }
                />
              </label>
              <label className="block">
                <span className="text-xs text-ink-muted font-mono">
                  anti_join_target_column *
                </span>
                <input
                  className="input w-full mt-1 font-mono text-xs"
                  list="rule-anti-column-options"
                  value={draft.anti_join_target_column}
                  onChange={(e) =>
                    patch({ anti_join_target_column: e.target.value })
                  }
                />
              </label>
              <label className="block">
                <span className="text-xs text-ink-muted font-mono">
                  anti_date_column
                </span>
                <input
                  className="input w-full mt-1 font-mono text-xs"
                  list="rule-anti-column-options"
                  value={draft.anti_date_column}
                  onChange={(e) => patch({ anti_date_column: e.target.value })}
                />
              </label>
            </div>
            <div className="text-xs text-ink-muted">
              threshold applies to the anti side when set, else to the source date
            </div>
            <div>
              <div className="text-xs text-ink-muted mb-1">
                anti_filters (on the anti table)
              </div>
              <FilterRowsEditor
                filters={draft.anti_filters}
                listId="rule-anti-column-options"
                onChange={(anti_filters) => patch({ anti_filters })}
              />
            </div>
          </fieldset>
        )}

        {draft.family === "join" && (
          <fieldset className="border border-border-loud rounded-lg p-3 space-y-3">
            <legend className="text-xs text-ink-muted px-1 font-mono">
              join — source rows with a match
            </legend>
            <datalist id="rule-join-column-options">
              {joinColumnOptions.map((c) => (
                <option key={c} value={c} />
              ))}
            </datalist>
            <div className="grid grid-cols-2 gap-2">
              <label className="block">
                <span className="text-xs text-ink-muted font-mono">join_table *</span>
                <select
                  className="input w-full mt-1 font-mono text-xs"
                  value={draft.join_table}
                  onChange={(e) => patch({ join_table: e.target.value })}
                >
                  <option value="">— pick a table —</option>
                  {tables.data?.tables.map((t) => (
                    <option key={t.internal_name} value={t.internal_name}>
                      {t.internal_name}
                    </option>
                  ))}
                </select>
              </label>
              <label className="block">
                <span className="text-xs text-ink-muted font-mono">
                  join_source_column *
                </span>
                <input
                  className="input w-full mt-1 font-mono text-xs"
                  list="rule-column-options"
                  value={draft.join_source_column}
                  onChange={(e) => patch({ join_source_column: e.target.value })}
                />
              </label>
              <label className="block">
                <span className="text-xs text-ink-muted font-mono">
                  join_target_column *
                </span>
                <input
                  className="input w-full mt-1 font-mono text-xs"
                  list="rule-join-column-options"
                  value={draft.join_target_column}
                  onChange={(e) => patch({ join_target_column: e.target.value })}
                />
              </label>
              <label className="block">
                <span className="text-xs text-ink-muted font-mono">
                  join_display_column *
                </span>
                <input
                  className="input w-full mt-1 font-mono text-xs"
                  list="rule-join-column-options"
                  value={draft.join_display_column}
                  onChange={(e) => patch({ join_display_column: e.target.value })}
                />
              </label>
            </div>
            <div className="text-xs text-ink-muted">
              the first match&apos;s join_display_column renders as{" "}
              <span className="font-mono">{"{jdisplay}"}</span> in the template
            </div>
            <div>
              <div className="text-xs text-ink-muted mb-1">
                join_filters (on the join table)
              </div>
              <FilterRowsEditor
                filters={draft.join_filters}
                listId="rule-join-column-options"
                onChange={(join_filters) => patch({ join_filters })}
              />
            </div>
          </fieldset>
        )}

        <div>
          <div className="text-xs text-ink-muted mb-1">Threshold (exactly one)</div>
          <div className="flex items-center gap-3">
            <label className="flex items-center gap-1 text-xs cursor-pointer">
              <input
                type="radio"
                checked={draft.thresholdMode === "days"}
                onChange={() => patch({ thresholdMode: "days" })}
              />
              threshold_days
            </label>
            <input
              type="number"
              min={0}
              className="input w-24 font-mono text-xs disabled:opacity-40"
              disabled={draft.thresholdMode !== "days"}
              value={draft.threshold_days}
              onChange={(e) => patch({ threshold_days: e.target.value })}
            />
            <label className="flex items-center gap-1 text-xs cursor-pointer">
              <input
                type="radio"
                checked={draft.thresholdMode === "sla"}
                onChange={() => patch({ thresholdMode: "sla" })}
              />
              sla_ref
            </label>
            <select
              className="input flex-1 font-mono text-xs disabled:opacity-40"
              disabled={draft.thresholdMode !== "sla"}
              value={draft.sla_ref}
              onChange={(e) => patch({ sla_ref: e.target.value })}
            >
              <option value="">— pick an SLA —</option>
              {slas.data?.slas.map((s) => (
                <option key={s.name} value={s.name}>
                  {s.name}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="grid grid-cols-2 gap-3">
          <label className="flex items-center gap-2 text-xs cursor-pointer">
            <input
              type="checkbox"
              checked={draft.inclusive}
              onChange={(e) => patch({ inclusive: e.target.checked })}
            />
            inclusive (≥ instead of &gt;)
          </label>
          <label className="block">
            <span className="text-xs text-ink-muted">marker</span>
            <input
              className="input w-full mt-1 text-xs"
              value={draft.marker}
              onChange={(e) => patch({ marker: e.target.value })}
            />
          </label>
          <label className="flex items-center gap-2 text-xs cursor-pointer">
            <input
              type="checkbox"
              checked={draft.escalate}
              onChange={(e) => patch({ escalate: e.target.checked })}
            />
            escalate
          </label>
          <label className="block">
            <span className="text-xs text-ink-muted">
              escalate_values (comma-separated)
            </span>
            <input
              className="input w-full mt-1 font-mono text-xs disabled:opacity-40"
              disabled={!draft.escalate}
              value={draft.escalate_values}
              onChange={(e) => patch({ escalate_values: e.target.value })}
            />
          </label>
          <label className="block">
            <span className="text-xs text-ink-muted">entity_prefix</span>
            <input
              className="input w-full mt-1 font-mono text-xs"
              value={draft.entity_prefix}
              onChange={(e) => patch({ entity_prefix: e.target.value })}
            />
          </label>
          <label className="block">
            <span className="text-xs text-ink-muted">sort</span>
            <input
              type="number"
              className="input w-full mt-1 font-mono text-xs"
              value={draft.sort}
              onChange={(e) => patch({ sort: e.target.value })}
            />
          </label>
        </div>

        <div>
          <div className="text-xs text-ink-muted mb-1">line_template</div>
          <textarea
            className="input w-full font-mono text-xs"
            rows={3}
            value={draft.line_template}
            onChange={(e) => patch({ line_template: e.target.value })}
            placeholder="{display} ({account}) — {days} days overdue, owner {owner}"
          />
          <div className="flex flex-wrap gap-1 mt-1">
            <span className="text-[10px] text-ink-muted mr-1">insert:</span>
            {placeholders.map((ph) => (
              <button
                key={ph}
                type="button"
                onClick={() => insertPlaceholder(ph)}
                className="pill bg-accent/10 text-accent border border-accent/30 text-[10px] cursor-pointer"
              >
                {`{${ph}}`}
              </button>
            ))}
          </div>
        </div>

        <div className="flex justify-between items-center pt-2">
          {editRule ? (
            <button
              onClick={() => preview.mutate(editRule.name)}
              disabled={preview.isPending}
              className="btn-ghost disabled:opacity-40"
            >
              {preview.isPending ? "Previewing…" : "Preview findings"}
            </button>
          ) : (
            <span className="text-xs text-ink-muted">
              Save the rule first to preview findings.
            </span>
          )}
          <button
            onClick={() => save.mutate()}
            disabled={!valid || save.isPending}
            className="btn-primary disabled:opacity-40 disabled:cursor-not-allowed"
          >
            {save.isPending ? "Saving…" : isEdit ? "Save changes" : "Create rule"}
          </button>
        </div>

        {isEdit && findings !== null && (
          <div>
            <div className="text-xs uppercase tracking-widest text-ink-muted mb-2">
              Preview — {findings.length} finding{findings.length === 1 ? "" : "s"}
              <span className="normal-case tracking-normal">
                {" "}
                (as of the current data; no nudges sent)
              </span>
            </div>
            {findings.length === 0 && (
              <div className="text-sm text-ink-muted">
                Nothing matches this rule right now.
              </div>
            )}
            {findings.length > 0 && (
              <ul className="space-y-2">
                {findings.map((f, i) => (
                  <li key={`${f.entity_key}-${i}`} className="card p-3">
                    <div className="flex items-center justify-between gap-2 mb-1">
                      <span className="font-mono text-xs text-ink-secondary truncate">
                        {f.entity_key}
                      </span>
                      <span className="flex items-center gap-2 shrink-0">
                        {f.days != null && (
                          <span className="font-mono text-xs text-ink-muted">
                            {f.days}d
                          </span>
                        )}
                        {f.escalation && (
                          <span className="pill bg-danger/15 text-danger border border-danger/30 text-[10px]">
                            escalation
                          </span>
                        )}
                      </span>
                    </div>
                    <div className="text-sm text-ink-primary">{f.line}</div>
                    {f.owner_email && (
                      <div className="text-xs text-ink-muted mt-1 font-mono">
                        → {f.owner_email}
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>
    </Drawer>
  );
}

// ─── shared filter-rows editor (source / anti / join filter lists) ────

function FilterRowsEditor({
  filters,
  listId,
  onChange,
}: {
  filters: FilterDraft[];
  listId: string;
  onChange: (filters: FilterDraft[]) => void;
}) {
  function patchAt(i: number, p: Partial<FilterDraft>) {
    onChange(filters.map((f, j) => (j === i ? { ...f, ...p } : f)));
  }
  return (
    <>
      {filters.map((f, i) => {
        const noValue = f.op === "is_null" || f.op === "is_not_null";
        return (
          <div key={i} className="flex gap-2 mb-2 items-center">
            <input
              className="input flex-1 font-mono text-xs"
              placeholder="column"
              list={listId}
              value={f.column}
              onChange={(e) => patchAt(i, { column: e.target.value })}
            />
            <select
              className="input w-32 text-xs"
              value={f.op}
              onChange={(e) => patchAt(i, { op: e.target.value as FilterOp })}
            >
              {FILTER_OPS.map((op) => (
                <option key={op} value={op}>
                  {op}
                </option>
              ))}
            </select>
            <input
              className="input flex-1 font-mono text-xs disabled:opacity-40"
              placeholder={
                noValue
                  ? "—"
                  : f.op === "in" || f.op === "not_in"
                  ? "v1, v2, …"
                  : "value"
              }
              disabled={noValue}
              value={noValue ? "" : f.value}
              onChange={(e) => patchAt(i, { value: e.target.value })}
            />
            <button
              onClick={() => onChange(filters.filter((_, j) => j !== i))}
              className="btn-ghost text-xs"
            >
              ×
            </button>
          </div>
        );
      })}
      <button
        onClick={() => onChange([...filters, { column: "", op: "eq", value: "" }])}
        className="btn-ghost text-xs"
      >
        + Add filter
      </button>
    </>
  );
}
