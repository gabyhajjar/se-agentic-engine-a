/**
 * Tiny fetch wrapper used by TanStack Query.
 *
 * Browser-side basic auth is handled by the browser itself once the user
 * has supplied credentials at the /portal/ entry — every same-origin
 * request to /portal/api/* automatically includes the auth header.
 *
 * `path` is appended to import.meta.env.BASE_URL (= "/portal/") so we can
 * write the JSON-API paths exactly as they appear in the FastAPI source
 * (e.g. "/api/tables").
 */

import { BASE } from "./base";

export type ApiError = {
  code: string;
  message: string;
  details?: Record<string, unknown>;
  status: number;
};

function apiUrl(path: string): string {
  if (!path.startsWith("/")) path = "/" + path;
  return BASE + path;
}

/**
 * Global handler for 401 responses. Wired in app.tsx so a 401 anywhere
 * in the SPA (a polled query, a user-initiated mutation) bounces the
 * user to /login without each call site having to think about it.
 */
let _onUnauthorized: (() => void) | null = null;
export function setUnauthorizedHandler(fn: (() => void) | null): void {
  _onUnauthorized = fn;
}

export async function fetchJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  const resp = await fetch(apiUrl(path), {
    credentials: "same-origin",
    ...init,
    headers: {
      Accept: "application/json",
      ...(init.headers ?? {}),
    },
  });

  if (!resp.ok) {
    let body: Partial<ApiError> = {};
    try {
      body = (await resp.json()) as Partial<ApiError>;
    } catch {
      /* non-JSON error body */
    }
    if (resp.status === 401 && _onUnauthorized) {
      _onUnauthorized();
    }
    const err: ApiError = {
      code: body.code ?? `http_${resp.status}`,
      message: body.message ?? resp.statusText,
      details: body.details,
      status: resp.status,
    };
    throw err;
  }
  return (await resp.json()) as T;
}

export async function postJson<T>(
  path: string,
  body: unknown = {},
  init: RequestInit = {},
): Promise<T> {
  return fetchJson<T>(path, {
    method: "POST",
    body: JSON.stringify(body),
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init.headers ?? {}),
    },
  });
}

export async function patchJson<T>(
  path: string,
  body: unknown,
  init: RequestInit = {},
): Promise<T> {
  return fetchJson<T>(path, {
    method: "PATCH",
    body: JSON.stringify(body),
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init.headers ?? {}),
    },
  });
}

export async function putJson<T>(
  path: string,
  body: unknown,
  init: RequestInit = {},
): Promise<T> {
  return fetchJson<T>(path, {
    method: "PUT",
    body: JSON.stringify(body),
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init.headers ?? {}),
    },
  });
}

export async function deleteJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  return fetchJson<T>(path, { method: "DELETE", ...init });
}
