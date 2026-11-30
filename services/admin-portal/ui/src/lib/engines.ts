/**
 * Shared project (engine) labels for the FY26 H2 portfolio.
 *
 * Engine slugs look like "1-pipeline-activities-be" — the number before the
 * first dash is the project number. `minted_by` values in the dictionary can
 * also reference an engine as "engine2", "engine10", …
 *
 * Rendered everywhere as chips: "P1 · Pipeline".
 */

export type ProjectLabel = { num: number; short: string };

export const PROJECT_LABELS: ProjectLabel[] = [
  { num: 1, short: "Pipeline" },
  { num: 2, short: "Partners" },
  { num: 3, short: "CX & TAC" },
  { num: 4, short: "Enablement" },
  { num: 5, short: "Events" },
  { num: 6, short: "Insights" },
  { num: 7, short: "Verticals" },
  { num: 9, short: "Operational AI" },
  { num: 10, short: "Communities" },
];

/**
 * The onboarded portfolio tenants: canonical registry slug (the value stored
 * in app.table_registry.engine, from dictionary/tables/*.yaml) + the official
 * project name from the FY26 H2 leadership brief. Project 8 is this platform
 * itself — included so platform-owned tables can be tagged too.
 */
export type EngineTenant = {
  slug: string;
  num: number;
  short: string;
  full: string;
};

export const ENGINE_TENANTS: EngineTenant[] = [
  { slug: "1-pipeline-activities-be", num: 1, short: "Pipeline", full: "Pipeline, Activities & BE Engagement" },
  { slug: "2-partner-acceleration", num: 2, short: "Partners", full: "Partner Acceleration Loop" },
  { slug: "3-cx-tac-governance", num: 3, short: "CX & TAC", full: "CX Handover & TAC Escalation Governance" },
  { slug: "4-field-enablement", num: 4, short: "Enablement", full: "Field & Demo Enablement" },
  { slug: "5-events-experience", num: 5, short: "Events", full: "Events & Experience" },
  { slug: "6-market-insights", num: 6, short: "Insights", full: "Market Visibility & Insights Hub" },
  { slug: "7-vertical-knowledge", num: 7, short: "Verticals", full: "Vertical Knowledge & Industry Architecture" },
  { slug: "8-data-integrations-platform", num: 8, short: "Platform", full: "Data & Integrations Enablement Platform" },
  { slug: "9-operational-ai", num: 9, short: "Operational AI", full: "Operational AI & Automation" },
  { slug: "10-ecosystem-communities", num: 10, short: "Communities", full: "Ecosystem Communities & Channel Development" },
];

const TENANT_BY_NUM = new Map(ENGINE_TENANTS.map((t) => [t.num, t]));

/** Official project name for a number; falls back to the short label. */
export function projectFullName(num: number): string {
  return TENANT_BY_NUM.get(num)?.full ?? projectForNum(num).short;
}

/** Fallback for slugs that don't map to a known project. num=0 is reserved. */
export const OTHER_PROJECT: ProjectLabel = { num: 0, short: "Other" };

/** Project 8 — this platform. Not in PROJECT_LABELS (which enumerates the
 * nine sibling tenants), but platform-owned tables may carry its slug. */
export const PLATFORM_PROJECT: ProjectLabel = { num: 8, short: "Platform" };

const BY_NUM = new Map(PROJECT_LABELS.map((p) => [p.num, p]));

export function projectForNum(num: number): ProjectLabel {
  if (num === PLATFORM_PROJECT.num) return PLATFORM_PROJECT;
  return BY_NUM.get(num) ?? OTHER_PROJECT;
}

/** "1-pipeline-activities-be" → P1 · Pipeline. Unknown/unparsable → Other. */
export function projectFromSlug(slug: string): ProjectLabel {
  const m = /^(\d+)-/.exec(slug.trim());
  if (!m) return OTHER_PROJECT;
  return projectForNum(Number(m[1]));
}

/** minted_by "engine2" → P2 · Partners. Anything else (sfdc/tac/platform/null) → null. */
export function projectFromMintedBy(mintedBy: string | null): ProjectLabel | null {
  if (!mintedBy) return null;
  const m = /^engine(\d+)$/.exec(mintedBy.trim());
  if (!m) return null;
  const p = BY_NUM.get(Number(m[1]));
  return p ?? null;
}

/** Chip text: "P1 · Pipeline" (or just "Other"). */
export function chipText(p: ProjectLabel): string {
  return p.num === 0 ? "Other" : `P${p.num} · ${p.short}`;
}

/* ── Project color identities ─────────────────────────────────────────
 *
 * One stable, MUTED accent per project number. All tones are drawn from
 * the validated Cool Mist palette: the four Workflow-Map lane families
 * (blue / teal / violet / terracotta — using their darker text variants,
 * e.g. #4f7fb0 → #3f5f82, so every accent is text- and border-capable
 * on white) plus the nav's identity-green and workflows-olive dark
 * tones, and two derived muted cool variants for the remaining slots.
 *
 * Backgrounds/tints are NEVER hardcoded pastels — derive them at render
 * time with `color-mix(in srgb, <accent> N%, transparent)` (the
 * Workflow-Map lane-tint technique). Color is identity reinforcement
 * only; labels/chips remain the primary signal.
 *
 * num 0 (Other / Shared / Unassigned) is a neutral slate.
 */

export type ProjectColor = { accent: string };

export const PROJECT_COLORS: Record<number, ProjectColor> = {
  0: { accent: "#5c7383" }, // neutral slate — Shared / Other / Unassigned
  1: { accent: "#3f5f82" }, // deep lane blue — Pipeline
  2: { accent: "#2f6f74" }, // deep lane teal — Partners
  3: { accent: "#8a5c4c" }, // deep lane terracotta — CX & TAC
  4: { accent: "#3a6f57" }, // deep identity green — Enablement
  5: { accent: "#7d5a6b" }, // muted mauve (derived cool variant) — Events
  6: { accent: "#436d99" }, // accent-hover blue — Insights
  7: { accent: "#6f6438" }, // deep workflows olive — Verticals
  8: { accent: "#3a5261" }, // neutral ink — Platform (this repo; reserved)
  9: { accent: "#6b5786" }, // deep runtime violet — Operational AI
  10: { accent: "#46707f" }, // muted marine slate (derived) — Communities
};

/** Accent for a project number; unknown numbers fall back to neutral slate. */
export function projectAccent(num: number): string {
  return (PROJECT_COLORS[num] ?? PROJECT_COLORS[0]).accent;
}
