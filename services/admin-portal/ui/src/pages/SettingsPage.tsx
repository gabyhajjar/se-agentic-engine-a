import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Card, ErrorBanner, PageTitle, Skeleton } from "../components/Card";
import { useToast } from "../components/Toast";
import { deleteJson, fetchJson, postJson, putJson, type ApiError } from "../lib/api";
import {
  applyToDocument,
  equal,
  load as loadSettings,
  reset as resetSettings,
  save as saveSettings,
  type Density,
  type PortalSettings,
} from "../lib/portalSettings";

type Me = { actor_email: string | null; build: { git_sha: string; service: string } };

export function SettingsPage() {
  const me = useQuery<Me, ApiError>({
    queryKey: ["me"],
    queryFn: () => fetchJson<Me>("/api/me"),
  });

  return (
    <>
      <PageTitle title="Settings" hint="Runtime settings, build, identity, and per-browser appearance." />
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <Card title="Build" subtitle="from the image">
          {me.isLoading && <Skeleton className="h-6 w-32" />}
          {me.isError && <ErrorBanner code={me.error.code} message={me.error.message} />}
          {me.data && (
            <dl className="text-sm space-y-1">
              <div className="flex justify-between">
                <dt className="text-ink-muted">git_sha</dt>
                <dd className="font-mono text-ink-primary">{me.data.build.git_sha}</dd>
              </div>
              <div className="flex justify-between">
                <dt className="text-ink-muted">service</dt>
                <dd className="font-mono text-ink-primary">{me.data.build.service}</dd>
              </div>
            </dl>
          )}
        </Card>
        <Card title="Signed in as" subtitle="Session cookie subject" actions={<SignOutButton />}>
          {me.isLoading && <Skeleton className="h-6 w-40" />}
          {me.data && (
            <div className="text-sm font-mono text-ink-primary">{me.data.actor_email ?? "—"}</div>
          )}
        </Card>
        <Card title="Rotate password">
          <div className="text-sm text-ink-secondary space-y-1">
            <p>
              Generate a bcrypt hash with{" "}
              <code className="font-mono text-accent">caddy hash-password</code>, update{" "}
              <code className="font-mono text-accent">.env</code> ADMIN_BASIC_AUTH_PASS_HASH
              (remember <code className="font-mono">$</code> → <code className="font-mono">$$</code>),
              then{" "}
              <code className="font-mono text-accent">docker compose restart edge-proxy admin-portal</code>.
            </p>
          </div>
        </Card>
      </div>

      <RuntimeSettingsPanel />

      <PortalSettingsPanel />
    </>
  );
}

// ─── Runtime settings (P8-10: config-over-code) ──────────────────────

type RuntimeSetting = {
  key: string;
  category: string;
  type: "int" | "float" | "bool" | "str" | "json";
  description: string;
  default: unknown;
  env_var: string | null;
  min: number | null;
  max: number | null;
  choices: string[] | null;
  value: unknown;
  overridden: boolean;
  updated_by: string | null;
  updated_at: string | null;
};

