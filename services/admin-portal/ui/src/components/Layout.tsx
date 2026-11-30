import { ROOT } from "../lib/base";
import { type PropsWithChildren } from "react";
import { useQuery } from "@tanstack/react-query";
import { TopNav } from "./TopNav";
import { fetchJson } from "../lib/api";

type Me = {
  actor_email: string | null;
  build: { git_sha: string; service: string };
};

export function Layout({ children }: PropsWithChildren) {
  return (
    <div
      className="relative min-h-screen flex flex-col"
      style={{ zIndex: 1 }}
    >
      <TopNav />
      <main
        id="main-content"
        className="flex-1 mx-auto w-full"
        style={{ maxWidth: 1280, padding: "24px 32px 56px" }}
      >
        {children}
      </main>
      <Footer />
    </div>
  );
}

function Footer() {
  const me = useQuery<Me>({
    queryKey: ["me"],
    queryFn: () => fetchJson<Me>("/api/me"),
    staleTime: 60_000,
  });
  return (
    <footer
      className="mt-auto"
      style={{
        padding: "48px 0 28px",
        borderTop: "1px solid var(--hairline)",
      }}
    >
      <div
        className="mx-auto flex items-center justify-between gap-6 font-mono text-[12px]"
        style={{ maxWidth: 1280, padding: "0 32px", color: "var(--muted)" }}
      >
        <span>
          © 2026 SE Engine · build{" "}
          {me.data?.build.git_sha?.slice(0, 7) ?? "—"} ·{" "}
          {me.data?.actor_email ?? "unauthenticated"}
        </span>
        <div className="flex gap-5">
          <a href={`${ROOT}/portal/`} className="text-ink-secondary hover:text-ink-primary">
            Portal
          </a>
          <a href={`${ROOT}/grafana/`} className="text-ink-secondary hover:text-ink-primary">
            Grafana
          </a>
          <a href={`${ROOT}/internal/admin/`} className="text-ink-secondary hover:text-ink-primary">
            Internal
          </a>
        </div>
      </div>
    </footer>
  );
}
