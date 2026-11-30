import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// edge-proxy strips `/portal/` before the request reaches admin-portal:8000,
// but the browser still sees URLs under /portal/*. base='/portal/' makes
// Vite emit asset URLs as /portal/assets/... so the browser resolves them
// through the proxy correctly.
export default defineConfig({
  plugins: [react()],
  base: "/portal/",
  build: {
    outDir: "dist",
    sourcemap: false,
    target: "es2022",
  },
});