function RuntimeSettingsPanel() {
  const toast = useToast();
  const qc = useQueryClient();
  const [drafts, setDrafts] = useState<Record<string, unknown>>({});
  const [busyKey, setBusyKey] = useState<string | null>(null);

  const q = useQuery<{ settings: RuntimeSetting[] }, ApiError>({
    queryKey: ["runtime-settings"],
    queryFn: () => fetchJson("/api/settings"),
  });

  async function save(s: RuntimeSetting) {
    let value = drafts[s.key];
    if (s.type === "int" || s.type === "float") value = Number(value);
    setBusyKey(s.key);
    try {
      await putJson(`/api/settings/${s.key}`, { value });
      toast.push({ kind: "ok", message: `${s.key} saved — applies live (no restart)` });
      setDrafts((d) => {
        const { [s.key]: _drop, ...rest } = d;
        return rest;
      });
      qc.invalidateQueries({ queryKey: ["runtime-settings"] });
    } catch (e) {
      const err = e as ApiError;
      toast.push({ kind: "error", message: `${s.key}: ${err.message}` });
    } finally {
      setBusyKey(null);
    }
  }

  async function reset(s: RuntimeSetting) {
    setBusyKey(s.key);
    try {
      await deleteJson(`/api/settings/${s.key}`);
      toast.push({ kind: "ok", message: `${s.key} reset to baseline` });
      setDrafts((d) => {
        const { [s.key]: _drop, ...rest } = d;
        return rest;
      });
      qc.invalidateQueries({ queryKey: ["runtime-settings"] });
    } catch (e) {
      const err = e as ApiError;
      toast.push({ kind: "error", message: `${s.key}: ${err.message}` });
    } finally {
      setBusyKey(null);
    }
  }

  const byCategory = new Map<string, RuntimeSetting[]>();
  for (const s of q.data?.settings ?? []) {
    const list = byCategory.get(s.category) ?? [];
    list.push(s);
    byCategory.set(s.category, list);
  }

  return (
    <section style={{ marginTop: 28 }}>
      <div className="mb-3">
        <div className="eyebrow">runtime settings</div>
        <h2
          className="font-serif"
          style={{ margin: "4px 0 0", fontSize: 20, fontWeight: 400, letterSpacing: "-0.01em", color: "var(--text)" }}
        >
          Operational values — live, audited, no restart
        </h2>
        <p className="text-xs text-ink-muted" style={{ maxWidth: "72ch", marginTop: 6 }}>
          Overrides are stored in the database and hot-reloaded by every service. Reset returns a
          value to its baseline (the env var when set, else the code default). Secrets and
          endpoints stay in <code className="font-mono">.env</code> by design.
        </p>
      </div>

      {q.isLoading && <Skeleton className="h-24 w-full" />}
      {q.isError && <ErrorBanner code={q.error.code} message={q.error.message} />}

      <div className="grid grid-cols-1 gap-4">
        {[...byCategory.entries()].map(([category, rows]) => (
          <Card key={category} title={category} subtitle={`${rows.length} setting${rows.length === 1 ? "" : "s"}`}>
            <div className="space-y-4">
              {rows.map((s) => {
                const draft = s.key in drafts ? drafts[s.key] : s.value;
                const dirty = s.key in drafts && String(drafts[s.key]) !== String(s.value);
                return (
                  <div key={s.key} className="flex items-start justify-between gap-4"
                       style={{ borderBottom: "1px solid var(--line, rgba(0,0,0,0.06))", paddingBottom: 12 }}>
                    <div style={{ minWidth: 0 }}>
                      <div className="flex items-center gap-2">
                        <span className="font-mono text-sm text-ink-primary">{s.key}</span>
                        <span
                          className="font-mono"
                          style={{
                            fontSize: 10,
                            padding: "1px 6px",
                            borderRadius: 8,
                            background: s.overridden ? "var(--accent)" : "transparent",
                            color: s.overridden ? "#fff" : "var(--muted)",
                            border: s.overridden ? "none" : "1px solid var(--line, rgba(0,0,0,0.15))",
                          }}
                        >
                          {s.overridden ? "override" : "baseline"}
                        </span>
                      </div>
                      <p className="text-xs text-ink-muted m-0" style={{ marginTop: 4, maxWidth: "56ch" }}>
                        {s.description}
                        {s.env_var && <span className="font-mono"> · env {s.env_var}</span>}
                        {s.min != null && s.max != null && (
                          <span className="font-mono"> · {s.min}–{s.max}</span>
                        )}
                        {s.overridden && s.updated_by && (
                          <span> · set by {s.updated_by}</span>
                        )}
                      </p>
                    </div>
                    <div className="flex items-center gap-2" style={{ flexShrink: 0 }}>
                      {s.type === "bool" ? (
                        <input
                          type="checkbox"
                          checked={Boolean(draft)}
                          onChange={(e) => setDrafts((d) => ({ ...d, [s.key]: e.target.checked }))}
                          style={{ accentColor: "var(--accent)", width: 16, height: 16 }}
                        />
                      ) : s.choices ? (
                        <select
                          value={String(draft)}
                          onChange={(e) => setDrafts((d) => ({ ...d, [s.key]: e.target.value }))}
                          className="font-mono text-xs"
                          style={{ padding: "4px 6px", background: "var(--bg-raised, transparent)", color: "var(--text)" }}
                        >
                          {s.choices.map((c) => (
                            <option key={c} value={c}>{c}</option>
                          ))}
                        </select>
                      ) : (
                        <input
                          type={s.type === "int" || s.type === "float" ? "number" : "text"}
                          value={String(draft)}
                          min={s.min ?? undefined}
                          max={s.max ?? undefined}
                          onChange={(e) => setDrafts((d) => ({ ...d, [s.key]: e.target.value }))}
                          className="font-mono text-xs"
                          style={{ width: 110, padding: "4px 6px", background: "var(--bg-raised, transparent)", color: "var(--text)" }}
                        />
                      )}
                      <button
                        onClick={() => save(s)}
                        disabled={!dirty || busyKey === s.key}
                        className="btn-primary"
                        style={{ height: 26, padding: "0 10px", fontSize: 11 }}
                      >
                        Save
                      </button>
                      <button
                        onClick={() => reset(s)}
                        disabled={!s.overridden || busyKey === s.key}
                        className="btn-ghost"
                        style={{ height: 26, padding: "0 10px", fontSize: 11 }}
                      >
                        Reset
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          </Card>
        ))}
      </div>
    </section>
  );
}

function SignOutButton() {
  const nav = useNavigate();
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  async function onClick() {
    setBusy(true);
    try {
      await postJson("/api/logout");
    } catch {
      /* fall through */
    }
    qc.clear();
    nav("/login", { replace: true });
  }
  return (
    <button onClick={onClick} disabled={busy} className="btn-ghost text-xs">
      {busy ? "Signing out…" : "Sign out"}
    </button>
  );
}

// ─── Appearance ───────────────────────────────────────────────────────

function previewRipple(on: boolean) {
  (window as unknown as { __ripple_preview?: (m: boolean) => void }).__ripple_preview?.(on);
}

function PortalSettingsPanel() {
  const toast = useToast();
  // "Committed" snapshot (what's persisted) vs the live "draft" the controls edit.
  const savedRef = useRef<PortalSettings>(loadSettings());
  const [draft, setDraft] = useState<PortalSettings>(savedRef.current);

  // Reflect every draft change into the live DOM + ripple canvas.
  useEffect(() => {
    applyToDocument(draft);
    previewRipple(draft.motion);
  }, [draft]);

  // Leaving the page without saving reverts the live preview to the saved values.
  useEffect(() => {
    return () => {
      applyToDocument(savedRef.current);
      previewRipple(savedRef.current.motion);
    };
  }, []);

  const dirty = !equal(draft, savedRef.current);

  function patch(p: Partial<PortalSettings>) {
    setDraft((d) => ({ ...d, ...p }));
  }
  function onSave() {
    saveSettings(draft);
    savedRef.current = draft;
    setDraft({ ...draft });
    toast.push({ kind: "ok", message: "Portal settings saved" });
  }
  function onDiscard() {
    setDraft(savedRef.current);
  }
  function onResetAll() {
    if (!window.confirm("Reset portal appearance to defaults in this browser?")) return;
    const d = resetSettings();
    savedRef.current = d;
    setDraft(d);
    applyToDocument(d);
    previewRipple(d.motion);
    toast.push({ kind: "ok", message: "Portal settings reset to defaults" });
  }

  return (
    <section style={{ marginTop: 28 }}>
      <div className="flex items-baseline justify-between mb-3" style={{ gap: 12 }}>
        <div>
          <div className="eyebrow">portal settings</div>
          <h2
            className="font-serif"
            style={{ margin: "4px 0 0", fontSize: 20, fontWeight: 400, letterSpacing: "-0.01em", color: "var(--text)" }}
          >
            Appearance
          </h2>
        </div>
        <div className="flex items-center gap-3">
          {dirty && (
            <span className="font-mono" style={{ fontSize: 11, color: "var(--run-t)" }}>
              unsaved changes
            </span>
          )}
          <button onClick={onDiscard} className="btn-ghost" disabled={!dirty}>
            Discard
          </button>
          <button onClick={onSave} className="btn-primary" disabled={!dirty}>
            Save
          </button>
        </div>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <Card title="Background" subtitle="Quiet ripples behind the page">
          <div className="space-y-4">
            <Toggle
              label="Background motion"
              hint="Cursor-reactive ripples"
              checked={draft.motion}
              onChange={(v) => patch({ motion: v })}
            />
            <p className="text-xs text-ink-muted m-0" style={{ maxWidth: "48ch" }}>
              Cool Mist is the fixed base theme. The ripples are decorative and never touch text
              contrast (they render only in the gutters). They are always disabled when your system
              requests <span className="font-mono">reduced motion</span>.
            </p>
          </div>
        </Card>

        <Card title="Typography" subtitle="Text size + line height">
          <div className="space-y-4">
            <Slider
              label="Base text size"
              min={12}
              max={18}
              step={1}
              value={draft.baseFontPx}
              onChange={(v) => patch({ baseFontPx: v })}
              format={(v) => `${v}px`}
            />
            <div>
              <div className="flex items-center justify-between mb-1">
                <label className="text-xs text-ink-muted">Line height</label>
              </div>
              <div className="flex gap-2">
                {(["compact", "normal", "comfortable"] as Density[]).map((d) => (
                  <button
                    key={d}
                    type="button"
                    onClick={() => patch({ density: d })}
                    className={draft.density === d ? "btn-primary" : "btn-ghost"}
                    style={{ height: 28, padding: "0 12px", fontSize: 12 }}
                  >
                    {d}
                  </button>
                ))}
              </div>
            </div>
          </div>
        </Card>
      </div>

      <div className="mt-4">
        <Card title="Danger zone">
          <div className="flex items-center justify-between gap-3">
            <p className="text-sm text-ink-secondary m-0" style={{ maxWidth: "60ch" }}>
              Reset every portal-appearance setting in this browser to the defaults. Doesn't touch
              backend state.
            </p>
            <button onClick={onResetAll} className="btn-danger">
              Reset all to defaults
            </button>
          </div>
        </Card>
      </div>
    </section>
  );
}

// ─── tiny widgets ─────────────────────────────────────────────────────

function Slider({
  label,
  hint,
  min,
  max,
  step,
  value,
  onChange,
  format,
}: {
  label: string;
  hint?: string;
  min: number;
  max: number;
  step: number;
  value: number;
  onChange: (v: number) => void;
  format: (v: number) => string;
}) {
  return (
    <div>
      <div className="flex items-center justify-between mb-1">
        <label className="text-xs text-ink-muted">
          {label}
          {hint && (
            <span className="font-mono" style={{ fontSize: 10.5, color: "var(--muted)", marginLeft: 6 }}>
              · {hint}
            </span>
          )}
        </label>
        <span className="font-mono" style={{ fontSize: 11, color: "var(--muted)" }}>
          {format(value)}
        </span>
      </div>
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        style={{ width: "100%", cursor: "pointer", accentColor: "var(--accent)" }}
      />
    </div>
  );
}

function Toggle({
  label,
  hint,
  checked,
  onChange,
}: {
  label: string;
  hint?: string;
  checked: boolean;
  onChange: (v: boolean) => void;
}) {
  return (
    <label className="flex items-center gap-3 cursor-pointer">
      <input
        type="checkbox"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
        style={{ accentColor: "var(--accent)", width: 16, height: 16 }}
      />
      <span className="text-sm text-ink-primary">
        {label}
        {hint && (
          <span className="font-mono" style={{ fontSize: 10.5, color: "var(--muted)", marginLeft: 6 }}>
            · {hint}
          </span>
        )}
      </span>
    </label>
  );
}
