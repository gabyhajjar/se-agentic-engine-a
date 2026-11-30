import { useEffect, useState } from "react";
import { load as loadSettings } from "../lib/portalSettings";

/**
 * A quiet, one-time "move your cursor" hint at the bottom-center, matching the
 * Cool Mist surface language (opaque-ish white pill, hairline, muted text).
 * Fades out shortly after the first pointer move. Suppressed entirely when
 * background motion is disabled or the user prefers reduced motion.
 */
export function MeshHint() {
  const [faded, setFaded] = useState(false);
  const [suppressed] = useState(() => {
    const reduce =
      typeof window !== "undefined" &&
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    return reduce || !loadSettings().motion;
  });

  useEffect(() => {
    if (suppressed) return;
    let timer: number | undefined;
    const onMove = () => {
      timer = window.setTimeout(() => setFaded(true), 650);
      window.removeEventListener("pointermove", onMove);
    };
    window.addEventListener("pointermove", onMove, { passive: true });
    return () => {
      window.removeEventListener("pointermove", onMove);
      if (timer) window.clearTimeout(timer);
    };
  }, [suppressed]);

  if (suppressed) return null;

  return (
    <div
      aria-hidden
      style={{
        position: "fixed",
        left: "50%",
        bottom: 22,
        transform: "translateX(-50%)",
        zIndex: 4,
        pointerEvents: "none",
        opacity: faded ? 0 : 0.9,
        transition: "opacity 0.5s ease",
        display: "inline-flex",
        alignItems: "center",
        gap: 8,
        padding: "7px 13px",
        borderRadius: 999,
        border: "1px solid var(--hairline)",
        background: "rgba(255,255,255,0.82)",
        backdropFilter: "blur(8px)",
        WebkitBackdropFilter: "blur(8px)",
        boxShadow: "var(--shadow-card)",
        font: "500 11.5px/1 var(--font-mono)",
        letterSpacing: "0.02em",
        color: "var(--muted)",
      }}
    >
      <i
        style={{
          width: 6,
          height: 6,
          borderRadius: "50%",
          background: "var(--accent)",
        }}
      />
      Move your cursor — the background ripples
    </div>
  );
}
