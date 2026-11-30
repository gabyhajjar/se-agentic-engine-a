/**
 * Per-browser appearance settings for the admin portal ("Cool Mist").
 *
 * Cool Mist is the fixed visual base — the accent, surfaces and palette are
 * not user-tunable. What remains adjustable per browser is deliberately small:
 *
 *  - Background motion (on/off): drives the ripple canvas MOTION scalar. When
 *    off, the ripple loop is idle. Always forced off under
 *    prefers-reduced-motion, regardless of this setting.
 *  - Base text size + line-height (density): mapped to CSS on <body>.
 *
 * Persisted to localStorage; applied to the live DOM via applyToDocument.
 * Subscribers (the ripple canvas) are notified on save/reset so they can react
 * to the motion toggle, which can't be expressed as a CSS variable.
 */

const STORAGE_KEY = "se-engine.portal-settings.v2";

export type Density = "compact" | "normal" | "comfortable";

export type PortalSettings = {
  /** Background ripple animation on/off (the MOTION scalar source). */
  motion: boolean;
  /** Base body text size in px. */
  baseFontPx: number; // 12..18
  /** Line-height preset. */
  density: Density;
};

export const DEFAULTS: PortalSettings = {
  motion: true,
  baseFontPx: 15,
  density: "normal",
};

const LINE_HEIGHT: Record<Density, number> = {
  compact: 1.4,
  normal: 1.55,
  comfortable: 1.72,
};

/**
 * The MOTION scalar the ripple canvas consumes (0 = off, 1 = calm/default).
 * prefers-reduced-motion is enforced by the canvas itself, not here.
 */
export function motionScalar(s: PortalSettings): number {
  return s.motion ? 1 : 0;
}

// ─── persistence ──────────────────────────────────────────────────────

export function load(): PortalSettings {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return cloneDefaults();
    const parsed = JSON.parse(raw) as Partial<PortalSettings>;
    return merge(cloneDefaults(), parsed);
  } catch {
    return cloneDefaults();
  }
}

export function save(s: PortalSettings): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(s));
  } catch {
    // localStorage may be full / disabled; surface via console for the admin.
    // eslint-disable-next-line no-console
    console.warn("portalSettings: localStorage write failed");
  }
  emit(s);
}

export function reset(): PortalSettings {
  try {
    localStorage.removeItem(STORAGE_KEY);
  } catch {
    /* ignore */
  }
  const d = cloneDefaults();
  emit(d);
  return d;
}

// ─── DOM application ──────────────────────────────────────────────────

/**
 * Apply the CSS-expressible settings to the document. Cool Mist owns the
 * palette (accent, surfaces) in :root — we only touch typography here.
 */
export function applyToDocument(s: PortalSettings): void {
  document.body.style.fontSize = `${s.baseFontPx}px`;
  document.body.style.lineHeight = String(LINE_HEIGHT[s.density]);
}

// ─── pub/sub (for the motion toggle, which isn't a CSS variable) ──────

type Listener = (s: PortalSettings) => void;
const listeners = new Set<Listener>();

export function subscribe(fn: Listener): () => void {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

function emit(s: PortalSettings): void {
  for (const fn of listeners) {
    try {
      fn(s);
    } catch {
      /* listener errors must not break siblings */
    }
  }
}

// ─── helpers ──────────────────────────────────────────────────────────

function cloneDefaults(): PortalSettings {
  return { ...DEFAULTS };
}

function merge(base: PortalSettings, p: Partial<PortalSettings>): PortalSettings {
  return {
    motion: typeof p.motion === "boolean" ? p.motion : base.motion,
    baseFontPx:
      typeof p.baseFontPx === "number" ? p.baseFontPx : base.baseFontPx,
    density: p.density ?? base.density,
  };
}

export function equal(a: PortalSettings, b: PortalSettings): boolean {
  return (
    a.motion === b.motion &&
    a.baseFontPx === b.baseFontPx &&
    a.density === b.density
  );
}
