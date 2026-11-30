/**
 * URL prefix the app is served under. Empty behind our own edge proxy; on a
 * platform route (e.g. "/app/se-engine") the server injects it as a meta tag.
 */
export const ROOT =
  document.querySelector<HTMLMetaElement>('meta[name="se-base"]')?.content ?? "";

/** The portal's base, without the trailing slash ("/portal" or "<prefix>/portal"). */
export const BASE = ROOT + import.meta.env.BASE_URL.replace(/\/$/, "");
