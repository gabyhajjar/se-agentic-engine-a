import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import {
  Card,
  ErrorBanner,
  PageTitle,
  Skeleton,
} from "../components/Card";
import { Drawer } from "../components/Drawer";
import { EngineSelect } from "../components/EngineSelect";
import { ProjectChip } from "../components/ProjectChip";
import { useToast } from "../components/Toast";
import {
  deleteJson,
  fetchJson,
  patchJson,
  postJson,
  putJson,
  type ApiError,
} from "../lib/api";
import {
  projectFromSlug,
  projectFullName,
  type ProjectLabel,
} from "../lib/engines";

type ColumnSpec = {
  name: string;
  sql_type: "TEXT" | "BIGINT" | "NUMERIC" | "BOOLEAN" | "DATE" | "TIMESTAMPTZ";
  nullable: boolean;
  source_header: string;
};

type TableRow = {
  internal_name: string;
  sharepoint_file_id: string;
  sharepoint_path: string;
  sheet_name: string;
  pk_column: string;
  columns: ColumnSpec[];
  last_seen_etag: string | null;
  last_synced_at: string | null;
  status: "pending" | "live" | "disabled";
  created_at: string | null;
  confirmed_at: string | null;
  engine?: string | null;
};

// Structure editor (v0.3 contract) — registry column entries with rule fields.
type StructCol = {
  name: string;
  sql_type: ColumnSpec["sql_type"];
  nullable: boolean;
  source_header: string;
  taxonomy?: string | null;
  key?: string | null;
  format?: string | null;
  multi_value?: boolean | null;
  ref?: string | null;
};

type StructureResponse = {
  columns: StructCol[];
  pk_column: string;
  status: string;
  engine: string | null;
};

type Candidate = {
  id: string;
  name: string;
  path: string;
  size: number | null;
  last_modified: string | null;
  already_registered: boolean;
  registered_as: string | null;
};

type InferredColumn = ColumnSpec & { sample_values: string[] };

type InferResponse = {
  sheet_name: string;
  sheet_names: string[];
  row_count: number;
  detected_pk: string | null;
  columns: InferredColumn[];
};

const SQL_TYPES: ColumnSpec["sql_type"][] = [
  "TEXT",
  "BIGINT",
  "NUMERIC",
  "BOOLEAN",
  "DATE",
  "TIMESTAMPTZ",
];

