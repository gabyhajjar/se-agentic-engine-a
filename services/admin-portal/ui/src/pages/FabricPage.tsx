import { useQuery } from "@tanstack/react-query";
import { useMemo, useState, type ReactNode } from "react";
import { Card, ErrorBanner, PageTitle, Skeleton } from "../components/Card";
import { Drawer } from "../components/Drawer";
import { ProjectChip } from "../components/ProjectChip";
import { fetchJson, type ApiError } from "../lib/api";
import {
  OTHER_PROJECT,
  PROJECT_LABELS,
  chipText,
  projectFromMintedBy,
  projectFromSlug,
  type ProjectLabel,
} from "../lib/engines";

/* ════════════════════════════════════════════════════════════════════
   Join Fabric — the canonical keys that connect the ten engines, drawn
   as a mint/join matrix: one row per key, one column per project.
   ★ = that project MINTS the key · ● = it joins on it (1+ usages).
   Glyphs carry the meaning; per-row color only reinforces identity.
   ════════════════════════════════════════════════════════════════════ */

// ─── backend contract ─────────────────────────────────────────────────

type FabricUsage = {
  engine: string;
  table: string;
  column: string;
  multi_value: boolean;
  is_pk: boolean;
};

type FabricKey = {
  name: string;
  pattern: string;
  sql_type: string;
  minted_by: string | null;
  description: string | null;
  minted_in: { table: string; engine: string } | null;
  usages: FabricUsage[];
};

type FabricResponse = { keys: FabricKey[]; engines: string[] };

// ─── per-key row colors ───────────────────────────────────────────────
// Fixed 10-color cycle: the four validated lane hues (Workflow Map),
// their darker text variants, plus two cool neutrals. Reinforcement
// only — the ★/● glyphs are the actual encoding.

const KEY_COLORS = [
  "#4f7fb0", // lane: conversation blue
  "#3f9096", // lane: data teal
  "#8f78ad", // lane: governance violet
  "#ab7d6b", // lane: serving terracotta
  "#3f5f82", // deep blue
  "#2f6f74", // deep teal
  "#6b5786", // deep violet
  "#8a5c4c", // deep terracotta
  "#6b8a9e", // neutral mist
  "#3a5261", // neutral ink
];

// ─── derived row model ────────────────────────────────────────────────

type KeyRow = {
  key: FabricKey;
  color: string;
  /** project number that mints this key, or null when minted externally */
  minterNum: number | null;
  /** ALL usages per project number (tooltips, drawer) */
  usagesByProject: Map<number, FabricUsage[]>;
  /** usages per project EXCLUDING the minting column itself */
  joinsByProject: Map<number, FabricUsage[]>;
};

function isMintingUsage(k: FabricKey, u: FabricUsage): boolean {
  return (
    k.minted_in !== null &&
    u.engine === k.minted_in.engine &&
    u.table === k.minted_in.table &&
    u.is_pk
  );
}

function deriveRows(keys: FabricKey[]): KeyRow[] {
  return keys.map((k, i) => {
    const usagesByProject = new Map<number, FabricUsage[]>();
    const joinsByProject = new Map<number, FabricUsage[]>();
    for (const u of k.usages) {
      const num = projectFromSlug(u.engine).num;
      usagesByProject.set(num, [...(usagesByProject.get(num) ?? []), u]);
      if (!isMintingUsage(k, u)) {
        joinsByProject.set(num, [...(joinsByProject.get(num) ?? []), u]);
      }
    }
    let minterNum: number | null = null;
    if (k.minted_in) {
      minterNum = projectFromSlug(k.minted_in.engine).num;
    } else {
      minterNum = projectFromMintedBy(k.minted_by)?.num ?? null;
    }
    return {
      key: k,
      color: KEY_COLORS[i % KEY_COLORS.length],
      minterNum,
      usagesByProject,
      joinsByProject,
    };
  });
}

function externalMinterBadge(mintedBy: string | null): string {
  if (mintedBy === "sfdc") return "SFDC";
  if (mintedBy === "tac") return "TAC";
  if (mintedBy === "platform") return "platform";
  return mintedBy ?? "external";
}

// ─── the page ─────────────────────────────────────────────────────────

