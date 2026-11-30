import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AnimatePresence, motion } from "framer-motion";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  Card,
  ErrorBanner,
  PageTitle,
  Skeleton,
} from "../components/Card";
import { Drawer } from "../components/Drawer";
import { ProjectChip } from "../components/ProjectChip";
import { useToast } from "../components/Toast";
import {
  deleteJson,
  fetchJson,
  postJson,
  putJson,
  type ApiError,
} from "../lib/api";
import { ENGINE_TENANTS, projectFromSlug } from "../lib/engines";

/* ── backend contracts (se_engine/admin/routes/api_keys.py) ─────────── */

// GET /api/api-keys — list entries NEVER include the raw key or its hash.
type ApiKey = {
  id: number;
  name: string;
  engine: string;
  webex_email: string;
  service_account: boolean;
  scopes: string[];
  roles: string[];
  user_active: boolean;
  created_at: string;
  expires_at: string | null;
  last_used_at: string | null;
};

type KeysResponse = { keys: ApiKey[]; engines: Record<string, string> };

// POST /api/api-keys response — the only time the raw `key` is returned.
type MintedKey = {
  id: number;
  key: string;
  name: string;
  engine: string;
  webex_email: string;
  service_account: boolean;
  roles: string[];
  scopes: string[];
  expires_at: string | null;
  created_at: string;
};

// Shape returned by the shared users endpoint (reused by UsersPage/TokensPage).
type User = {
  id: number;
  webex_email: string;
  display_name: string | null;
  active: boolean;
  roles: string[];
};

type Role = { name: string; description: string | null };

const SVC_DOMAIN = "se-engine.internal";

