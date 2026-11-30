import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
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
  patchJson,
  postJson,
  type ApiError,
} from "../lib/api";

type User = {
  id: number;
  webex_email: string;
  display_name: string | null;
  active: boolean;
  roles: string[];
};
type Role = { name: string; description: string | null };
type Permission = {
  id: number;
  role_name: string;
  action: string;
  resource_pattern: string;
};
type EffectivePerm = {
  action: string;
  resource_pattern: string;
  role_name: string;
};

export function UsersPage() {
  const [selected, setSelected] = useState<string | null>(null);
  return (
    <>
      <PageTitle title="Users & roles" hint="Identity management." />
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <UsersList selected={selected} onSelect={setSelected} />
        {selected ? (
          <UserDetail email={selected} />
        ) : (
          <Card title="Select a user">
            <div className="text-sm text-ink-muted">
              Pick a user from the left to manage roles and inspect effective permissions.
            </div>
          </Card>
        )}
      </div>
      <div className="mt-6 grid grid-cols-1 lg:grid-cols-2 gap-4">
        <RolesCard />
        <PermissionsCard />
      </div>
    </>
  );
}

function UsersList({
  selected,
  onSelect,
}: {
  selected: string | null;
  onSelect: (email: string) => void;
}) {
  const [search, setSearch] = useState("");
  const users = useQuery<{ users: User[] }, ApiError>({
    queryKey: ["users", search],
    queryFn: () =>
      fetchJson<{ users: User[] }>(
        search ? `/api/users?email~=${encodeURIComponent(search)}` : "/api/users",
      ),
  });
  return (
    <Card title="Users" subtitle="filter by email">
      <input
        className="input w-full mb-3"
        placeholder="search email…"
        value={search}
        onChange={(e) => setSearch(e.target.value)}
      />
      {users.isLoading && <Skeleton className="h-24" />}
      {users.isError && (
        <ErrorBanner code={users.error.code} message={users.error.message} />
      )}
      {users.data && users.data.users.length === 0 && (
        <div className="text-sm text-ink-muted">No users.</div>
      )}
      {users.data && users.data.users.length > 0 && (
        <ul className="divide-y divide-border-subtle/40 max-h-80 overflow-y-auto">
          {users.data.users.map((u) => (
            <li key={u.id}>
              <button
                onClick={() => onSelect(u.webex_email)}
                className={`block w-full text-left py-2 px-2 rounded -mx-2 ${
                  selected === u.webex_email
                    ? "bg-accent/10 text-accent"
                    : "hover:bg-bg-raised/60"
                }`}
              >
                <div className="flex items-baseline justify-between">
                  <span className="font-mono text-sm">{u.webex_email}</span>
                  {!u.active && (
                    <span className="pill-disabled">disabled</span>
                  )}
                </div>
                <div className="text-xs text-ink-muted mt-0.5">
                  {u.display_name ?? ""}
                  {u.roles.length > 0 && (
                    <span className="ml-2">· {u.roles.join(", ")}</span>
                  )}
                </div>
              </button>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function UserDetail({ email }: { email: string }) {
  const qc = useQueryClient();
  const toast = useToast();
  const users = useQuery<{ users: User[] }, ApiError>({
    queryKey: ["users", ""],
    queryFn: () => fetchJson<{ users: User[] }>("/api/users"),
  });
  const user = users.data?.users.find((u) => u.webex_email === email);
  const effective = useQuery<{ permissions: EffectivePerm[] }, ApiError>({
    queryKey: ["effective-perms", email],
    queryFn: () =>
      fetchJson<{ permissions: EffectivePerm[] }>(
        `/api/users/${encodeURIComponent(email)}/effective-permissions`,
      ),
  });
  const allRoles = useQuery<{ roles: Role[] }, ApiError>({
    queryKey: ["roles"],
    queryFn: () => fetchJson<{ roles: Role[] }>("/api/roles"),
  });

  const setActive = useMutation<unknown, ApiError, boolean>({
    mutationFn: (active) =>
      patchJson(`/api/users/${encodeURIComponent(email)}`, { active }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["users"] });
      toast.push({ kind: "ok", message: "User updated" });
    },
    onError: (e) =>
      toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const assignRole = useMutation<unknown, ApiError, string>({
    mutationFn: (role) =>
      postJson(
        `/api/users/${encodeURIComponent(email)}/roles/${encodeURIComponent(role)}`,
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["users"] });
      qc.invalidateQueries({ queryKey: ["effective-perms", email] });
      toast.push({ kind: "ok", message: "Role assigned" });
    },
    onError: (e) =>
      toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const revokeRole = useMutation<unknown, ApiError, string>({
    mutationFn: (role) =>
      deleteJson(
        `/api/users/${encodeURIComponent(email)}/roles/${encodeURIComponent(role)}`,
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["users"] });
      qc.invalidateQueries({ queryKey: ["effective-perms", email] });
      toast.push({ kind: "ok", message: "Role revoked" });
    },
    onError: (e) =>
      toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  if (!user)
    return (
      <Card title={email}>
        <Skeleton className="h-16" />
      </Card>
    );

  const unassigned =
    allRoles.data?.roles.filter((r) => !user.roles.includes(r.name)) ?? [];

  return (
    <Card title={user.webex_email} subtitle={user.display_name ?? undefined}>
      <div className="mb-3 flex items-center gap-3">
        <span className="text-xs text-ink-muted">Active</span>
        <button
          onClick={() => setActive.mutate(!user.active)}
          className={user.active ? "btn-ghost" : "btn-primary"}
        >
          {user.active ? "Disable" : "Re-enable"}
        </button>
      </div>

      <div className="mb-4">
        <div className="text-xs text-ink-muted mb-1">Roles</div>
        <div className="flex flex-wrap gap-1">
          {user.roles.length === 0 && (
            <span className="text-xs text-ink-muted">No roles assigned.</span>
          )}
          {user.roles.map((r) => (
            <span
              key={r}
              className="pill bg-accent/10 text-accent border border-accent/30 cursor-default"
            >
              {r}
              <button
                onClick={() => revokeRole.mutate(r)}
                className="ml-1 text-xs opacity-70 hover:opacity-100"
                aria-label={`Revoke ${r}`}
              >
                ×
              </button>
            </span>
          ))}
        </div>
        {unassigned.length > 0 && (
          <select
            className="input mt-2 text-xs"
            defaultValue=""
            onChange={(e) => {
              if (e.target.value) {
                assignRole.mutate(e.target.value);
                e.target.value = "";
              }
            }}
          >
            <option value="" disabled>
              + Assign role…
            </option>
            {unassigned.map((r) => (
              <option key={r.name} value={r.name}>
                {r.name}
              </option>
            ))}
          </select>
        )}
      </div>

      <div>
        <div className="text-xs text-ink-muted mb-1">Effective permissions</div>
        {effective.isLoading && <Skeleton className="h-16" />}
        {effective.data && effective.data.permissions.length === 0 && (
          <div className="text-xs text-ink-muted">None.</div>
        )}
        {effective.data && effective.data.permissions.length > 0 && (
          <table className="w-full text-xs font-mono">
            <thead className="text-ink-muted">
              <tr>
                <th className="text-left py-1">action</th>
                <th className="text-left py-1">resource</th>
                <th className="text-left py-1">via role</th>
              </tr>
            </thead>
            <tbody>
              {effective.data.permissions.map((p, i) => (
                <tr key={i} className="border-t border-border-subtle/30">
                  <td className="py-1 text-accent">{p.action}</td>
                  <td className="py-1 text-ink-primary">{p.resource_pattern}</td>
                  <td className="py-1 text-ink-secondary">{p.role_name}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </Card>
  );
}

function RolesCard() {
  const qc = useQueryClient();
  const toast = useToast();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");

  const list = useQuery<{ roles: Role[] }, ApiError>({
    queryKey: ["roles"],
    queryFn: () => fetchJson<{ roles: Role[] }>("/api/roles"),
  });

  const create = useMutation<unknown, ApiError, void>({
    mutationFn: () =>
      postJson("/api/roles", { name, description: description || null }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["roles"] });
      setName("");
      setDescription("");
      toast.push({ kind: "ok", message: "Role created" });
    },
    onError: (e) =>
      toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const remove = useMutation<unknown, ApiError, string>({
    mutationFn: (n) => deleteJson(`/api/roles/${encodeURIComponent(n)}`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["roles"] });
      toast.push({ kind: "ok", message: "Role deleted" });
    },
    onError: (e) =>
      toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  return (
    <Card title="Roles" subtitle="create / delete">
      <div className="flex gap-2 mb-3">
        <input
          className="input flex-1"
          placeholder="name"
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
        <input
          className="input flex-1"
          placeholder="description (optional)"
          value={description}
          onChange={(e) => setDescription(e.target.value)}
        />
        <button
          disabled={!name}
          onClick={() => create.mutate()}
          className="btn-primary disabled:opacity-40"
        >
          +
        </button>
      </div>
      {list.isLoading && <Skeleton className="h-16" />}
      {list.data && (
        <ul className="divide-y divide-border-subtle/40 text-sm">
          {list.data.roles.map((r) => (
            <li
              key={r.name}
              className="py-2 flex items-center justify-between gap-2"
            >
              <div className="min-w-0">
                <div className="font-mono text-ink-primary truncate">
                  {r.name}
                </div>
                <div className="text-xs text-ink-muted truncate">
                  {r.description ?? ""}
                </div>
              </div>
              <button
                onClick={() => remove.mutate(r.name)}
                className="btn-danger text-xs"
              >
                Delete
              </button>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

type LiveTable = { internal_name: string };

// New permissions take effect on the next ai-engine authz-cache miss (5-min
// TTL) on their own. Flushing the cache makes them apply within seconds.
// Best-effort: the dialog must not fail if ai-engine is unreachable.
async function flushAuthzCache() {
  try {
    await postJson("/api/authz/flush", { all: true });
  } catch {
    /* ignore — TTL will pick the change up shortly */
  }
}

function PermissionsCard() {
  const qc = useQueryClient();
  const toast = useToast();
  const list = useQuery<{ permissions: Permission[] }, ApiError>({
    queryKey: ["permissions"],
    queryFn: () => fetchJson<{ permissions: Permission[] }>("/api/permissions"),
  });
  const roles = useQuery<{ roles: Role[] }, ApiError>({
    queryKey: ["roles"],
    queryFn: () => fetchJson<{ roles: Role[] }>("/api/roles"),
  });
  const liveTables = useQuery<{ tables: LiveTable[] }, ApiError>({
    queryKey: ["tables", "live"],
    queryFn: () =>
      fetchJson<{ tables: LiveTable[] }>("/api/tables?status=live"),
  });

  const [roleName, setRoleName] = useState("");
  const [action, setAction] = useState<Permission["action"]>("read");
  const [pattern, setPattern] = useState("");

  // RBAC-valid suggestions. ai-engine matches the full `table:<name>:<verb>`
  // resource a request builds, so a bare `table:<name>` would never match —
  // we suggest `table:<name>:*` (any verb on that table) and `table:*`.
  const patternOptions = useMemo(() => {
    const opts = ["table:*", "dashboard:*:create", "dashboard:*:read"];
    for (const t of liveTables.data?.tables ?? []) {
      opts.push(`table:${t.internal_name}:*`);
    }
    return opts;
  }, [liveTables.data]);

  const create = useMutation<unknown, ApiError, void>({
    mutationFn: () =>
      postJson("/api/permissions", {
        role_name: roleName,
        action,
        resource_pattern: pattern,
      }),
    onSuccess: async () => {
      qc.invalidateQueries({ queryKey: ["permissions"] });
      setRoleName("");
      setPattern("");
      await flushAuthzCache();
      toast.push({ kind: "ok", message: "Permission created" });
    },
    onError: (e) =>
      toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  const remove = useMutation<unknown, ApiError, number>({
    mutationFn: (id) => deleteJson(`/api/permissions/${id}`),
    onSuccess: async () => {
      qc.invalidateQueries({ queryKey: ["permissions"] });
      await flushAuthzCache();
      toast.push({ kind: "ok", message: "Permission deleted" });
    },
    onError: (e) =>
      toast.push({ kind: "error", message: `${e.code}: ${e.message}` }),
  });

  return (
    <Card title="Permissions" subtitle="role → action → resource glob">
      <div className="grid grid-cols-4 gap-2 mb-3">
        <select
          className="input col-span-1 text-xs"
          value={roleName}
          onChange={(e) => setRoleName(e.target.value)}
        >
          <option value="">role…</option>
          {roles.data?.roles.map((r) => (
            <option key={r.name} value={r.name}>
              {r.name}
            </option>
          ))}
        </select>
        <select
          className="input col-span-1 text-xs"
          value={action}
          onChange={(e) => setAction(e.target.value as Permission["action"])}
        >
          {["read", "write", "delete", "create", "admin"].map((a) => (
            <option key={a} value={a}>
              {a}
            </option>
          ))}
        </select>
        <input
          className="input col-span-1 text-xs font-mono"
          placeholder="table:*"
          list="permission-resource-options"
          value={pattern}
          onChange={(e) => setPattern(e.target.value)}
        />
        <datalist id="permission-resource-options">
          {patternOptions.map((o) => (
            <option key={o} value={o} />
          ))}
        </datalist>
        <button
          disabled={!roleName || !pattern}
          onClick={() => create.mutate()}
          className="btn-primary col-span-1 disabled:opacity-40"
        >
          +
        </button>
      </div>
      {list.isLoading && <Skeleton className="h-24" />}
      {list.data && (
        <table className="w-full text-xs">
          <thead className="text-ink-muted">
            <tr>
              <th className="text-left py-1">role</th>
              <th className="text-left py-1">action</th>
              <th className="text-left py-1">resource</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {list.data.permissions.map((p) => (
              <tr key={p.id} className="border-t border-border-subtle/30">
                <td className="py-1 font-mono">{p.role_name}</td>
                <td className="py-1 text-accent">{p.action}</td>
                <td className="py-1 font-mono">{p.resource_pattern}</td>
                <td className="py-1 text-right">
                  <button
                    onClick={() => remove.mutate(p.id)}
                    className="btn-ghost text-xs"
                  >
                    ×
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  );
}