export function FabricPage() {
  const [selected, setSelected] = useState<string | null>(null);

  const q = useQuery<FabricResponse, ApiError>({
    queryKey: ["dictionary-fabric"],
    queryFn: () => fetchJson<FabricResponse>("/api/dictionary/fabric"),
  });

  const rows = useMemo(() => deriveRows(q.data?.keys ?? []), [q.data]);

  // Columns: PROJECT LABELS in numeric order, restricted to projects present
  // in the response (engines list + any engine with usages / minting), plus
  // an "Other" bucket if an unknown slug shows up.
  const columns = useMemo<ProjectLabel[]>(() => {
    if (!q.data) return [];
    const present = new Set<number>();
    for (const e of q.data.engines) present.add(projectFromSlug(e).num);
    for (const r of rows) {
      for (const num of r.usagesByProject.keys()) present.add(num);
      if (r.minterNum !== null) present.add(r.minterNum);
    }
    const cols = PROJECT_LABELS.filter((p) => present.has(p.num));
    if (present.has(OTHER_PROJECT.num)) cols.push(OTHER_PROJECT);
    return cols;
  }, [q.data, rows]);

  const joinPoints = useMemo(
    () => rows.reduce((n, r) => n + r.key.usages.length, 0),
    [rows],
  );

  const selectedRow = rows.find((r) => r.key.name === selected) ?? null;

  return (
    <>
      <PageTitle
        title="Join Fabric"
        hint="The canonical keys that connect the ten engines. Each row is one key; ★ marks the project that mints it, ● the projects that join on it. Click a row for the exact table.column wiring."
      />

      {q.isLoading && <Skeleton className="h-64" />}
      {q.isError && <ErrorBanner code={q.error.code} message={q.error.message} />}

      {q.data && rows.length === 0 && (
        <Card>
          <div className="text-sm text-ink-muted">No canonical keys defined.</div>
        </Card>
      )}

      {q.data && rows.length > 0 && (
        <>
          <div className="flex flex-wrap items-center gap-x-5 gap-y-2 mb-4">
            <span className="text-xs text-ink-secondary inline-flex items-center gap-1.5">
              <span aria-hidden style={{ fontSize: 14, lineHeight: 1 }}>
                ★
              </span>
              mints
            </span>
            <span className="text-xs text-ink-secondary inline-flex items-center gap-1.5">
              <span aria-hidden style={{ fontSize: 10, lineHeight: 1 }}>
                ●
              </span>
              joins
            </span>
            <span className="font-mono text-xs text-ink-muted">
              {rows.length} key{rows.length === 1 ? "" : "s"} · {joinPoints} join
              point{joinPoints === 1 ? "" : "s"} across {columns.length} project
              {columns.length === 1 ? "" : "s"}
            </span>
          </div>

          <div className="card" style={{ padding: 0, overflow: "hidden" }}>
            <div style={{ overflowX: "auto" }}>
              <FabricMatrix
                rows={rows}
                columns={columns}
                onSelect={(name) => setSelected(name)}
              />
            </div>
          </div>
        </>
      )}

      <Drawer
        open={selectedRow !== null}
        onClose={() => setSelected(null)}
        title={selectedRow ? `Key: ${selectedRow.key.name}` : ""}
      >
        {selectedRow && <KeyDetail row={selectedRow} />}
      </Drawer>
    </>
  );
}

// ─── overview matrix ──────────────────────────────────────────────────

function FabricMatrix({
  rows,
  columns,
  onSelect,
}: {
  rows: KeyRow[];
  columns: ProjectLabel[];
  onSelect: (name: string) => void;
}) {
  const gridTemplateColumns = `minmax(240px, 1.6fr) repeat(${columns.length}, minmax(92px, 1fr))`;
  const minWidth = 240 + columns.length * 92;

  return (
    <div role="table" aria-label="Key × project mint/join matrix" style={{ minWidth }}>
      {/* header row */}
      <div
        role="row"
        style={{
          display: "grid",
          gridTemplateColumns,
          borderBottom: "1px solid var(--hairline)",
          background: "var(--surface-2)",
        }}
      >
        <div role="columnheader" className="px-4 py-2.5 flex items-center">
          <span className="eyebrow" style={{ fontSize: 9.5 }}>
            key ↓ · project →
          </span>
        </div>
        {columns.map((p) => (
          <div
            key={p.num}
            role="columnheader"
            className="flex items-center justify-center px-1 py-2"
          >
            <ProjectChip project={p} />
          </div>
        ))}
      </div>

      {/* one clickable row per key */}
      {rows.map((r, i) => (
        <button
          key={r.key.name}
          type="button"
          role="row"
          onClick={() => onSelect(r.key.name)}
          aria-label={`Key ${r.key.name} — open detail`}
          className="w-full text-left hover:bg-bg-raised/70 transition-colors cursor-pointer"
          style={{
            display: "grid",
            gridTemplateColumns,
            border: "none",
            background: "transparent",
            padding: 0,
            borderTop: i === 0 ? "none" : "1px solid var(--hairline-soft)",
          }}
        >
          <div role="rowheader" className="px-4 py-2.5 min-w-0 flex items-start gap-2.5">
            {/* row color tick — ties the header to the row's ★/● color */}
            <span
              aria-hidden
              style={{
                width: 3,
                alignSelf: "stretch",
                borderRadius: 2,
                background: r.color,
                opacity: 0.65,
                flexShrink: 0,
                marginTop: 2,
                marginBottom: 2,
              }}
            />
            <span className="min-w-0">
              <span className="flex items-center gap-2 flex-wrap">
                <span className="font-mono text-sm text-ink-primary">{r.key.name}</span>
                {r.key.minted_in === null && (
                  <span
                    className="pill"
                    style={{ fontSize: 9 }}
                    title={`Minted outside the nine engines: ${externalMinterBadge(
                      r.key.minted_by,
                    )}`}
                  >
                    {externalMinterBadge(r.key.minted_by)}
                  </span>
                )}
              </span>
              <span className="block font-mono text-xs text-ink-muted truncate">
                {r.key.pattern || "(no pattern)"}
              </span>
            </span>
          </div>

          {columns.map((p) => {
            const mints = r.minterNum === p.num;
            const joins = (r.joinsByProject.get(p.num) ?? []).length > 0;
            const all = r.usagesByProject.get(p.num) ?? [];
            const lines = all.map(
              (u) =>
                `${u.table}.${u.column}${u.is_pk ? " (PK)" : ""}${
                  u.multi_value ? " ×N" : ""
                }`,
            );
            if (mints && lines.length === 0) lines.push("mints this key");
            const title =
              lines.length > 0
                ? `${r.key.name} × ${chipText(p)}\n${lines.join("\n")}`
                : undefined;
            return (
              <div
                key={p.num}
                role="cell"
                className="flex items-center justify-center gap-1"
                title={title}
                style={{ minHeight: 46 }}
              >
                {mints && (
                  <span
                    aria-label={`${chipText(p)} mints ${r.key.name}`}
                    style={{ color: r.color, fontSize: 15, lineHeight: 1 }}
                  >
                    ★
                  </span>
                )}
                {joins && (
                  <span
                    aria-label={`${chipText(p)} joins on ${r.key.name}`}
                    style={{ color: r.color, fontSize: 10, lineHeight: 1 }}
                  >
                    ●
                  </span>
                )}
              </div>
            );
          })}
        </button>
      ))}
    </div>
  );
}

