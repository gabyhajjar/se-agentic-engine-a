import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import {
  Card,
  ErrorBanner,
  PageTitle,
  Skeleton,
} from "../components/Card";
import { ProjectChip } from "../components/ProjectChip";
import { useToast } from "../components/Toast";
import { fetchJson, postJson, putJson, type ApiError } from "../lib/api";
import { projectForNum } from "../lib/engines";

/* ════════════════════════════════════════════════════════════════════
   Interactions — the 14 cross-project interactions of the playbook,
   each described (vignette + description) and controlled in place.

   Every toggle write reuses the EXISTING per-page endpoints
   (settings / rules / actions), so this page never diverges from the
   dedicated pages — it only aggregates their switches per interaction.
   ════════════════════════════════════════════════════════════════════ */

// ─── contract types (GET /api/interactions) ───────────────────────────

type ControlKind = "setting" | "rule" | "action" | "trigger" | "prompt";

type InteractionControl = {
  kind: ControlKind;
  ref: string;
  label: string;
  value?: boolean; // settings / actions
  enabled?: boolean; // rules
  exists?: boolean; // rules — false when the seeded rule was deleted
};

type InteractionStatus = "live" | "partial" | "planned";

type Interaction = {
  id: number;
  key: string;
  name: string;
  projects: number[];
  status: InteractionStatus;
  vignette: string;
  description: string;
  last_run: { ts: string; result: string } | null;
  controls: InteractionControl[];
};

type RunReport = Record<string, unknown>;

// ─── helpers ──────────────────────────────────────────────────────────

const STATUS_ORDER: { status: InteractionStatus; title: string }[] = [
  { status: "live", title: "Live" },
  { status: "partial", title: "Partial" },
  { status: "planned", title: "Planned" },
];

/** Is this control a working on/off switch (participates in the pill)? */
function isToggleable(c: InteractionControl): boolean {
  if (c.kind === "setting" || c.kind === "action") return true;
  if (c.kind === "rule") return c.exists !== false;
  return false;
}

function toggleIsOn(c: InteractionControl): boolean {
  return c.kind === "rule" ? Boolean(c.enabled) : Boolean(c.value);
}

/** Green when every switch is on, amber when any is off, grey for planned. */
function InteractionPill({ interaction }: { interaction: Interaction }) {
  if (interaction.status === "planned") {
    return <span className="pill-disabled">PLANNED</span>;
  }
  const toggles = interaction.controls.filter(isToggleable);
  const anyOff = toggles.some((c) => !toggleIsOn(c));
  return anyOff ? (
    <span className="pill bg-warn/15 text-warn border border-warn/30">PAUSED</span>
  ) : (
    <span className="pill-live">LIVE</span>
  );
}

function relativeTime(ts: string): string {
  const then = new Date(ts).getTime();
  if (Number.isNaN(then)) return ts;
  const sec = Math.max(0, Math.round((Date.now() - then) / 1000));
  if (sec < 60) return "just now";
  const min = Math.round(sec / 60);
  if (min < 60) return `${min}m ago`;
  const hr = Math.round(min / 60);
  if (hr < 24) return `${hr}h ago`;
  const day = Math.round(hr / 24);
  if (day < 30) return `${day}d ago`;
  return new Date(ts).toLocaleDateString();
}

/**
 * Flatten a run report into a short per-leg toast line.
 * Tolerant of shape: prefers a `legs` array/object of counts, otherwise
 * falls back to the scalar fields of the body.
 */
function summarizeRun(body: RunReport): string {
  const parts: string[] = [];
  const legs = body["legs"];
  if (Array.isArray(legs)) {
    for (const leg of legs) {
      if (leg && typeof leg === "object") {
        const l = leg as Record<string, unknown>;
        const name = String(l["leg"] ?? l["name"] ?? l["key"] ?? "leg");
        const count = l["count"] ?? l["matches"] ?? l["sent"] ?? l["findings"];
        parts.push(count !== undefined ? `${name}: ${String(count)}` : name);
      } else {
        parts.push(String(leg));
      }
    }
  } else if (legs && typeof legs === "object") {
    for (const [k, v] of Object.entries(legs as Record<string, unknown>)) {
      parts.push(
        `${k}: ${typeof v === "object" && v !== null ? JSON.stringify(v) : String(v)}`,
      );
    }
  } else {
    for (const [k, v] of Object.entries(body)) {
      if (
        typeof v === "number" ||
        typeof v === "boolean" ||
        (typeof v === "string" && v.length <= 60)
      ) {
        parts.push(`${k}: ${String(v)}`);
      }
    }
  }
  return parts.length > 0 ? parts.join(" · ") : "triggered";
}

