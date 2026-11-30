import { useState, type FormEvent } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { postJson, type ApiError } from "../lib/api";

type LoginResponse = {
  actor_email: string;
  expires_in_seconds: number;
};

export function LoginPage() {
  const nav = useNavigate();
  const loc = useLocation();
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await postJson<LoginResponse>("/api/login", { username, password });
      // Resume the route the user was trying to reach before being kicked
      // out, if any. Falls back to /.
      const target =
        (loc.state as { from?: string } | null)?.from ?? "/";
      nav(target, { replace: true });
    } catch (e) {
      const api = e as ApiError;
      if (api.status === 401) {
        setError("Invalid username or password.");
      } else if (api.code === "server_misconfigured") {
        setError(api.message);
      } else {
        setError(`${api.code}: ${api.message}`);
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      className="min-h-screen flex items-center justify-center"
      style={{
        position: "relative",
        zIndex: 1,
        padding: 24,
      }}
    >
      <div
        className="card"
        style={{
          width: "min(380px, 100%)",
          padding: 28,
        }}
      >
        <div className="eyebrow mb-2">SE-ENGINE / PORTAL</div>
        <h1
          className="font-serif"
          style={{
            margin: 0,
            fontSize: 26,
            fontWeight: 400,
            letterSpacing: "-0.01em",
            color: "var(--text)",
          }}
        >
          Sign in
        </h1>
        <p
          className="text-ink-secondary"
          style={{ fontSize: 13, marginTop: 8, marginBottom: 18 }}
        >
          Same credential as <code className="font-mono text-accent">/internal/admin/</code>.
        </p>

        <form onSubmit={onSubmit} className="space-y-3">
          <label className="block">
            <span className="text-xs text-ink-muted">Username</span>
            <input
              className="input w-full mt-1 font-mono"
              autoComplete="username"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              disabled={busy}
            />
          </label>
          <label className="block">
            <span className="text-xs text-ink-muted">Password</span>
            <input
              type="password"
              className="input w-full mt-1 font-mono"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              disabled={busy}
              autoFocus
            />
          </label>

          {error && (
            <div
              role="alert"
              className="rounded-md p-2 text-xs"
              style={{
                border: "1px solid #e8d8d2",
                background: "var(--err-bg)",
                color: "var(--err-t)",
              }}
            >
              {error}
            </div>
          )}

          <button
            type="submit"
            className="btn-primary w-full"
            disabled={busy || !username || !password}
          >
            {busy ? "Signing in…" : "Sign in"}
          </button>
        </form>

        <div
          className="font-mono text-ink-muted"
          style={{ marginTop: 16, fontSize: 10.5 }}
        >
          Session lasts 8 hours. Cookie is HttpOnly + SameSite=Strict.
        </div>
      </div>
    </div>
  );
}