export function ApiKeysPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const [minted, setMinted] = useState<MintedKey | null>(null);
  const [editKey, setEditKey] = useState<ApiKey | null>(null);

  const list = useQuery<KeysResponse, ApiError>({
    queryKey: ["api-keys"],
    queryFn: () => fetchJson<KeysResponse>("/api/api-keys"),
  });

  const revoke = useMutation<unknown, ApiError, number>({
    mutationFn: (id) => deleteJson(`/api/api-keys/${id}`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["api-keys"] });
      toast.push({ kind: "ok", message: "API key revoked" });
    },
    onError: (e) =>
      toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  function confirmRevoke(k: ApiKey) {
    if (
      window.confirm(
        `Revoke "${k.name}" (acts as ${k.webex_email})? Any client using it will stop working immediately.`,
      )
    ) {
      revoke.mutate(k.id);
    }
  }

  const engineNames = list.data?.engines ?? {};

  return (
    <>
      <PageTitle
        title="API Keys"
        hint="Mint cross-engine /v1 REST keys. Each key acts as a principal — a per-engine service account (recommended) or an existing user — with role-based access. Raw keys are shown once at creation and never stored in plaintext."
      />

      <div
        className="mb-5 flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-xl px-4 py-3"
        style={{ background: "var(--surface-2)", border: "1px solid var(--hairline)" }}
      >
        <span className="text-sm text-ink-secondary">API documentation:</span>
        <Link to="/api-docs/database" className="text-sm text-accent font-medium">
          Database API reference →
        </Link>
        <span className="text-xs text-ink-muted">
          the read-only <code className="font-mono">/api/database/*</code> browser
          API (OpenAPI 3.1)
        </span>
      </div>

      <MintForm onMinted={setMinted} />

      <div className="mt-6">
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
        {list.data && list.data.keys.length === 0 && (
          <Card>
            <div className="text-center py-8 text-ink-muted text-sm">
              No API keys yet. Mint one above to let an engine call the /v1 API.
            </div>
          </Card>
        )}
        {list.data && list.data.keys.length > 0 && (
          <Card title="Keys" subtitle={`${list.data.keys.length} active`}>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-xs uppercase tracking-wider text-ink-muted">
                    <th className="text-left py-2 pr-4">Name</th>
                    <th className="text-left py-2 pr-4">Engine</th>
                    <th className="text-left py-2 pr-4">Acts as</th>
                    <th className="text-left py-2 pr-4">Roles</th>
                    <th className="text-left py-2 pr-4">Scopes</th>
                    <th className="text-left py-2 pr-4">Created</th>
                    <th className="text-left py-2 pr-4">Expires</th>
                    <th className="text-left py-2 pr-4">Last used</th>
                    <th className="text-right py-2">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {list.data.keys.map((k) => (
                    <tr key={k.id} className="border-t border-border-subtle/40">
                      <td className="py-2 pr-4 text-ink-primary">{k.name}</td>
                      <td className="py-2 pr-4 whitespace-nowrap">
                        <ProjectChip
                          project={projectFromSlug(k.engine)}
                          title={engineNames[k.engine] ?? k.engine}
                        />
                      </td>
                      <td className="py-2 pr-4">
                        <div className="flex items-center flex-wrap gap-1.5">
                          <span className="font-mono text-xs">
                            {k.webex_email}
                          </span>
                          {k.service_account && (
                            <span className="pill">service</span>
                          )}
                          {!k.user_active && (
                            <span className="pill-disabled">user disabled</span>
                          )}
                        </div>
                      </td>
                      <td className="py-2 pr-4">
                        <div className="flex items-center flex-wrap gap-1">
                          {k.roles.length === 0 && (
                            <span className="text-ink-muted text-xs">—</span>
                          )}
                          {k.roles.map((r) => (
                            <span
                              key={r}
                              className="pill bg-accent/10 text-accent border border-accent/30"
                            >
                              {r}
                            </span>
                          ))}
                          {k.service_account && (
                            <button
                              onClick={() => setEditKey(k)}
                              className="btn-ghost"
                              style={{ height: 24, padding: "0 9px", fontSize: 11 }}
                              title="Edit the service account's roles"
                            >
                              edit
                            </button>
                          )}
                        </div>
                      </td>
                      <td className="py-2 pr-4">
                        <div className="flex flex-wrap gap-1">
                          {k.scopes.map((s) => (
                            <span key={s} className="pill-accent">
                              {s}
                            </span>
                          ))}
                        </div>
                      </td>
                      <td className="py-2 pr-4 text-xs text-ink-muted whitespace-nowrap">
                        {fmt(k.created_at)}
                      </td>
                      <td className="py-2 pr-4 text-xs text-ink-muted whitespace-nowrap">
                        {k.expires_at ? fmt(k.expires_at) : "never"}
                      </td>
                      <td className="py-2 pr-4 text-xs text-ink-muted whitespace-nowrap">
                        {k.last_used_at ? fmt(k.last_used_at) : "—"}
                      </td>
                      <td className="py-2 text-right whitespace-nowrap">
                        <button
                          onClick={() => confirmRevoke(k)}
                          disabled={revoke.isPending}
                          className="btn-danger disabled:opacity-40"
                        >
                          Revoke
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>
        )}
      </div>

      <Drawer
        open={editKey !== null}
        onClose={() => setEditKey(null)}
        title={editKey ? `Roles — ${editKey.name}` : "Roles"}
      >
        {editKey && (
          <KeyRolesForm
            key={editKey.id}
            apiKey={editKey}
            onDone={() => setEditKey(null)}
          />
        )}
      </Drawer>

      <KeyRevealModal minted={minted} onClose={() => setMinted(null)} />
    </>
  );
}

/* ── mint form ──────────────────────────────────────────────────────── */

type Principal = "service" | "user";

function MintForm({ onMinted }: { onMinted: (k: MintedKey) => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [name, setName] = useState("");
  const [engine, setEngine] = useState("");
  const [principal, setPrincipal] = useState<Principal>("service");
  const [email, setEmail] = useState("");
  const [roles, setRoles] = useState<string[]>([]);
  const [writeScope, setWriteScope] = useState(false);
  const [sideEffectScope, setSideEffectScope] = useState(false);
  const [expiryDays, setExpiryDays] = useState("");

  // Reuse the same users endpoint (and query key) as UsersPage/TokensPage so
  // the "existing user" picker only offers known users.
  const users = useQuery<{ users: User[] }, ApiError>({
    queryKey: ["users", ""],
    queryFn: () => fetchJson<{ users: User[] }>("/api/users"),
  });

  // Same roles query shape as UsersPage.
  const rolesQ = useQuery<{ roles: Role[] }, ApiError>({
    queryKey: ["roles"],
    queryFn: () => fetchJson<{ roles: Role[] }>("/api/roles"),
  });

  const mint = useMutation<MintedKey, ApiError, void>({
    mutationFn: () => {
      const days = expiryDays.trim() === "" ? null : Number(expiryDays);
      const body: Record<string, unknown> = {
        name: name.trim(),
        engine,
        roles,
        // api:read is always sent; api:write is opt-in; api:side-effects (real
        // Webex rooms/messages) is a further opt-in and implies write.
        scopes: [
          "api:read",
          ...(writeScope || sideEffectScope ? ["api:write"] : []),
          ...(sideEffectScope ? ["api:side-effects"] : []),
        ],
        expires_days: days,
      };
      if (principal === "service") body.service_account = true;
      else body.webex_email = email;
      return postJson<MintedKey>("/api/api-keys", body);
    },
    onSuccess: (data) => {
      qc.invalidateQueries({ queryKey: ["api-keys"] });
      // A service-account mint may have provisioned a new app.users row.
      qc.invalidateQueries({ queryKey: ["users"] });
      onMinted(data);
      toast.push({ kind: "ok", message: "API key minted" });
      setName("");
      setEngine("");
      setPrincipal("service");
      setEmail("");
      setRoles([]);
      setWriteScope(false);
      setSideEffectScope(false);
      setExpiryDays("");
    },
    onError: (e) =>
      toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  function toggleRole(r: string) {
    setRoles((prev) =>
      prev.includes(r) ? prev.filter((x) => x !== r) : [...prev, r],
    );
  }

  const expiryInvalid =
    expiryDays.trim() !== "" &&
    (!Number.isInteger(Number(expiryDays)) || Number(expiryDays) < 1);

  const canSubmit =
    name.trim() !== "" &&
    engine !== "" &&
    (principal === "service" || email !== "") &&
    !expiryInvalid &&
    !mint.isPending;

  return (
    <Card
      title="Mint API key"
      subtitle="a named /v1 key, bound to an engine and a principal"
    >
      <div className="grid grid-cols-1 md:grid-cols-[2fr_2fr_1fr] gap-3">
        <label className="block">
          <span className="text-xs text-ink-muted">Name</span>
          <input
            className="input w-full mt-1"
            placeholder="e.g. engine-3 governance sync"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        </label>
        <label className="block">
          <span className="text-xs text-ink-muted">Engine</span>
          <select
            className="input w-full mt-1"
            value={engine}
            onChange={(e) => setEngine(e.target.value)}
          >
            <option value="">— pick a project —</option>
            {ENGINE_TENANTS.map((t) => (
              <option key={t.slug} value={t.slug}>
                P{t.num} — {t.full}
              </option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className="text-xs text-ink-muted">Expiry (days)</span>
          <input
            className="input w-full mt-1"
            type="number"
            min={1}
            step={1}
            placeholder="never"
            value={expiryDays}
            onChange={(e) => setExpiryDays(e.target.value)}
          />
        </label>
      </div>

      <div className="mt-4">
        <span className="text-xs text-ink-muted">Acts as</span>
        <div className="flex flex-wrap gap-x-5 gap-y-2 mt-1">
          <label className="flex items-center gap-2 text-sm cursor-pointer">
            <input
              type="radio"
              name="apikey-principal"
              checked={principal === "service"}
              onChange={() => setPrincipal("service")}
              style={{ accentColor: "var(--accent)" }}
            />
            <span>
              Service account{" "}
              <span className="text-xs text-ink-muted">(recommended)</span>
            </span>
          </label>
          <label className="flex items-center gap-2 text-sm cursor-pointer">
            <input
              type="radio"
              name="apikey-principal"
              checked={principal === "user"}
              onChange={() => setPrincipal("user")}
              style={{ accentColor: "var(--accent)" }}
            />
            Existing user
          </label>
        </div>
        {principal === "service" ? (
          <p className="text-xs text-ink-muted mt-2">
            The key acts as{" "}
            <code className="font-mono text-ink-secondary">
              {engine
                ? `svc-${engine}@${SVC_DOMAIN}`
                : `svc-<engine>@${SVC_DOMAIN}`}
            </code>{" "}
            — auto-provisioned with exactly the roles selected below.
          </p>
        ) : (
          <div className="mt-2">
            <select
              className="input w-full md:w-auto md:min-w-[280px]"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              disabled={users.isLoading}
            >
              <option value="">
                {users.isLoading ? "loading users…" : "— pick a user —"}
              </option>
              {users.data?.users.map((u) => (
                <option key={u.id} value={u.webex_email}>
                  {u.webex_email}
                  {u.active ? "" : " (disabled)"}
                </option>
              ))}
            </select>
            <p className="text-xs text-ink-muted mt-1">
              The key shares this user&apos;s permissions; roles selected below
              are additionally granted to the user.
            </p>
          </div>
        )}
      </div>

      <div className="mt-4">
        <span className="text-xs text-ink-muted">Roles</span>
        <div className="flex flex-wrap gap-1.5 mt-1">
          {rolesQ.isLoading && <Skeleton className="h-6 w-48" />}
          {rolesQ.data && rolesQ.data.roles.length === 0 && (
            <span className="text-xs text-ink-muted">
              No roles yet — create them in Identity → Users &amp; roles.
            </span>
          )}
          {rolesQ.data?.roles.map((r) => {
            const on = roles.includes(r.name);
            return (
              <button
                key={r.name}
                type="button"
                aria-pressed={on}
                onClick={() => toggleRole(r.name)}
                title={r.description ?? undefined}
                className={
                  on
                    ? "pill bg-accent/10 text-accent border border-accent/30 cursor-pointer"
                    : "pill cursor-pointer hover:border-accent/30"
                }
              >
                {r.name}
              </button>
            );
          })}
        </div>
        <p className="text-xs text-ink-muted mt-1">
          Default deny: a key with no roles can authenticate but reach nothing.
        </p>
        {rolesQ.isError && (
          <div className="mt-2">
            <ErrorBanner
              code={rolesQ.error.code}
              message={rolesQ.error.message}
            />
          </div>
        )}
      </div>

      <div className="mt-4 flex flex-wrap items-end justify-between gap-3">
        <div>
          <span className="text-xs text-ink-muted">Scopes</span>
          <div className="flex flex-wrap gap-x-5 gap-y-2 mt-1">
            <label className="flex items-center gap-2 text-sm cursor-not-allowed">
              <input
                type="checkbox"
                checked
                disabled
                style={{ accentColor: "var(--accent)" }}
              />
              <span>
                Read{" "}
                <code className="font-mono text-xs text-ink-secondary">
                  (api:read)
                </code>
              </span>
            </label>
            <label className="flex items-center gap-2 text-sm cursor-pointer">
              <input
                type="checkbox"
                checked={writeScope || sideEffectScope}
                disabled={sideEffectScope}
                onChange={(e) => setWriteScope(e.target.checked)}
                style={{ accentColor: "var(--accent)" }}
              />
              <span>
                Write{" "}
                <code className="font-mono text-xs text-ink-secondary">
                  (api:write)
                </code>
              </span>
            </label>
            <label className="flex items-center gap-2 text-sm cursor-pointer">
              <input
                type="checkbox"
                checked={sideEffectScope}
                onChange={(e) => setSideEffectScope(e.target.checked)}
                style={{ accentColor: "var(--accent)" }}
              />
              <span>
                Webex side-effects{" "}
                <code className="font-mono text-xs text-ink-secondary">
                  (api:side-effects)
                </code>
              </span>
            </label>
          </div>
          <p className="text-xs text-ink-muted mt-1">
            Side-effects lets the key trigger real Webex rooms/messages
            (escalate&nbsp;TAC, create&nbsp;case&nbsp;space) — implies write.
          </p>
        </div>
        <button
          onClick={() => mint.mutate()}
          disabled={!canSubmit}
          className="btn-primary disabled:opacity-40 disabled:cursor-not-allowed"
        >
          {mint.isPending ? "Minting…" : "Mint key"}
        </button>
      </div>

      {users.isError && (
        <div className="mt-2">
          <ErrorBanner code={users.error.code} message={users.error.message} />
        </div>
      )}
    </Card>
  );
}

/* ── service-account role editor (Drawer body) ──────────────────────── */

function KeyRolesForm({
  apiKey,
  onDone,
}: {
  apiKey: ApiKey;
  onDone: () => void;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const [selected, setSelected] = useState<string[]>(apiKey.roles);

  const rolesQ = useQuery<{ roles: Role[] }, ApiError>({
    queryKey: ["roles"],
    queryFn: () => fetchJson<{ roles: Role[] }>("/api/roles"),
  });

  const save = useMutation<unknown, ApiError, void>({
    mutationFn: () =>
      putJson(`/api/api-keys/${apiKey.id}/roles`, { roles: selected }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["api-keys"] });
      qc.invalidateQueries({ queryKey: ["users"] });
      toast.push({ kind: "ok", message: "Service-account roles updated" });
      onDone();
    },
    onError: (e) =>
      toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  function toggle(r: string, on: boolean) {
    setSelected((prev) =>
      on ? [...prev.filter((x) => x !== r), r] : prev.filter((x) => x !== r),
    );
  }

  return (
    <div>
      <p className="text-sm text-ink-secondary mb-1">
        Replaces the role set of{" "}
        <code className="font-mono text-xs">{apiKey.webex_email}</code>.
      </p>
      <p className="text-xs text-ink-muted mb-4">
        Roles bind to the service account, so every key acting as it is
        affected. Changes apply live (the authz cache is flushed).
      </p>

      {rolesQ.isLoading && <Skeleton className="h-24" />}
      {rolesQ.isError && (
        <ErrorBanner code={rolesQ.error.code} message={rolesQ.error.message} />
      )}
      {rolesQ.data && (
        <div className="divide-y divide-border-subtle/40">
          {rolesQ.data.roles.length === 0 && (
            <div className="text-sm text-ink-muted py-2">
              No roles exist yet — create them in Identity → Users &amp; roles.
            </div>
          )}
          {rolesQ.data.roles.map((r) => (
            <label
              key={r.name}
              className="flex items-center gap-3 py-2 cursor-pointer"
            >
              <input
                type="checkbox"
                checked={selected.includes(r.name)}
                onChange={(e) => toggle(r.name, e.target.checked)}
                style={{ accentColor: "var(--accent)" }}
              />
              <span className="min-w-0">
                <span className="font-mono text-sm text-ink-primary block">
                  {r.name}
                </span>
                {r.description && (
                  <span className="text-xs text-ink-muted block truncate">
                    {r.description}
                  </span>
                )}
              </span>
            </label>
          ))}
        </div>
      )}

      <div className="mt-6 flex justify-end gap-2">
        <button onClick={onDone} className="btn-ghost">
          Cancel
        </button>
        <button
          onClick={() => save.mutate()}
          disabled={save.isPending}
          className="btn-primary disabled:opacity-40"
        >
          {save.isPending ? "Saving…" : "Save roles"}
        </button>
      </div>
    </div>
  );
}

/* ── show-once key reveal ───────────────────────────────────────────── */

/**
 * Show-once reveal for a freshly minted API key. The raw secret is never
 * returned by GET /api/api-keys, so this modal is the only surface that
 * displays it — prominent, copyable, and explicit that it won't reappear.
 */
function KeyRevealModal({
  minted,
  onClose,
}: {
  minted: MintedKey | null;
  onClose: () => void;
}) {
  const toast = useToast();
  const [copied, setCopied] = useState(false);

  // Fresh reveal → reset the copy affordance.
  useEffect(() => {
    setCopied(false);
  }, [minted]);

  // Esc dismisses, mirroring the Drawer component.
  useEffect(() => {
    if (!minted) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [minted, onClose]);

  async function copy(raw: string) {
    try {
      await navigator.clipboard.writeText(raw);
      setCopied(true);
      toast.push({ kind: "ok", message: "Key copied to clipboard" });
    } catch {
      toast.push({
        kind: "error",
        message: "Copy failed — select the key and copy it manually",
      });
    }
  }

  return (
    <AnimatePresence>
      {minted && (
        <motion.div
          key="apikey-reveal"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.16 }}
          onClick={onClose}
          className="fixed inset-0 z-40 flex items-center justify-center p-4"
          style={{
            background: "rgba(58,82,97,0.28)",
            backdropFilter: "blur(3px)",
            WebkitBackdropFilter: "blur(3px)",
          }}
        >
          <motion.div
            initial={{ scale: 0.96, opacity: 0, y: 8 }}
            animate={{ scale: 1, opacity: 1, y: 0 }}
            exit={{ scale: 0.98, opacity: 0 }}
            transition={{ type: "spring", stiffness: 320, damping: 30 }}
            onClick={(e) => e.stopPropagation()}
            className="card w-full"
            style={{ maxWidth: 560 }}
            role="dialog"
            aria-modal="true"
            aria-label="New API key"
          >
            <div className="eyebrow">portal · new api key</div>
            <h2 className="text-[17px] font-semibold text-ink-primary mt-1 mb-3">
              Store this key now
            </h2>

            <div
              role="alert"
              className="rounded-xl p-3 text-sm mb-4"
              style={{
                border: "1px solid #e8d8d2",
                background: "var(--err-bg)",
                color: "var(--err-t)",
              }}
            >
              This is the only time the raw key will be shown. Copy it and
              store it securely — it will not be displayed again.
            </div>

            <div className="text-xs text-ink-muted mb-1">Key</div>
            <div className="flex items-stretch gap-2 mb-4">
              <code
                className="flex-1 font-mono text-xs break-all rounded-md p-3 text-ink-primary"
                style={{
                  background: "var(--surface-2)",
                  border: "1px solid var(--hairline)",
                }}
              >
                {minted.key}
              </code>
              <button
                onClick={() => copy(minted.key)}
                className="btn-primary shrink-0"
              >
                {copied ? "Copied" : "Copy"}
              </button>
            </div>

            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs mb-5">
              <dt className="text-ink-muted">Name</dt>
              <dd className="font-mono text-ink-secondary">{minted.name}</dd>
              <dt className="text-ink-muted">Engine</dt>
              <dd className="font-mono text-ink-secondary">{minted.engine}</dd>
              <dt className="text-ink-muted">Acts as</dt>
              <dd className="font-mono text-ink-secondary">
                {minted.webex_email}
                {minted.service_account ? " (service account)" : ""}
              </dd>
              <dt className="text-ink-muted">Roles</dt>
              <dd className="font-mono text-ink-secondary">
                {minted.roles.join(", ") || "—"}
              </dd>
              <dt className="text-ink-muted">Scopes</dt>
              <dd className="font-mono text-ink-secondary">
                {minted.scopes.join(", ") || "—"}
              </dd>
              <dt className="text-ink-muted">Expires</dt>
              <dd className="font-mono text-ink-secondary">
                {minted.expires_at ? fmt(minted.expires_at) : "never"}
              </dd>
            </dl>

            <div className="flex justify-end">
              <button onClick={onClose} className="btn-ghost">
                I&apos;ve stored it — done
              </button>
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}

function fmt(iso: string): string {
  return new Date(iso).toLocaleString();
}