// ─── page ─────────────────────────────────────────────────────────────

export function InteractionsPage() {
  const qc = useQueryClient();
  const toast = useToast();

  const list = useQuery<{ interactions: Interaction[] }, ApiError>({
    queryKey: ["interactions"],
    queryFn: () => fetchJson<{ interactions: Interaction[] }>("/api/interactions"),
  });

  // Toggle writes reuse the EXISTING endpoints; invalidate this page plus
  // the page that owns the ref so both stay fresh.
  const settingToggle = useMutation<
    unknown,
    ApiError,
    { ref: string; label: string; value: boolean }
  >({
    mutationFn: ({ ref, value }) =>
      putJson(`/api/settings/${encodeURIComponent(ref)}`, { value }),
    onSuccess: (_d, { label, value }) => {
      qc.invalidateQueries({ queryKey: ["interactions"] });
      qc.invalidateQueries({ queryKey: ["settings"] });
      qc.invalidateQueries({ queryKey: ["runtime-settings"] });
      toast.push({
        kind: "ok",
        message: `${label} ${value ? "enabled" : "paused"} — applies live`,
      });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const ruleToggle = useMutation<
    unknown,
    ApiError,
    { ref: string; enabled: boolean }
  >({
    mutationFn: ({ ref, enabled }) =>
      putJson(`/api/rules/${encodeURIComponent(ref)}/enabled`, { enabled }),
    onSuccess: (_d, { ref, enabled }) => {
      qc.invalidateQueries({ queryKey: ["interactions"] });
      qc.invalidateQueries({ queryKey: ["rules"] });
      toast.push({ kind: "ok", message: `${ref} ${enabled ? "enabled" : "disabled"}` });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const actionToggle = useMutation<
    unknown,
    ApiError,
    { ref: string; enabled: boolean }
  >({
    mutationFn: ({ ref, enabled }) =>
      putJson(`/api/actions/${encodeURIComponent(ref)}`, { enabled }),
    onSuccess: (_d, { ref, enabled }) => {
      qc.invalidateQueries({ queryKey: ["interactions"] });
      qc.invalidateQueries({ queryKey: ["actions"] });
      toast.push({
        kind: "ok",
        message: `${ref} ${enabled ? "enabled" : "disabled"} — applies live`,
      });
    },
    onError: (e) => toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const run = useMutation<RunReport, ApiError, { key: string; name: string }>({
    mutationFn: ({ key }) =>
      postJson<RunReport>(`/api/interactions/${encodeURIComponent(key)}/run`),
    onSuccess: (body, { name }) => {
      qc.invalidateQueries({ queryKey: ["interactions"] });
      toast.push({ kind: "ok", message: `${name}: ${summarizeRun(body)}` });
    },
    onError: (e, { name }) => {
      if (e.status === 409) {
        toast.push({ kind: "info", message: `${name} has no runnable job` });
      } else {
        toast.push({ kind: "error", message: `${e.code}: ${e.message}` });
      }
    },
  });

  function onRun(interaction: Interaction) {
    if (
      interaction.key === "mbr" &&
      !window.confirm(
        `Run "${interaction.name}" now? This posts to the governance space.`,
      )
    ) {
      return;
    }
    run.mutate({ key: interaction.key, name: interaction.name });
  }

  const groups = STATUS_ORDER.map(({ status, title }) => ({
    status,
    title,
    items: (list.data?.interactions ?? [])
      .filter((i) => i.status === status)
      .sort((a, b) => a.id - b.id),
  })).filter((g) => g.items.length > 0);

  return (
    <>
      <PageTitle
        title="Interactions"
        hint="The 14 cross-project interactions — described and controlled. Each card explains one interaction of the playbook and carries its live switches; toggles write to the same settings, rules, and actions the dedicated pages manage."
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
      {list.data && list.data.interactions.length === 0 && (
        <Card>
          <div className="text-sm text-ink-muted">No interactions registered.</div>
        </Card>
      )}

      {groups.map((g) => (
        <section key={g.status} className="mb-8">
          <div className="flex items-center gap-3 mb-3">
            <span className="eyebrow">{g.title}</span>
            <span className="font-mono text-[11px]" style={{ color: "var(--faint)" }}>
              {g.items.length}
            </span>
            <div className="flex-1" style={{ height: 1, background: "var(--hairline)" }} />
          </div>
          <div className="space-y-3">
            {g.items.map((i) => (
              <InteractionCard
                key={i.key}
                interaction={i}
                settingBusy={settingToggle.isPending}
                ruleBusy={ruleToggle.isPending}
                actionBusy={actionToggle.isPending}
                runBusy={run.isPending}
                onToggleSetting={(ref, label, value) =>
                  settingToggle.mutate({ ref, label, value })
                }
                onToggleRule={(ref, enabled) => ruleToggle.mutate({ ref, enabled })}
                onToggleAction={(ref, enabled) => actionToggle.mutate({ ref, enabled })}
                onRun={() => onRun(i)}
              />
            ))}
          </div>
        </section>
      ))}
    </>
  );
}

// ─── card ─────────────────────────────────────────────────────────────

function InteractionCard({
  interaction,
  settingBusy,
  ruleBusy,
  actionBusy,
  runBusy,
  onToggleSetting,
  onToggleRule,
  onToggleAction,
  onRun,
}: {
  interaction: Interaction;
  settingBusy: boolean;
  ruleBusy: boolean;
  actionBusy: boolean;
  runBusy: boolean;
  onToggleSetting: (ref: string, label: string, value: boolean) => void;
  onToggleRule: (ref: string, enabled: boolean) => void;
  onToggleAction: (ref: string, enabled: boolean) => void;
  onRun: () => void;
}) {
  return (
    <div className="card">
      {/* header: #id + name + status pill + project chips */}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <span className="font-mono text-xs" style={{ color: "var(--faint)" }}>
          #{interaction.id}
        </span>
        <span className="text-[15px] font-medium text-ink-primary">
          {interaction.name}
        </span>
        <InteractionPill interaction={interaction} />
        <span className="flex flex-wrap items-center gap-1.5">
          {interaction.projects.map((num) => (
            <ProjectChip key={num} project={projectForNum(num)} />
          ))}
        </span>
      </div>

      <p className="italic text-[13px] text-ink-secondary mt-2 mb-1 text-pretty">
        {interaction.vignette}
      </p>
      <p className="text-[13px] text-ink-muted text-pretty">{interaction.description}</p>

      {interaction.controls.length > 0 && (
        <div className="mt-3 pt-2 border-t border-border-subtle space-y-1">
          {interaction.controls.map((c, idx) => (
            <ControlRow
              key={`${c.kind}:${c.ref}:${idx}`}
              control={c}
              settingBusy={settingBusy}
              ruleBusy={ruleBusy}
              actionBusy={actionBusy}
              runBusy={runBusy}
              onToggleSetting={onToggleSetting}
              onToggleRule={onToggleRule}
              onToggleAction={onToggleAction}
              onRun={onRun}
            />
          ))}
        </div>
      )}

      {interaction.last_run && (
        <div
          className="mt-2 font-mono text-[11px]"
          style={{ color: "var(--faint)" }}
          title={new Date(interaction.last_run.ts).toLocaleString()}
        >
          last activity {relativeTime(interaction.last_run.ts)} ·{" "}
          {interaction.last_run.result}
        </div>
      )}
    </div>
  );
}

// ─── control rows ─────────────────────────────────────────────────────

function Toggle({
  checked,
  disabled,
  ariaLabel,
  title,
  onChange,
}: {
  checked: boolean;
  disabled?: boolean;
  ariaLabel: string;
  title?: string;
  onChange?: (v: boolean) => void;
}) {
  return (
    <input
      type="checkbox"
      checked={checked}
      disabled={disabled}
      title={title}
      aria-label={ariaLabel}
      onChange={(e) => onChange?.(e.target.checked)}
      style={{
        accentColor: "var(--accent)",
        width: 15,
        height: 15,
        cursor: disabled ? "not-allowed" : "pointer",
        flexShrink: 0,
      }}
    />
  );
}

function KindBadge({ text }: { text: string }) {
  return <span className="pill text-[10px]">{text}</span>;
}

function ControlRow({
  control: c,
  settingBusy,
  ruleBusy,
  actionBusy,
  runBusy,
  onToggleSetting,
  onToggleRule,
  onToggleAction,
  onRun,
}: {
  control: InteractionControl;
  settingBusy: boolean;
  ruleBusy: boolean;
  actionBusy: boolean;
  runBusy: boolean;
  onToggleSetting: (ref: string, label: string, value: boolean) => void;
  onToggleRule: (ref: string, enabled: boolean) => void;
  onToggleAction: (ref: string, enabled: boolean) => void;
  onRun: () => void;
}) {
  if (c.kind === "setting" || c.kind === "action") {
    const on = Boolean(c.value);
    const busy = c.kind === "setting" ? settingBusy : actionBusy;
    return (
      <div className="flex items-center gap-2 min-h-[26px]">
        <Toggle
          checked={on}
          disabled={busy}
          ariaLabel={`${c.label} switch`}
          title={c.ref}
          onChange={(v) =>
            c.kind === "setting"
              ? onToggleSetting(c.ref, c.label, v)
              : onToggleAction(c.ref, v)
          }
        />
        <KindBadge text={c.kind} />
        <span className="font-mono text-xs text-ink-secondary truncate" title={c.ref}>
          {c.ref}
        </span>
        <span className="text-xs text-ink-muted truncate">{c.label}</span>
      </div>
    );
  }

  if (c.kind === "rule") {
    const missing = c.exists === false;
    return (
      <div className="flex items-center gap-2 min-h-[26px]">
        <Toggle
          checked={Boolean(c.enabled)}
          disabled={missing || ruleBusy}
          ariaLabel={`rule ${c.ref} switch`}
          title={missing ? "rule not found — reseed or recreate it" : c.ref}
          onChange={(v) => onToggleRule(c.ref, v)}
        />
        <KindBadge text="rule" />
        {missing && (
          <span className="pill bg-danger/15 text-danger border border-danger/30 text-[10px]">
            missing
          </span>
        )}
        <Link
          to="/rules"
          className="font-mono text-xs truncate"
          style={{ color: "var(--accent)" }}
          title={`open ${c.ref} in Rules`}
        >
          {c.ref}
        </Link>
        <span className="text-xs text-ink-muted truncate">{c.label}</span>
      </div>
    );
  }

  if (c.kind === "trigger") {
    return (
      <div className="flex items-center gap-2 min-h-[26px]">
        <button
          onClick={onRun}
          disabled={runBusy}
          className="btn-ghost text-xs disabled:opacity-40"
          style={{ height: 24, padding: "0 9px" }}
        >
          {runBusy ? "Running…" : "Run now"}
        </button>
        <KindBadge text="trigger" />
        <span className="font-mono text-xs text-ink-secondary truncate" title={c.ref}>
          {c.ref}
        </span>
        <span className="text-xs text-ink-muted truncate">{c.label}</span>
      </div>
    );
  }

  // prompt — chat behavior, no switch: governed by the system prompt.
  return (
    <div className="flex items-center gap-2 min-h-[26px]">
      <span
        className="pill text-[11px]"
        title="chat behavior; governed by the system prompt"
        style={{ gap: 6 }}
      >
        <span aria-hidden>💬</span>
        <span className="font-mono">{c.label || c.ref}</span>
      </span>
    </div>
  );
}
