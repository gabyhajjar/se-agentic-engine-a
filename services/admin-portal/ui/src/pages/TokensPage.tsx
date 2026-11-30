import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AnimatePresence, motion } from "framer-motion";
import { useEffect, useState } from "react";
import {
  Card,
  ErrorBanner,
  PageTitle,
  Skeleton,
} from "../components/Card";
import { useToast } from "../components/Toast";
import {
  deleteJson,
  fetchJson,
  postJson,
  type ApiError,
} from "../lib/api";

// GET /api/tokens returns a bare array — no secret is ever included.
type ApiToken = {
  id: string;
  webex_email: string;
  scopes: string[];
  created_at: string;
  expires_at: string | null;
  last_used_at: string | null;
};

// POST /api/tokens response — the only time the raw `token` is returned.
type MintedToken = {
  id: string;
  token: string;
  webex_email: string;
  scopes: string[];
  expires_at: string | null;
  created_at: string;
};

// Shape returned by the shared users endpoint (reused by UsersPage).
type User = {
  id: number;
  webex_email: string;
  display_name: string | null;
  active: boolean;
  roles: string[];
};

const DEFAULT_SCOPES = "mcp:read";

export function TokensPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const [minted, setMinted] = useState<MintedToken | null>(null);

  const list = useQuery<ApiToken[], ApiError>({
    queryKey: ["tokens"],
    queryFn: () => fetchJson<ApiToken[]>("/api/tokens"),
  });

  const revoke = useMutation<unknown, ApiError, string>({
    mutationFn: (id) => deleteJson(`/api/tokens/${encodeURIComponent(id)}`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["tokens"] });
      toast.push({ kind: "ok", message: "Token revoked" });
    },
    onError: (e) =>
      toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  function confirmRevoke(t: ApiToken) {
    if (
      window.confirm(
        `Revoke this token for ${t.webex_email}? Any client using it will stop working immediately.`,
      )
    ) {
      revoke.mutate(t.id);
    }
  }

  return (
    <>
      <PageTitle
        title="API Tokens"
        hint="Mint MCP tokens, assign them to users, and revoke them. Raw tokens are shown once at creation and never stored in plaintext."
      />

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
        {list.data && list.data.length === 0 && (
          <Card>
            <div className="text-center py-8 text-ink-muted text-sm">
              No API tokens yet. Mint one above to grant a user MCP access.
            </div>
          </Card>
        )}
        {list.data && list.data.length > 0 && (
          <Card title="Tokens" subtitle={`${list.data.length} active`}>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-xs uppercase tracking-wider text-ink-muted">
                    <th className="text-left py-2 pr-4">User</th>
                    <th className="text-left py-2 pr-4">Scopes</th>
                    <th className="text-left py-2 pr-4">Created</th>
                    <th className="text-left py-2 pr-4">Expires</th>
                    <th className="text-left py-2 pr-4">Last used</th>
                    <th className="text-right py-2">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {list.data.map((t) => (
                    <tr key={t.id} className="border-t border-border-subtle/40">
                      <td className="py-2 pr-4 font-mono text-xs">
                        {t.webex_email}
                      </td>
                      <td className="py-2 pr-4">
                        <div className="flex flex-wrap gap-1">
                          {t.scopes.length === 0 && (
                            <span className="text-ink-muted text-xs">—</span>
                          )}
                          {t.scopes.map((s) => (
                            <span key={s} className="pill-accent">
                              {s}
                            </span>
                          ))}
                        </div>
                      </td>
                      <td className="py-2 pr-4 text-xs text-ink-muted whitespace-nowrap">
                        {fmt(t.created_at)}
                      </td>
                      <td className="py-2 pr-4 text-xs text-ink-muted whitespace-nowrap">
                        {t.expires_at ? fmt(t.expires_at) : "never"}
                      </td>
                      <td className="py-2 pr-4 text-xs text-ink-muted whitespace-nowrap">
                        {t.last_used_at ? fmt(t.last_used_at) : "—"}
                      </td>
                      <td className="py-2 text-right whitespace-nowrap">
                        <button
                          onClick={() => confirmRevoke(t)}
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

      <TokenRevealModal minted={minted} onClose={() => setMinted(null)} />
    </>
  );
}

function MintForm({ onMinted }: { onMinted: (t: MintedToken) => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [email, setEmail] = useState("");
  const [scopes, setScopes] = useState(DEFAULT_SCOPES);
  const [expiryDays, setExpiryDays] = useState("");

  // Reuse the same users endpoint (and query key) as UsersPage so the
  // "assign to user" picker only offers known users.
  const users = useQuery<{ users: User[] }, ApiError>({
    queryKey: ["users", ""],
    queryFn: () => fetchJson<{ users: User[] }>("/api/users"),
  });

  const mint = useMutation<MintedToken, ApiError, void>({
    mutationFn: () => {
      const parsedScopes = scopes
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const days = expiryDays.trim() === "" ? null : Number(expiryDays);
      return postJson<MintedToken>("/api/tokens", {
        webex_email: email,
        scopes: parsedScopes.length > 0 ? parsedScopes : [DEFAULT_SCOPES],
        expires_days: days,
      });
    },
    onSuccess: (data) => {
      qc.invalidateQueries({ queryKey: ["tokens"] });
      onMinted(data);
      toast.push({ kind: "ok", message: "Token minted" });
      setEmail("");
      setScopes(DEFAULT_SCOPES);
      setExpiryDays("");
    },
    onError: (e) =>
      toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const expiryInvalid =
    expiryDays.trim() !== "" &&
    (!Number.isInteger(Number(expiryDays)) || Number(expiryDays) < 1);

  return (
    <Card title="Mint token" subtitle="assign an MCP token to a known user">
      <div className="grid grid-cols-1 md:grid-cols-[2fr_2fr_1fr_auto] gap-3 items-end">
        <label className="block">
          <span className="text-xs text-ink-muted">User</span>
          <select
            className="input w-full mt-1"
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
        </label>
        <label className="block">
          <span className="text-xs text-ink-muted">Scopes</span>
          <input
            className="input w-full mt-1 font-mono"
            placeholder={DEFAULT_SCOPES}
            value={scopes}
            onChange={(e) => setScopes(e.target.value)}
          />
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
        <button
          onClick={() => mint.mutate()}
          disabled={!email || expiryInvalid || mint.isPending}
          className="btn-primary disabled:opacity-40 disabled:cursor-not-allowed"
        >
          {mint.isPending ? "Minting…" : "Mint token"}
        </button>
      </div>
      <p className="text-xs text-ink-muted mt-2">
        Comma-separate multiple scopes (default{" "}
        <code className="font-mono text-ink-secondary">{DEFAULT_SCOPES}</code>).
        Leave expiry blank for a token that never expires.
      </p>
      {users.isError && (
        <div className="mt-2">
          <ErrorBanner code={users.error.code} message={users.error.message} />
        </div>
      )}
    </Card>
  );
}

/**
 * Show-once reveal for a freshly minted token. The raw secret is never
 * returned by GET /api/tokens, so this modal is the only surface that
 * displays it — prominent, copyable, and explicit that it won't reappear.
 */
function TokenRevealModal({
  minted,
  onClose,
}: {
  minted: MintedToken | null;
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
      toast.push({ kind: "ok", message: "Token copied to clipboard" });
    } catch {
      toast.push({
        kind: "error",
        message: "Copy failed — select the token and copy it manually",
      });
    }
  }

  return (
    <AnimatePresence>
      {minted && (
        <motion.div
          key="token-reveal"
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
            aria-label="New API token"
          >
            <div className="eyebrow">portal · new token</div>
            <h2 className="text-[17px] font-semibold text-ink-primary mt-1 mb-3">
              Store this token now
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
              This is the only time the raw token will be shown. Copy it and
              store it securely — it will not be displayed again.
            </div>

            <div className="text-xs text-ink-muted mb-1">Token</div>
            <div className="flex items-stretch gap-2 mb-4">
              <code
                className="flex-1 font-mono text-xs break-all rounded-md p-3 text-ink-primary"
                style={{
                  background: "var(--surface-2)",
                  border: "1px solid var(--hairline)",
                }}
              >
                {minted.token}
              </code>
              <button
                onClick={() => copy(minted.token)}
                className="btn-primary shrink-0"
              >
                {copied ? "Copied" : "Copy"}
              </button>
            </div>

            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs mb-5">
              <dt className="text-ink-muted">User</dt>
              <dd className="font-mono text-ink-secondary">
                {minted.webex_email}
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