// ─── key detail drawer body ───────────────────────────────────────────

function KeyDetail({ row }: { row: KeyRow }) {
  const k = row.key;

  // usage groups in canonical project order (Other last)
  const groups = [...PROJECT_LABELS, OTHER_PROJECT]
    .map((p) => ({ project: p, usages: row.usagesByProject.get(p.num) ?? [] }))
    .filter((g) => g.usages.length > 0);

  let mintedLine: ReactNode;
  if (k.minted_in) {
    const p = projectFromSlug(k.minted_in.engine);
    mintedLine = (
      <span className="inline-flex items-center gap-2 flex-wrap">
        Minted by <span className="font-mono text-ink-primary">{k.minted_in.table}</span>
        <ProjectChip project={p} title={k.minted_in.engine} />
      </span>
    );
  } else if (k.minted_by === "platform") {
    mintedLine = <span>Minted by the platform (P8 · Data &amp; Integrations)</span>;
  } else {
    mintedLine = <span>Minted externally by {externalMinterBadge(k.minted_by)}</span>;
  }

  return (
    <div className="space-y-5">
      <div className="flex items-center gap-2">
        <span
          aria-hidden
          style={{
            width: 10,
            height: 10,
            borderRadius: 3,
            background: row.color,
            display: "inline-block",
          }}
        />
        <span className="pill-accent" style={{ fontSize: 10 }}>
          {k.sql_type}
        </span>
      </div>

      <p className="text-sm text-ink-secondary m-0">
        {k.description ?? <span className="text-ink-muted">No description.</span>}
      </p>

      <div>
        <div className="eyebrow mb-1.5">pattern</div>
        <div
          className="font-mono text-xs text-ink-primary rounded-md px-3 py-2"
          style={{ background: "var(--surface-2)", border: "1px solid var(--hairline)" }}
        >
          {k.pattern || "(no pattern)"}
        </div>
      </div>

      <div>
        <div className="eyebrow mb-1.5">minted by</div>
        <div className="text-sm text-ink-secondary">{mintedLine}</div>
      </div>

      <div>
        <div className="eyebrow mb-2">
          usages · {k.usages.length} join point{k.usages.length === 1 ? "" : "s"}
        </div>
        {groups.length === 0 && (
          <div className="text-sm text-ink-muted">No registered usages yet.</div>
        )}
        <div className="space-y-4">
          {groups.map((g) => (
            <div key={g.project.num}>
              <div className="flex items-center gap-2 mb-2">
                <ProjectChip project={g.project} />
                <span className="font-mono text-[10px] text-ink-muted">
                  {g.usages.length} usage{g.usages.length === 1 ? "" : "s"}
                </span>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {g.usages.map((u) => (
                  <span
                    key={`${u.engine}:${u.table}.${u.column}`}
                    className="pill font-mono"
                    style={{ fontSize: 10.5 }}
                    title={[
                      `${u.engine} · ${u.table}.${u.column}`,
                      u.is_pk ? "primary key of its table" : null,
                      u.multi_value ? "multi-value cell (semicolon-separated)" : null,
                    ]
                      .filter(Boolean)
                      .join("\n")}
                  >
                    {u.table}.{u.column}
                    {u.multi_value && (
                      <span className="ml-1 text-ink-muted" aria-label="multi-value">
                        ×N
                      </span>
                    )}
                    {u.is_pk && (
                      <span className="ml-1" style={{ color: "var(--accent)" }}>
                        PK
                      </span>
                    )}
                  </span>
                ))}
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
