import { useEffect, useRef } from "react";
import {
  load as loadSettings,
  motionScalar,
  subscribe as subscribeSettings,
} from "../lib/portalSettings";

/**
 * "Cool Mist" quiet-ripples background.
 *
 * On pointer move over the shell we spawn a faint ring at the cursor; each ring
 * grows (r += 1.5/frame) and fades (alpha *= 0.966), removed under alpha 0.008.
 * Stroke is rgba(var(--ripple-rgb), alpha) at 1.1px. Spawning is throttled
 * (~60ms + >7px travel) and capped at 26 concurrent rings. The canvas is a
 * full-viewport, pointer-events:none, z-index:0 surface BEHIND the opaque
 * cards, so ripples only ever show through the gutters and can never reduce
 * text contrast.
 *
 * A MOTION scalar (from portalSettings; 0 = off, 1 = calm/default) tunes the
 * spawn rate. prefers-reduced-motion forces the loop off entirely.
 *
 * The component keeps its filename/export (`MeshCanvas`) so existing imports in
 * app.tsx keep working — only the algorithm changed (dot-mesh → ripples).
 */

const FALLBACK_RIPPLE_RGB = "103, 135, 158";
const MAX_RINGS = 26;

type Ring = { x: number; y: number; r: number; a: number };

export function MeshCanvas() {
  const ref = useRef<HTMLCanvasElement | null>(null);
  // Live MOTION scalar, mutable so settings changes take effect without a
  // React re-render of the canvas.
  const motionRef = useRef<number>(motionScalar(loadSettings()));

  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d", { alpha: true });
    if (!ctx) return;

    const reduceMotion = window.matchMedia(
      "(prefers-reduced-motion: reduce)",
    ).matches;

    let dpr = Math.min(window.devicePixelRatio || 1, 2);
    let W = 0;
    let H = 0;

    const rippleRgb =
      getComputedStyle(document.documentElement)
        .getPropertyValue("--ripple-rgb")
        .trim() || FALLBACK_RIPPLE_RGB;

    function resize() {
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      W = window.innerWidth;
      H = window.innerHeight;
      canvas!.width = Math.round(W * dpr);
      canvas!.height = Math.round(H * dpr);
      canvas!.style.width = W + "px";
      canvas!.style.height = H + "px";
      ctx!.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
    resize();
    window.addEventListener("resize", resize);

    // Reduced motion: leave the canvas blank and never animate.
    if (reduceMotion) {
      return () => window.removeEventListener("resize", resize);
    }

    const rings: Ring[] = [];
    let last = 0;
    let lx = -99;
    let ly = -99;

    const onMove = (e: PointerEvent) => {
      const M = motionRef.current;
      if (M <= 0) return;
      const x = e.clientX;
      const y = e.clientY;
      const now = performance.now();
      const minGap = 60 / Math.min(Math.max(M, 0.35), 2);
      if (now - last > minGap && Math.hypot(x - lx, y - ly) > 7) {
        rings.push({ x, y, r: 3, a: 0.3 });
        last = now;
        lx = x;
        ly = y;
        if (rings.length > MAX_RINGS) rings.shift();
      }
    };
    window.addEventListener("pointermove", onMove, { passive: true });

    let rafId = 0;
    function draw() {
      ctx!.clearRect(0, 0, W, H);
      ctx!.lineWidth = 1.1;
      for (let i = rings.length - 1; i >= 0; i--) {
        const p = rings[i];
        p.r += 1.5;
        p.a *= 0.966;
        if (p.a < 0.008) {
          rings.splice(i, 1);
          continue;
        }
        ctx!.beginPath();
        ctx!.arc(p.x, p.y, p.r, 0, Math.PI * 2);
        ctx!.strokeStyle = `rgba(${rippleRgb}, ${p.a.toFixed(3)})`;
        ctx!.stroke();
      }
      rafId = requestAnimationFrame(draw);
    }
    rafId = requestAnimationFrame(draw);

    // React to persisted settings changes (save / reset).
    const unsub = subscribeSettings((s) => {
      motionRef.current = motionScalar(s);
    });

    // Live preview channel so SettingsPage can toggle motion without saving.
    (
      window as unknown as { __ripple_preview?: (motion: boolean) => void }
    ).__ripple_preview = (motion) => {
      motionRef.current = motion ? 1 : 0;
    };

    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener("resize", resize);
      window.removeEventListener("pointermove", onMove);
      unsub();
      (
        window as unknown as { __ripple_preview?: unknown }
      ).__ripple_preview = undefined;
    };
  }, []);

  return (
    <canvas
      ref={ref}
      aria-hidden="true"
      style={{
        position: "fixed",
        inset: 0,
        width: "100vw",
        height: "100vh",
        zIndex: 0,
        pointerEvents: "none",
        display: "block",
      }}
    />
  );
}
