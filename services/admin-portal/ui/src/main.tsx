import React from "react";
import ReactDOM from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter } from "react-router-dom";
import { BASE } from "./lib/base";

import "./index.css";
import App from "./app";
import { ToastProvider } from "./components/Toast";
import { applyToDocument, load as loadPortalSettings } from "./lib/portalSettings";

// Apply persisted portal settings before the first render so the page
// doesn't flash the defaults and then snap to the user's overrides.
applyToDocument(loadPortalSettings());

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      // Polling defaults; pages override per-query.
      refetchOnWindowFocus: false,
      staleTime: 10_000,
      retry: 1,
    },
  },
});

// Vite's import.meta.env.BASE_URL resolves to "/portal/" because of
// vite.config.ts. BrowserRouter must use that as its basename so SPA
// routes resolve correctly behind edge-proxy's handle_path strip.
const basename = BASE;

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter basename={basename}>
        <ToastProvider>
          <App />
        </ToastProvider>
      </BrowserRouter>
    </QueryClientProvider>
  </React.StrictMode>,
);