export function TablesPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const [statusFilter, setStatusFilter] = useState<string>("");
  const [wizardOpen, setWizardOpen] = useState(false);
  const [sheetWizardOpen, setSheetWizardOpen] = useState(false);
  const [structureOf, setStructureOf] = useState<string | null>(null);

  const list = useQuery<{ tables: TableRow[] }, ApiError>({
    queryKey: ["tables", statusFilter],
    queryFn: () =>
      fetchJson<{ tables: TableRow[] }>(
        statusFilter ? `/api/tables?status=${statusFilter}` : "/api/tables",
      ),
  });

  const confirm = useMutation<unknown, ApiError, string>({
    mutationFn: (name) => postJson(`/api/tables/${encodeURIComponent(name)}/confirm`),
    onSuccess: (_d, name) => {
      toast.push({ kind: "ok", message: `${name} → live` });
      qc.invalidateQueries({ queryKey: ["tables"] });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });
  const disable = useMutation<unknown, ApiError, string>({
    mutationFn: (name) => postJson(`/api/tables/${encodeURIComponent(name)}/disable`),
    onSuccess: (_d, name) => {
      toast.push({ kind: "ok", message: `${name} disabled` });
      qc.invalidateQueries({ queryKey: ["tables"] });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });
  const pollNow = useMutation<unknown, ApiError, string>({
    mutationFn: (name) => postJson(`/api/tables/${encodeURIComponent(name)}/poll-now`),
    onSuccess: (_d, name) => toast.push({ kind: "ok", message: `${name} poll triggered` }),
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });
  const reingest = useMutation<unknown, ApiError, string>({
    mutationFn: (name) => postJson(`/api/tables/${encodeURIComponent(name)}/reingest`),
    onSuccess: (_d, name) => toast.push({ kind: "ok", message: `${name} reingest queued` }),
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });
  const enable = useMutation<{ status: string }, ApiError, string>({
    mutationFn: (name) => postJson(`/api/tables/${encodeURIComponent(name)}/enable`),
    onSuccess: (d, name) => {
      toast.push({ kind: "ok", message: `${name} re-enabled → ${d.status}` });
      qc.invalidateQueries({ queryKey: ["tables"] });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  return (
    <>
      <PageTitle title="Tables" hint="Registry + sync controls." />
      <div className="flex items-center justify-between gap-3 mb-4">
        <div className="flex items-center gap-2">
          <label htmlFor="status" className="text-xs text-ink-muted">
            Status:
          </label>
          <select
            id="status"
            className="input"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
          >
            <option value="">All</option>
            <option value="pending">Pending</option>
            <option value="live">Live</option>
            <option value="disabled">Disabled</option>
          </select>
        </div>
        <div className="flex items-center gap-2">
          <button onClick={() => setSheetWizardOpen(true)} className="btn-ghost">
            + New sheet
          </button>
          <button onClick={() => setWizardOpen(true)} className="btn-primary">
            + Register table
          </button>
        </div>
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
      {list.data && list.data.tables.length === 0 && (
        <Card>
          <div className="text-center py-8 text-ink-muted">
            <div className="text-sm mb-3">No tables registered.</div>
            <button onClick={() => setWizardOpen(true)} className="btn-primary">
              Register your first table
            </button>
          </div>
        </Card>
      )}
      {list.data && list.data.tables.length > 0 && (
        <div className="flex flex-col gap-4">
          {groupByProject(list.data.tables).map((g) => (
            <Card key={g.key}>
              <div className="mb-2 flex items-baseline gap-2.5 flex-wrap">
                {g.project ? (
                  <>
                    <ProjectChip project={g.project} />
                    <span className="text-sm font-medium text-ink-primary">
                      {g.project.num === 0
                        ? "Other — unrecognized project tag"
                        : `Project ${g.project.num} — ${projectFullName(g.project.num)}`}
                    </span>
                  </>
                ) : (
                  <span className="text-sm font-medium text-ink-muted">
                    Unassigned — no project tag
                  </span>
                )}
                <span className="text-xs text-ink-muted">
                  {g.tables.length} table{g.tables.length === 1 ? "" : "s"}
                </span>
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="text-xs uppercase tracking-wider text-ink-muted">
                      <th className="text-left py-2 pr-4">Name</th>
                      <th className="text-left py-2 pr-4">Status</th>
                      <th className="text-left py-2 pr-4">PK column</th>
                      <th className="text-left py-2 pr-4">Cols</th>
                      <th className="text-left py-2 pr-4">Last synced</th>
                      <th className="text-right py-2">Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {g.tables.map((t) => (
                      <tr
                        key={t.internal_name}
                        className="border-t border-border-subtle/40"
                      >
                        <td className="py-2 pr-4 font-mono">
                          {t.internal_name}
                          {g.project?.num === 0 && t.engine && (
                            <span className="ml-2 text-[10px] text-ink-muted">
                              {t.engine}
                            </span>
                          )}
                        </td>
                    <td className="py-2 pr-4">
                      <StatusPill status={t.status} />
                    </td>
                    <td className="py-2 pr-4 font-mono text-xs">
                      {t.pk_column}
                    </td>
                    <td className="py-2 pr-4 text-ink-secondary">
                      {t.columns.length}
                    </td>
                    <td className="py-2 pr-4 text-xs text-ink-muted">
                      {t.last_synced_at
                        ? new Date(t.last_synced_at).toLocaleString()
                        : "—"}
                    </td>
                    <td className="py-2 text-right whitespace-nowrap">
                      {t.status === "pending" && (
                        <button
                          onClick={() => confirm.mutate(t.internal_name)}
                          className="btn-primary mr-1"
                        >
                          Confirm
                        </button>
                      )}
                      {t.status === "live" && (
                        <>
                          <button
                            onClick={() => setStructureOf(t.internal_name)}
                            className="btn-ghost mr-1"
                          >
                            Structure
                          </button>
                          <button
                            onClick={() => pollNow.mutate(t.internal_name)}
                            className="btn-ghost mr-1"
                          >
                            Poll
                          </button>
                          <button
                            onClick={() => reingest.mutate(t.internal_name)}
                            className="btn-ghost mr-1"
                          >
                            Reingest
                          </button>
                        </>
                      )}
                      {t.status !== "disabled" && (
                        <button
                          onClick={() => disable.mutate(t.internal_name)}
                          className="btn-danger"
                        >
                          Disable
                        </button>
                      )}
                      {t.status === "disabled" && (
                        <button
                          onClick={() => enable.mutate(t.internal_name)}
                          className="btn-primary"
                        >
                          Re-enable
                        </button>
                      )}
                    </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>
          ))}
        </div>
      )}

      <RegisterWizard
        open={wizardOpen}
        onClose={() => setWizardOpen(false)}
        onRegistered={() => {
          qc.invalidateQueries({ queryKey: ["tables"] });
        }}
      />

      <NewSheetWizard
        open={sheetWizardOpen}
        onClose={() => setSheetWizardOpen(false)}
        onCreated={() => {
          qc.invalidateQueries({ queryKey: ["tables"] });
        }}
      />

      <StructureDrawer
        table={structureOf}
        onClose={() => setStructureOf(null)}
      />
    </>
  );
}

function StatusPill({ status }: { status: TableRow["status"] }) {
  if (status === "live") return <span className="pill-live">live</span>;
  if (status === "pending") return <span className="pill-pending">pending</span>;
  return <span className="pill-disabled">disabled</span>;
}

function RegisterWizard({
  open,
  onClose,
  onRegistered,
}: {
  open: boolean;
  onClose: () => void;
  onRegistered: () => void;
}) {
  const toast = useToast();
  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [selected, setSelected] = useState<Candidate | null>(null);
  const [internalName, setInternalName] = useState("");
  const [sheetName, setSheetName] = useState("Sheet1");
  const [sheetNames, setSheetNames] = useState<string[]>([]);
  const [pkColumn, setPkColumn] = useState("");
  const [columns, setColumns] = useState<ColumnSpec[]>([]);
  const [createPk, setCreatePk] = useState(false);
  const [newPkName, setNewPkName] = useState("id");
  const [engine, setEngine] = useState("");
  const [inferredRowCount, setInferredRowCount] = useState<number | null>(null);
  const [samplesByHeader, setSamplesByHeader] = useState<Record<string, string[]>>(
    {},
  );

  const candidates = useQuery<{ candidates: Candidate[] }, ApiError>({
    queryKey: ["candidates"],
    queryFn: () => fetchJson<{ candidates: Candidate[] }>("/api/tables/_candidates"),
    enabled: open && step === 1,
  });

  const infer = useQuery<InferResponse, ApiError>({
    queryKey: ["infer", selected?.id, sheetName],
    queryFn: () =>
      fetchJson<InferResponse>(
        `/api/tables/_infer?file_id=${encodeURIComponent(selected!.id)}` +
          (sheetName ? `&sheet_name=${encodeURIComponent(sheetName)}` : ""),
      ),
    enabled: open && step === 2 && !!selected,
    staleTime: 60_000,
  });

  // When inference returns, seed the form. Subsequent edits are admin-driven.
  useEffect(() => {
    if (!infer.data) return;
    setColumns(
      infer.data.columns.map((c) => ({
        name: c.name,
        sql_type: c.sql_type,
        nullable: c.nullable,
        source_header: c.source_header,
      })),
    );
    setSheetNames(infer.data.sheet_names);
    if (infer.data.sheet_name && infer.data.sheet_name !== sheetName) {
      setSheetName(infer.data.sheet_name);
    }
    setInferredRowCount(infer.data.row_count);
    setSamplesByHeader(
      Object.fromEntries(
        infer.data.columns.map((c) => [c.source_header, c.sample_values]),
      ),
    );
    if (infer.data.detected_pk) {
      setPkColumn(infer.data.detected_pk);
      setCreatePk(false);
    } else {
      // No PK in the file — default to the create-in-SP path with `id`.
      setCreatePk(true);
      setPkColumn(newPkName);
    }
    // We intentionally key only on infer.data so editing columns in the
    // table below doesn't re-seed and clobber the admin's edits.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [infer.data]);

  // The "create PK in SharePoint" toggle synthesizes a column row at the
  // top of the list and pins the pk_column dropdown to it.
  useEffect(() => {
    if (createPk) {
      setPkColumn(newPkName);
      setColumns((cs) => {
        const exists = cs.find((c) => c.name === newPkName);
        if (exists) return cs;
        return [
          {
            name: newPkName,
            source_header: newPkName,
            sql_type: "BIGINT",
            nullable: false,
          },
          ...cs,
        ];
      });
    } else {
      // Remove the synthesized row if it's still the auto-created BIGINT
      // sequential PK and the admin un-ticked the box.
      setColumns((cs) => cs.filter((c) => c.name !== newPkName || c.sql_type !== "BIGINT"));
      if (pkColumn === newPkName) setPkColumn("");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [createPk, newPkName]);

  const create = useMutation<unknown, ApiError, void>({
    mutationFn: () =>
      postJson("/api/tables", {
        internal_name: internalName,
        sharepoint_file_id: selected!.id,
        sharepoint_path: selected!.path,
        sheet_name: sheetName,
        pk_column: pkColumn,
        columns,
        create_pk_in_sharepoint: createPk,
        pk_fill: "sequential_int",
        ...(engine.trim() ? { engine: engine.trim() } : {}),
      }),
    onSuccess: () => {
      toast.push({ kind: "ok", message: `${internalName} registered (pending)` });
      onRegistered();
      reset();
      onClose();
    },
    onError: (e) =>
      toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  function reset() {
    setStep(1);
    setSelected(null);
    setInternalName("");
    setSheetName("Sheet1");
    setSheetNames([]);
    setPkColumn("");
    setColumns([]);
    setCreatePk(false);
    setNewPkName("id");
    setEngine("");
    setInferredRowCount(null);
    setSamplesByHeader({});
  }

  function pick(c: Candidate) {
    if (c.already_registered) return;
    setSelected(c);
    setInternalName(slugify(c.name));
    setStep(2);
  }

  function addColumn() {
    setColumns([
      ...columns,
      { name: "", sql_type: "TEXT", nullable: true, source_header: "" },
    ]);
  }
  function rmColumn(i: number) {
    const target = columns[i];
    // If the admin removes the synthesized PK row, also un-tick the box
    // so the two pieces of state stay in sync.
    if (createPk && target && target.name === newPkName) {
      setCreatePk(false);
    }
    setColumns(columns.filter((_, j) => j !== i));
  }
  function patchColumn(i: number, p: Partial<ColumnSpec>) {
    setColumns(columns.map((c, j) => (j === i ? { ...c, ...p } : c)));
  }

  const columnsValid = useMemo(() => {
    if (columns.length === 0) return false;
    if (columns.some((c) => !c.name)) return false;
    const names = new Set(columns.map((c) => c.name));
    if (names.size !== columns.length) return false;
    return true;
  }, [columns]);

  return (
    <Drawer
      open={open}
      onClose={() => {
        reset();
        onClose();
      }}
      title="Register table"
    >
      <ol className="flex gap-2 mb-4 text-xs">
        {[1, 2, 3].map((n) => (
          <li
            key={n}
            className={`pill ${
              step === n
                ? "bg-accent/15 text-accent border border-accent/30"
                : step > n
                ? "bg-success/10 text-success border border-success/30"
                : "bg-bg-raised text-ink-muted border border-border-subtle/40"
            }`}
          >
            Step {n}
          </li>
        ))}
      </ol>

      {step === 1 && (
        <>
          <h3 className="text-sm font-medium mb-2">Pick a SharePoint file</h3>
          {candidates.isLoading && <Skeleton className="h-24" />}
          {candidates.isError && (
            <ErrorBanner code={candidates.error.code} message={candidates.error.message} />
          )}
          {candidates.data && (
            <ul className="divide-y divide-border-subtle/40">
              {candidates.data.candidates.map((c) => (
                <li key={c.id}>
                  <button
                    disabled={c.already_registered}
                    onClick={() => pick(c)}
                    className={`block w-full text-left py-2 px-2 rounded -mx-2 ${
                      c.already_registered
                        ? "opacity-40 cursor-not-allowed"
                        : "hover:bg-bg-raised/60"
                    }`}
                  >
                    <div className="flex items-baseline justify-between gap-3">
                      <span className="font-medium text-ink-primary truncate">
                        {c.name}
                      </span>
                      {c.already_registered && (
                        <span className="text-[10px] text-ink-muted shrink-0">
                          registered as {c.registered_as}
                        </span>
                      )}
                    </div>
                    <div className="text-xs text-ink-muted truncate">
                      {c.path}
                    </div>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </>
      )}

      {step === 2 && selected && (
        <>
          <h3 className="text-sm font-medium mb-3">Schema</h3>

          {infer.isLoading && (
            <div className="card mb-3 p-3 text-xs text-ink-muted">
              Inferring schema from{" "}
              <span className="font-mono">{selected.name}</span>…
            </div>
          )}
          {infer.isError && (
            <div className="mb-3">
              <ErrorBanner
                code={infer.error.code}
                message={infer.error.message}
              />
            </div>
          )}
          {infer.data && (
            <div className="card mb-3 p-3 text-xs text-ink-muted flex items-center justify-between gap-3">
              <span>
                Inferred from{" "}
                <span className="font-mono text-ink-secondary">
                  {inferredRowCount ?? "—"}
                </span>{" "}
                data rows ·{" "}
                <span className="font-mono text-ink-secondary">
                  {infer.data.columns.length}
                </span>{" "}
                columns
              </span>
              <button
                onClick={() => infer.refetch()}
                className="btn-ghost text-xs"
              >
                Re-infer
              </button>
            </div>
          )}

          {infer.data && (
            <label className="card mb-3 p-3 flex items-start gap-2 cursor-pointer">
              <input
                type="checkbox"
                className="mt-[2px]"
                checked={createPk}
                onChange={(e) => setCreatePk(e.target.checked)}
              />
              <div className="text-xs">
                <div className="text-ink-primary">
                  {infer.data.detected_pk === null ? (
                    <>No primary-key column found in this file.</>
                  ) : (
                    <>
                      Inference suggested{" "}
                      <span className="font-mono text-accent">
                        {infer.data.detected_pk}
                      </span>{" "}
                      as the primary key — override?
                    </>
                  )}
                </div>
                <div className="text-ink-muted mt-1">
                  Add a column{" "}
                  <input
                    className="input inline-block w-24 text-xs font-mono py-0.5"
                    value={newPkName}
                    onChange={(e) =>
                      setNewPkName(
                        e.target.value.trim().toLowerCase() || "id",
                      )
                    }
                    onClick={(e) => e.stopPropagation()}
                    disabled={!createPk}
                  />{" "}
                  to the SharePoint workbook (
                  <span className="font-mono">BIGINT</span>, backfilled{" "}
                  <span className="font-mono">1..N</span>) and use it as the
                  primary key.
                </div>
              </div>
            </label>
          )}

          <div className="grid grid-cols-2 gap-3 mb-4">
            <label className="block">
              <span className="text-xs text-ink-muted">internal_name</span>
              <input
                className="input w-full mt-1 font-mono"
                value={internalName}
                onChange={(e) => setInternalName(e.target.value)}
              />
            </label>
            <label className="block">
              <span className="text-xs text-ink-muted">sheet_name</span>
              {sheetNames.length > 1 ? (
                <select
                  className="input w-full mt-1 font-mono"
                  value={sheetName}
                  onChange={(e) => setSheetName(e.target.value)}
                >
                  {sheetNames.map((s) => (
                    <option key={s} value={s}>
                      {s}
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  className="input w-full mt-1"
                  value={sheetName}
                  onChange={(e) => setSheetName(e.target.value)}
                />
              )}
            </label>
            <label className="block col-span-2">
              <span className="text-xs text-ink-muted">
                project — which portfolio engine owns this table
              </span>
              <div className="mt-1">
                <EngineSelect value={engine} onChange={setEngine} />
              </div>
            </label>
            <label className="block col-span-2">
              <span className="text-xs text-ink-muted">pk_column</span>
              <select
                className="input w-full mt-1 font-mono"
                value={pkColumn}
                onChange={(e) => setPkColumn(e.target.value)}
                disabled={columns.length === 0}
              >
                <option value="">
                  {columns.length === 0
                    ? "— infer columns first —"
                    : "— pick a column —"}
                </option>
                {columns
                  .filter((c) => c.name)
                  .map((c) => (
                    <option key={c.name} value={c.name}>
                      {c.name}
                      {c.name === newPkName && createPk ? "  (new, in SP)" : ""}
                    </option>
                  ))}
              </select>
            </label>
          </div>

          <div className="text-xs text-ink-muted mb-1">Columns</div>
          <table className="w-full text-xs mb-3">
            <thead>
              <tr className="text-ink-muted">
                <th className="text-left py-1 pr-2">Name</th>
                <th className="text-left py-1 pr-2">Type</th>
                <th className="text-left py-1 pr-2">Source header</th>
                <th className="text-left py-1 pr-2">Sample</th>
                <th className="text-left py-1 pr-2">Nullable</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {columns.map((c, i) => (
                <tr key={i}>
                  <td className="py-1 pr-2">
                    <input
                      className="input w-full font-mono text-xs"
                      value={c.name}
                      onChange={(e) => patchColumn(i, { name: e.target.value })}
                    />
                  </td>
                  <td className="py-1 pr-2">
                    <select
                      className="input w-full text-xs"
                      value={c.sql_type}
                      onChange={(e) =>
                        patchColumn(i, {
                          sql_type: e.target.value as ColumnSpec["sql_type"],
                        })
                      }
                    >
                      {SQL_TYPES.map((t) => (
                        <option key={t} value={t}>
                          {t}
                        </option>
                      ))}
                    </select>
                  </td>
                  <td className="py-1 pr-2">
                    <input
                      className="input w-full text-xs"
                      value={c.source_header}
                      onChange={(e) =>
                        patchColumn(i, { source_header: e.target.value })
                      }
                    />
                  </td>
                  <td className="py-1 pr-2 font-mono text-[10.5px] text-ink-muted">
                    <div
                      className="truncate"
                      style={{ maxWidth: 180 }}
                      title={(samplesByHeader[c.source_header] ?? []).join(" · ")}
                    >
                      {(samplesByHeader[c.source_header] ?? []).slice(0, 3).join(" · ") || "—"}
                    </div>
                  </td>
                  <td className="py-1 pr-2 text-center">
                    <input
                      type="checkbox"
                      checked={c.nullable}
                      onChange={(e) =>
                        patchColumn(i, { nullable: e.target.checked })
                      }
                    />
                  </td>
                  <td className="py-1 text-right">
                    {columns.length > 1 && (
                      <button onClick={() => rmColumn(i)} className="btn-ghost text-xs">
                        ×
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <button onClick={addColumn} className="btn-ghost text-xs mb-4">
            + Add column
          </button>
          <div className="flex justify-between">
            <button onClick={() => setStep(1)} className="btn-ghost">
              ← Back
            </button>
            <button
              disabled={!internalName || !pkColumn || !columnsValid}
              onClick={() => setStep(3)}
              className="btn-primary disabled:opacity-40 disabled:cursor-not-allowed"
            >
              Review →
            </button>
          </div>
        </>
      )}

      {step === 3 && selected && (
        <>
          <h3 className="text-sm font-medium mb-3">Review</h3>
          <pre className="card p-3 text-xs font-mono whitespace-pre-wrap overflow-auto">
{JSON.stringify(
  {
    internal_name: internalName,
    sharepoint_file_id: selected.id,
    sharepoint_path: selected.path,
    sheet_name: sheetName,
    engine: engine.trim() || undefined,
    pk_column: pkColumn,
    create_pk_in_sharepoint: createPk,
    pk_fill: createPk ? "sequential_int" : undefined,
    columns,
  },
  null,
  2,
)}
          </pre>
          <div className="flex justify-between mt-4">
            <button onClick={() => setStep(2)} className="btn-ghost">
              ← Back
            </button>
            <button
              onClick={() => create.mutate()}
              disabled={create.isPending}
              className="btn-primary disabled:opacity-40"
            >
              {create.isPending ? "Registering…" : "Register"}
            </button>
          </div>
        </>
      )}
    </Drawer>
  );
}

type ProjectGroup = {
  key: string;
  project: ProjectLabel | null; // null = table has no engine tag
  tables: TableRow[];
};

/** Group registry rows under their portfolio project (parsed from the engine
 * slug's leading number). Projects sort 1..10, then "Other" (unrecognized
 * slug), then "Unassigned" (no tag) last. */
function groupByProject(tables: TableRow[]): ProjectGroup[] {
  const groups = new Map<number, ProjectGroup>();
  for (const t of tables) {
    const slug = (t.engine ?? "").trim();
    const project = slug ? projectFromSlug(slug) : null;
    const num = project ? project.num : -1;
    let g = groups.get(num);
    if (!g) {
      g = { key: String(num), project, tables: [] };
      groups.set(num, g);
    }
    g.tables.push(t);
  }
  const rank = (n: number) => (n === -1 ? 1001 : n === 0 ? 1000 : n);
  return [...groups.entries()]
    .sort(([a], [b]) => rank(a) - rank(b))
    .map(([, g]) => g);
}

function slugify(s: string): string {
  return s
    .toLowerCase()
    .replace(/\.[^.]+$/, "")
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_|_$/g, "")
    .slice(0, 48);
}

// ─── Structure drawer (v0.3: live-table column editor) ────────────────

function StructureDrawer({
  table,
  onClose,
}: {
  table: string | null;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const open = !!table;
  const [editingCol, setEditingCol] = useState<string | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const [engineDraft, setEngineDraft] = useState<string | null>(null);

  const structure = useQuery<StructureResponse, ApiError>({
    queryKey: ["table-structure", table],
    queryFn: () =>
      fetchJson<StructureResponse>(
        `/api/tables/${encodeURIComponent(table!)}/columns`,
      ),
    enabled: open,
  });

  const taxonomies = useQuery<{ taxonomies: Record<string, unknown[]> }, ApiError>({
    queryKey: ["taxonomies"],
    queryFn: () =>
      fetchJson<{ taxonomies: Record<string, unknown[]> }>("/api/taxonomies"),
    enabled: open,
  });
  const dictKeys = useQuery<{ keys: { name: string }[] }, ApiError>({
    queryKey: ["dictionary-keys"],
    queryFn: () => fetchJson<{ keys: { name: string }[] }>("/api/dictionary/keys"),
    enabled: open,
  });

  const taxonomyNames = Object.keys(taxonomies.data?.taxonomies ?? {}).sort();
  const keyNames = (dictKeys.data?.keys ?? []).map((k) => k.name);

  function invalidate() {
    qc.invalidateQueries({ queryKey: ["table-structure", table] });
    qc.invalidateQueries({ queryKey: ["tables"] });
  }

  const setEngine = useMutation<unknown, ApiError, string>({
    mutationFn: (engine) =>
      patchJson(`/api/tables/${encodeURIComponent(table!)}`, { engine }),
    onSuccess: (_d, engine) => {
      invalidate();
      setEngineDraft(null);
      toast.push({ kind: "ok", message: `${table} tagged engine=${engine}` });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const retire = useMutation<unknown, ApiError, string>({
    mutationFn: (col) =>
      deleteJson(
        `/api/tables/${encodeURIComponent(table!)}/columns/${encodeURIComponent(col)}`,
      ),
    onSuccess: (_d, col) => {
      invalidate();
      toast.push({ kind: "ok", message: `${col} retired (DB + sheet preserved)` });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const engineValue =
    engineDraft !== null ? engineDraft : structure.data?.engine ?? "";

  return (
    <Drawer
      open={open}
      onClose={() => {
        setEditingCol(null);
        setAddOpen(false);
        setEngineDraft(null);
        onClose();
      }}
      title={table ? `Structure: ${table}` : ""}
    >
      {structure.isLoading && <Skeleton className="h-24" />}
      {structure.isError && (
        <ErrorBanner
          code={structure.error.code}
          message={structure.error.message}
        />
      )}
      {structure.data && (
        <>
          <div className="card p-3 mb-4 flex items-center gap-2">
            <span className="text-xs text-ink-muted shrink-0">project</span>
            <div className="flex-1">
              <EngineSelect value={engineValue} onChange={setEngineDraft} />
            </div>
            <button
              onClick={() => setEngine.mutate(engineValue.trim())}
              disabled={
                setEngine.isPending ||
                engineDraft === null ||
                engineDraft.trim() === (structure.data.engine ?? "")
              }
              className="btn-primary text-xs disabled:opacity-40"
            >
              {setEngine.isPending ? "Saving…" : "Save"}
            </button>
          </div>

          <div className="text-xs text-ink-muted mb-1">
            Columns · pk ={" "}
            <span className="font-mono text-ink-secondary">
              {structure.data.pk_column}
            </span>
          </div>
          <table className="w-full text-xs mb-2">
            <thead>
              <tr className="text-ink-muted">
                <th className="text-left py-1 pr-2">Name</th>
                <th className="text-left py-1 pr-2">Type</th>
                <th className="text-left py-1 pr-2">Source header</th>
                <th className="text-left py-1 pr-2">Rules</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {structure.data.columns.map((c) => (
                <ColumnStructRow
                  key={c.name}
                  table={table!}
                  col={c}
                  isPk={c.name === structure.data!.pk_column}
                  editing={editingCol === c.name}
                  onEdit={() =>
                    setEditingCol(editingCol === c.name ? null : c.name)
                  }
                  onSaved={() => {
                    setEditingCol(null);
                    invalidate();
                  }}
                  onRetire={() => {
                    if (
                      window.confirm(
                        `Retire column "${c.name}"? Ingest and writeback stop touching it; the DB column and sheet column are preserved.`,
                      )
                    )
                      retire.mutate(c.name);
                  }}
                  taxonomyNames={taxonomyNames}
                  keyNames={keyNames}
                />
              ))}
            </tbody>
          </table>

          {!addOpen && (
            <button onClick={() => setAddOpen(true)} className="btn-ghost text-xs">
              + Add column
            </button>
          )}
          {addOpen && (
            <AddColumnForm
              table={table!}
              existing={structure.data.columns}
              taxonomyNames={taxonomyNames}
              keyNames={keyNames}
              onDone={() => {
                setAddOpen(false);
                invalidate();
              }}
              onCancel={() => setAddOpen(false)}
            />
          )}
        </>
      )}
    </Drawer>
  );
}

function RuleChips({ col }: { col: StructCol }) {
  const chips: { label: string; title: string }[] = [];
  if (col.taxonomy) chips.push({ label: `tax:${col.taxonomy}`, title: "taxonomy rule" });
  if (col.key) chips.push({ label: `key:${col.key}`, title: "canonical key rule" });
  if (col.format) chips.push({ label: `fmt:${col.format}`, title: "format rule" });
  if (col.multi_value) chips.push({ label: "multi", title: "multi-value column" });
  if (col.ref) chips.push({ label: `ref:${col.ref}`, title: "reference rule" });
  if (chips.length === 0) return <span className="text-ink-muted">—</span>;
  return (
    <div className="flex flex-wrap gap-1">
      {chips.map((c) => (
        <span
          key={c.label}
          title={c.title}
          className="pill bg-accent/10 text-accent border border-accent/30 text-[10px]"
        >
          {c.label}
        </span>
      ))}
    </div>
  );
}

function ColumnStructRow({
  table,
  col,
  isPk,
  editing,
  onEdit,
  onSaved,
  onRetire,
  taxonomyNames,
  keyNames,
}: {
  table: string;
  col: StructCol;
  isPk: boolean;
  editing: boolean;
  onEdit: () => void;
  onSaved: () => void;
  onRetire: () => void;
  taxonomyNames: string[];
  keyNames: string[];
}) {
  const toast = useToast();
  const [draft, setDraft] = useState({
    source_header: col.source_header,
    taxonomy: col.taxonomy ?? "",
    key: col.key ?? "",
    format: col.format ?? "",
    multi_value: !!col.multi_value,
    ref: col.ref ?? "",
  });

  // Re-seed when entering edit mode for this column.
  const [seeded, setSeeded] = useState(false);
  if (editing && !seeded) {
    setSeeded(true);
    setDraft({
      source_header: col.source_header,
      taxonomy: col.taxonomy ?? "",
      key: col.key ?? "",
      format: col.format ?? "",
      multi_value: !!col.multi_value,
      ref: col.ref ?? "",
    });
  }
  if (!editing && seeded) setSeeded(false);

  const save = useMutation<unknown, ApiError, void>({
    mutationFn: () =>
      putJson(
        `/api/tables/${encodeURIComponent(table)}/columns/${encodeURIComponent(col.name)}`,
        {
          source_header: draft.source_header,
          taxonomy: draft.taxonomy || null,
          key: draft.key || null,
          format: draft.format || null,
          multi_value: draft.multi_value || null,
          ref: draft.ref || null,
        },
      ),
    onSuccess: () => {
      toast.push({ kind: "ok", message: `${col.name} updated` });
      onSaved();
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  return (
    <>
      <tr className="border-t border-border-subtle/40 align-top">
        <td className="py-1.5 pr-2 font-mono">
          {col.name}
          {isPk && <span className="pill-accent text-[9px] ml-1">pk</span>}
        </td>
        <td className="py-1.5 pr-2 font-mono text-ink-secondary">{col.sql_type}</td>
        <td className="py-1.5 pr-2 text-ink-secondary">{col.source_header}</td>
        <td className="py-1.5 pr-2">
          <RuleChips col={col} />
        </td>
        <td className="py-1.5 text-right whitespace-nowrap">
          <button onClick={onEdit} className="btn-ghost text-xs mr-1">
            {editing ? "Close" : "Edit"}
          </button>
          {!isPk && (
            <button onClick={onRetire} className="btn-danger text-xs">
              Retire
            </button>
          )}
        </td>
      </tr>
      {editing && (
        <tr>
          <td colSpan={5} className="bg-bg-raised/30 p-3">
            <div className="grid grid-cols-2 gap-2 mb-2">
              <label className="block">
                <span className="text-[10px] text-ink-muted">source_header</span>
                <input
                  className="input w-full mt-0.5 text-xs"
                  value={draft.source_header}
                  onChange={(e) =>
                    setDraft((d) => ({ ...d, source_header: e.target.value }))
                  }
                />
              </label>
              <label className="block">
                <span className="text-[10px] text-ink-muted">taxonomy</span>
                <select
                  className="input w-full mt-0.5 text-xs font-mono"
                  value={draft.taxonomy}
                  onChange={(e) =>
                    setDraft((d) => ({ ...d, taxonomy: e.target.value }))
                  }
                >
                  <option value="">— none —</option>
                  {taxonomyNames.map((t) => (
                    <option key={t} value={t}>
                      {t}
                    </option>
                  ))}
                </select>
              </label>
              <label className="block">
                <span className="text-[10px] text-ink-muted">key</span>
                <select
                  className="input w-full mt-0.5 text-xs font-mono"
                  value={draft.key}
                  onChange={(e) => setDraft((d) => ({ ...d, key: e.target.value }))}
                >
                  <option value="">— none —</option>
                  {keyNames.map((k) => (
                    <option key={k} value={k}>
                      {k}
                    </option>
                  ))}
                </select>
              </label>
              <label className="block">
                <span className="text-[10px] text-ink-muted">format</span>
                <input
                  className="input w-full mt-0.5 text-xs font-mono"
                  value={draft.format}
                  onChange={(e) =>
                    setDraft((d) => ({ ...d, format: e.target.value }))
                  }
                />
              </label>
              <label className="block">
                <span className="text-[10px] text-ink-muted">ref</span>
                <input
                  className="input w-full mt-0.5 text-xs font-mono"
                  value={draft.ref}
                  onChange={(e) => setDraft((d) => ({ ...d, ref: e.target.value }))}
                />
              </label>
              <label className="flex items-end gap-2 pb-1 cursor-pointer">
                <input
                  type="checkbox"
                  checked={draft.multi_value}
                  onChange={(e) =>
                    setDraft((d) => ({ ...d, multi_value: e.target.checked }))
                  }
                />
                <span className="text-xs text-ink-secondary">multi_value</span>
              </label>
            </div>
            <div className="flex justify-end">
              <button
                onClick={() => save.mutate()}
                disabled={save.isPending || !draft.source_header.trim()}
                className="btn-primary text-xs disabled:opacity-40"
              >
                {save.isPending ? "Saving…" : "Save column"}
              </button>
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

function AddColumnForm({
  table,
  existing,
  taxonomyNames,
  keyNames,
  onDone,
  onCancel,
}: {
  table: string;
  existing: StructCol[];
  taxonomyNames: string[];
  keyNames: string[];
  onDone: () => void;
  onCancel: () => void;
}) {
  const toast = useToast();
  const [name, setName] = useState("");
  const [sqlType, setSqlType] = useState<ColumnSpec["sql_type"]>("TEXT");
  const [sourceHeader, setSourceHeader] = useState("");
  const [taxonomy, setTaxonomy] = useState("");
  const [key, setKey] = useState("");
  const [format, setFormat] = useState("");
  const [multiValue, setMultiValue] = useState(false);

  const add = useMutation<unknown, ApiError, void>({
    mutationFn: () => {
      const body: Record<string, unknown> = {
        name: name.trim(),
        sql_type: sqlType,
        source_header: sourceHeader.trim(),
        nullable: true,
      };
      if (taxonomy) body.taxonomy = taxonomy;
      if (key) body.key = key;
      if (format) body.format = format;
      if (multiValue) body.multi_value = true;
      return postJson(`/api/tables/${encodeURIComponent(table)}/columns`, body);
    },
    onSuccess: () => {
      toast.push({
        kind: "ok",
        message: `${name.trim()} added (DDL + sheet header + registry)`,
      });
      onDone();
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const nameOk =
    /^[a-z0-9][a-z0-9_]{0,62}$/.test(name.trim()) &&
    !existing.some((c) => c.name === name.trim());
  const headerOk =
    sourceHeader.trim() !== "" &&
    !existing.some((c) => c.source_header === sourceHeader.trim());

  return (
    <div className="card p-3 mt-2">
      <div className="text-xs text-ink-muted mb-2">
        Add column — live table: runs DDL, adds the sheet header (empty fill),
        then records it in the registry. New columns are always nullable.
      </div>
      <div className="grid grid-cols-2 gap-2 mb-2">
        <label className="block">
          <span className="text-[10px] text-ink-muted">name (slug)</span>
          <input
            className="input w-full mt-0.5 font-mono text-xs"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        </label>
        <label className="block">
          <span className="text-[10px] text-ink-muted">sql_type</span>
          <select
            className="input w-full mt-0.5 text-xs"
            value={sqlType}
            onChange={(e) => setSqlType(e.target.value as ColumnSpec["sql_type"])}
          >
            {SQL_TYPES.map((t) => (
              <option key={t} value={t}>
                {t}
              </option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className="text-[10px] text-ink-muted">source_header</span>
          <input
            className="input w-full mt-0.5 text-xs"
            value={sourceHeader}
            onChange={(e) => setSourceHeader(e.target.value)}
          />
        </label>
        <label className="block">
          <span className="text-[10px] text-ink-muted">taxonomy (optional)</span>
          <select
            className="input w-full mt-0.5 text-xs font-mono"
            value={taxonomy}
            onChange={(e) => setTaxonomy(e.target.value)}
          >
            <option value="">— none —</option>
            {taxonomyNames.map((t) => (
              <option key={t} value={t}>
                {t}
              </option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className="text-[10px] text-ink-muted">key (optional)</span>
          <select
            className="input w-full mt-0.5 text-xs font-mono"
            value={key}
            onChange={(e) => setKey(e.target.value)}
          >
            <option value="">— none —</option>
            {keyNames.map((k) => (
              <option key={k} value={k}>
                {k}
              </option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className="text-[10px] text-ink-muted">format (optional)</span>
          <input
            className="input w-full mt-0.5 text-xs font-mono"
            value={format}
            onChange={(e) => setFormat(e.target.value)}
          />
        </label>
        <label className="flex items-center gap-2 cursor-pointer col-span-2">
          <input
            type="checkbox"
            checked={multiValue}
            onChange={(e) => setMultiValue(e.target.checked)}
          />
          <span className="text-xs text-ink-secondary">multi_value</span>
        </label>
      </div>
      {name !== "" && !nameOk && (
        <div className="text-xs text-warn mb-2">
          Name must be a unique lowercase slug.
        </div>
      )}
      {sourceHeader !== "" && !headerOk && (
        <div className="text-xs text-warn mb-2">
          Header must be non-empty and unique among this table's headers.
        </div>
      )}
      <div className="flex justify-end gap-2">
        <button onClick={onCancel} className="btn-ghost text-xs">
          Cancel
        </button>
        <button
          onClick={() => add.mutate()}
          disabled={!nameOk || !headerOk || add.isPending}
          className="btn-primary text-xs disabled:opacity-40"
        >
          {add.isPending ? "Adding…" : "Add column"}
        </button>
      </div>
    </div>
  );
}

// ─── New-sheet wizard (v0.3: POST /api/tables/sheets) ─────────────────

function NewSheetWizard({
  open,
  onClose,
  onCreated,
}: {
  open: boolean;
  onClose: () => void;
  onCreated: () => void;
}) {
  const toast = useToast();
  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [selected, setSelected] = useState<Candidate | null>(null);
  const [internalName, setInternalName] = useState("");
  const [sheetName, setSheetName] = useState("");
  const [engine, setEngine] = useState("");
  const [pkColumn, setPkColumn] = useState("id");
  const [pkStrategy, setPkStrategy] = useState<"natural" | "surrogate_seq">(
    "surrogate_seq",
  );
  const [columns, setColumns] = useState<ColumnSpec[]>([
    { name: "id", sql_type: "BIGINT", nullable: false, source_header: "id" },
  ]);

  const candidates = useQuery<{ candidates: Candidate[] }, ApiError>({
    queryKey: ["candidates"],
    queryFn: () => fetchJson<{ candidates: Candidate[] }>("/api/tables/_candidates"),
    enabled: open && step === 1,
  });

  const create = useMutation<unknown, ApiError, void>({
    mutationFn: () =>
      postJson("/api/tables/sheets", {
        sharepoint_file_id: selected!.id,
        sharepoint_path: selected!.path,
        sheet_name: sheetName,
        internal_name: internalName,
        ...(engine.trim() ? { engine: engine.trim() } : {}),
        pk_column: pkColumn,
        pk_strategy: pkStrategy,
        columns,
      }),
    onSuccess: () => {
      toast.push({
        kind: "ok",
        message: `${internalName} sheet created + registered (pending)`,
      });
      onCreated();
      reset();
      onClose();
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  function reset() {
    setStep(1);
    setSelected(null);
    setInternalName("");
    setSheetName("");
    setEngine("");
    setPkColumn("id");
    setPkStrategy("surrogate_seq");
    setColumns([
      { name: "id", sql_type: "BIGINT", nullable: false, source_header: "id" },
    ]);
  }

  function addColumn() {
    setColumns((cs) => [
      ...cs,
      { name: "", sql_type: "TEXT", nullable: true, source_header: "" },
    ]);
  }
  function rmColumn(i: number) {
    setColumns((cs) => cs.filter((_, j) => j !== i));
  }
  function patchColumn(i: number, p: Partial<ColumnSpec>) {
    setColumns((cs) => cs.map((c, j) => (j === i ? { ...c, ...p } : c)));
  }

  const columnsValid = useMemo(() => {
    if (columns.length === 0) return false;
    if (columns.some((c) => !c.name || !c.source_header)) return false;
    const names = new Set(columns.map((c) => c.name));
    if (names.size !== columns.length) return false;
    const headers = new Set(columns.map((c) => c.source_header));
    if (headers.size !== columns.length) return false;
    return true;
  }, [columns]);

  const pkOk = columns.some((c) => c.name === pkColumn);

  return (
    <Drawer
      open={open}
      onClose={() => {
        reset();
        onClose();
      }}
      title="New sheet"
    >
      <ol className="flex gap-2 mb-4 text-xs">
        {[1, 2, 3].map((n) => (
          <li
            key={n}
            className={`pill ${
              step === n
                ? "bg-accent/15 text-accent border border-accent/30"
                : step > n
                ? "bg-success/10 text-success border border-success/30"
                : "bg-bg-raised text-ink-muted border border-border-subtle/40"
            }`}
          >
            Step {n}
          </li>
        ))}
      </ol>

      {step === 1 && (
        <>
          <h3 className="text-sm font-medium mb-2">Pick a workbook</h3>
          <p className="text-xs text-ink-muted mb-3">
            A new sheet is added to the selected workbook — workbooks that
            already have registered sheets are fine.
          </p>
          {candidates.isLoading && <Skeleton className="h-24" />}
          {candidates.isError && (
            <ErrorBanner
              code={candidates.error.code}
              message={candidates.error.message}
            />
          )}
          {candidates.data && (
            <ul className="divide-y divide-border-subtle/40">
              {candidates.data.candidates.map((c) => (
                <li key={c.id}>
                  <button
                    onClick={() => {
                      setSelected(c);
                      setStep(2);
                    }}
                    className="block w-full text-left py-2 px-2 rounded -mx-2 hover:bg-bg-raised/60"
                  >
                    <div className="flex items-baseline justify-between gap-3">
                      <span className="font-medium text-ink-primary truncate">
                        {c.name}
                      </span>
                      {c.already_registered && (
                        <span className="text-[10px] text-ink-muted shrink-0">
                          has registered sheet: {c.registered_as}
                        </span>
                      )}
                    </div>
                    <div className="text-xs text-ink-muted truncate">{c.path}</div>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </>
      )}

      {step === 2 && selected && (
        <>
          <h3 className="text-sm font-medium mb-3">Sheet + schema</h3>
          <div className="grid grid-cols-2 gap-3 mb-4">
            <label className="block">
              <span className="text-xs text-ink-muted">sheet_name</span>
              <input
                className="input w-full mt-1"
                value={sheetName}
                onChange={(e) => {
                  setSheetName(e.target.value);
                  if (!internalName) setInternalName(slugify(e.target.value));
                }}
              />
            </label>
            <label className="block">
              <span className="text-xs text-ink-muted">internal_name</span>
              <input
                className="input w-full mt-1 font-mono"
                value={internalName}
                onChange={(e) => setInternalName(e.target.value)}
              />
            </label>
            <label className="block">
              <span className="text-xs text-ink-muted">
                project — which portfolio engine owns this table
              </span>
              <div className="mt-1">
                <EngineSelect value={engine} onChange={setEngine} />
              </div>
            </label>
            <label className="block">
              <span className="text-xs text-ink-muted">pk_strategy</span>
              <select
                className="input w-full mt-1 font-mono"
                value={pkStrategy}
                onChange={(e) =>
                  setPkStrategy(e.target.value as "natural" | "surrogate_seq")
                }
              >
                <option value="surrogate_seq">
                  surrogate_seq — server assigns ids
                </option>
                <option value="natural">natural — caller supplies the key</option>
              </select>
            </label>
            <label className="block col-span-2">
              <span className="text-xs text-ink-muted">pk_column</span>
              <select
                className="input w-full mt-1 font-mono"
                value={pkColumn}
                onChange={(e) => setPkColumn(e.target.value)}
              >
                <option value="">— pick a column —</option>
                {columns
                  .filter((c) => c.name)
                  .map((c) => (
                    <option key={c.name} value={c.name}>
                      {c.name}
                    </option>
                  ))}
              </select>
            </label>
          </div>

          <div className="text-xs text-ink-muted mb-1">Columns</div>
          <table className="w-full text-xs mb-3">
            <thead>
              <tr className="text-ink-muted">
                <th className="text-left py-1 pr-2">Name</th>
                <th className="text-left py-1 pr-2">Type</th>
                <th className="text-left py-1 pr-2">Header</th>
                <th className="text-left py-1 pr-2">Nullable</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {columns.map((c, i) => (
                <tr key={i}>
                  <td className="py-1 pr-2">
                    <input
                      className="input w-full font-mono text-xs"
                      value={c.name}
                      onChange={(e) => {
                        const name = e.target.value;
                        patchColumn(i, {
                          name,
                          // Keep header mirrored while it tracks the name.
                          ...(c.source_header === c.name
                            ? { source_header: name }
                            : {}),
                        });
                      }}
                    />
                  </td>
                  <td className="py-1 pr-2">
                    <select
                      className="input w-full text-xs"
                      value={c.sql_type}
                      onChange={(e) =>
                        patchColumn(i, {
                          sql_type: e.target.value as ColumnSpec["sql_type"],
                        })
                      }
                    >
                      {SQL_TYPES.map((t) => (
                        <option key={t} value={t}>
                          {t}
                        </option>
                      ))}
                    </select>
                  </td>
                  <td className="py-1 pr-2">
                    <input
                      className="input w-full text-xs"
                      value={c.source_header}
                      onChange={(e) =>
                        patchColumn(i, { source_header: e.target.value })
                      }
                    />
                  </td>
                  <td className="py-1 pr-2 text-center">
                    <input
                      type="checkbox"
                      checked={c.nullable}
                      onChange={(e) =>
                        patchColumn(i, { nullable: e.target.checked })
                      }
                    />
                  </td>
                  <td className="py-1 text-right">
                    {columns.length > 1 && (
                      <button
                        onClick={() => rmColumn(i)}
                        className="btn-ghost text-xs"
                      >
                        ×
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <button onClick={addColumn} className="btn-ghost text-xs mb-4">
            + Add column
          </button>
          <div className="flex justify-between">
            <button onClick={() => setStep(1)} className="btn-ghost">
              ← Back
            </button>
            <button
              disabled={!internalName || !sheetName || !pkOk || !columnsValid}
              onClick={() => setStep(3)}
              className="btn-primary disabled:opacity-40 disabled:cursor-not-allowed"
            >
              Review →
            </button>
          </div>
        </>
      )}

      {step === 3 && selected && (
        <>
          <h3 className="text-sm font-medium mb-3">Review</h3>
          <p className="text-xs text-ink-muted mb-2">
            Creates the sheet (headers + taxonomy dropdowns resolved by the
            worker) and registers it <span className="font-mono">pending</span>{" "}
            — the normal confirm flow applies afterwards.
          </p>
          <pre className="card p-3 text-xs font-mono whitespace-pre-wrap overflow-auto">
{JSON.stringify(
  {
    sharepoint_file_id: selected.id,
    sharepoint_path: selected.path,
    sheet_name: sheetName,
    internal_name: internalName,
    engine: engine.trim() || undefined,
    pk_column: pkColumn,
    pk_strategy: pkStrategy,
    columns,
  },
  null,
  2,
)}
          </pre>
          <div className="flex justify-between mt-4">
            <button onClick={() => setStep(2)} className="btn-ghost">
              ← Back
            </button>
            <button
              onClick={() => create.mutate()}
              disabled={create.isPending}
              className="btn-primary disabled:opacity-40"
            >
              {create.isPending ? "Creating…" : "Create sheet"}
            </button>
          </div>
        </>
      )}
    </Drawer>
  );
}
