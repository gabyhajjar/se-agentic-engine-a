import { AnimatePresence, motion } from "framer-motion";
import { type PropsWithChildren, useEffect } from "react";

export function Drawer({
  open,
  onClose,
  title,
  children,
}: PropsWithChildren<{ open: boolean; onClose: () => void; title: string }>) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  return (
    <AnimatePresence>
      {open && (
        <>
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.16 }}
            onClick={onClose}
            className="fixed inset-0 z-30"
            style={{
              background: "rgba(58,82,97,0.28)",
              backdropFilter: "blur(3px)",
              WebkitBackdropFilter: "blur(3px)",
            }}
            aria-hidden
          />
          <motion.aside
            initial={{ x: "100%" }}
            animate={{ x: 0 }}
            exit={{ x: "100%" }}
            transition={{ type: "spring", stiffness: 280, damping: 32 }}
            className="fixed inset-y-0 right-0 z-40 w-full sm:w-[640px] flex flex-col"
            style={{
              background: "var(--surface)",
              borderLeft: "1px solid var(--hairline)",
              boxShadow: "var(--shadow-pop)",
            }}
            role="dialog"
            aria-modal="true"
            aria-label={title}
          >
            <header
              className="flex items-center justify-between px-6 h-[60px]"
              style={{ borderBottom: "1px solid var(--hairline)" }}
            >
              <div>
                <div className="eyebrow">portal · drawer</div>
                <h2 className="text-[15px] font-semibold text-ink-primary mt-1">
                  {title}
                </h2>
              </div>
              <button
                onClick={onClose}
                className="btn-ghost"
                style={{ width: 34, padding: 0 }}
                aria-label="Close"
              >
                ×
              </button>
            </header>
            <div className="flex-1 overflow-y-auto p-6">{children}</div>
          </motion.aside>
        </>
      )}
    </AnimatePresence>
  );
}
