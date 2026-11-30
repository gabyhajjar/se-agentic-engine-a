import React, { type PropsWithChildren } from "react";

/**
 * Card / panel — the Cool Mist standard surface: opaque white, hairline
 * border, soft card shadow. Opacity is what keeps text fully legible above
 * the ripple backdrop. Public API unchanged.
 */
export function Card({
  title,
  subtitle,
  actions,
  children,
}: PropsWithChildren<{
  title?: string;
  subtitle?: string;
  actions?: React.ReactNode;
}>) {
  return (
    <div className="card">
      {(title || subtitle || actions) && (
        <div className="mb-3 flex items-baseline justify-between gap-3">
          <div className="min-w-0">
            {title && <div className="eyebrow">{title}</div>}
            {subtitle && (
              <div className="text-[13px] text-ink-secondary mt-1 truncate">
                {subtitle}
              </div>
            )}
          </div>
          {actions && <div className="shrink-0">{actions}</div>}
        </div>
      )}
      {children}
    </div>
  );
}

/**
 * Page header — mono breadcrumb eyebrow + Newsreader serif title + muted lead.
 * Matches the Cool Mist sub-header. Public API ({ title, hint }) unchanged.
 */
export function PageTitle({ title, hint }: { title: string; hint?: string }) {
  return (
    <div className="mb-6">
      <div className="eyebrow mb-2">SE-ENGINE / PORTAL</div>
      <h1
        className="font-serif text-balance"
        style={{
          fontSize: 28,
          fontWeight: 400,
          letterSpacing: "-0.01em",
          lineHeight: 1.12,
          margin: 0,
          color: "var(--text)",
        }}
      >
        {title}
      </h1>
      {hint && (
        <p
          className="mt-2 text-ink-secondary text-pretty"
          style={{ fontSize: 14, maxWidth: "64ch", margin: "8px 0 0" }}
        >
          {hint}
        </p>
      )}
    </div>
  );
}

export function Skeleton({ className = "h-4 w-full" }: { className?: string }) {
  return (
    <div
      className={`rounded animate-pulse ${className}`}
      style={{ background: "var(--hairline-soft)" }}
      aria-hidden
    />
  );
}

export function ErrorBanner({
  code,
  message,
}: {
  code: string;
  message: string;
}) {
  return (
    <div
      role="alert"
      className="rounded-xl p-4"
      style={{
        border: "1px solid #e8d8d2",
        background: "var(--err-bg)",
        color: "var(--err-t)",
      }}
    >
      <div className="font-mono text-[10px] uppercase tracking-[0.12em] opacity-80">
        {code}
      </div>
      <div className="text-sm mt-1">{message}</div>
    </div>
  );
}
