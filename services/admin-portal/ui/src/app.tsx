import { useEffect, useState } from "react";
import {
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { Layout } from "./components/Layout";
import { MeshCanvas } from "./components/MeshCanvas";
import { MeshHint } from "./components/MeshHint";
import { setUnauthorizedHandler } from "./lib/api";

import { HomePage } from "./pages/HomePage";
import { LoginPage } from "./pages/LoginPage";
import { TablesPage } from "./pages/TablesPage";
import { UsersPage } from "./pages/UsersPage";
import { PromptsPage } from "./pages/PromptsPage";
import { TokensPage } from "./pages/TokensPage";
import { ApiKeysPage } from "./pages/ApiKeysPage";
import { QueuesPage } from "./pages/QueuesPage";
import { AuditPage } from "./pages/AuditPage";
import { ChatsPage } from "./pages/ChatsPage";
import { SettingsPage } from "./pages/SettingsPage";
import { ActionsPage } from "./pages/ActionsPage";
import { InteractionsPage } from "./pages/InteractionsPage";
import { RulesPage } from "./pages/RulesPage";
import { WorkflowsPage } from "./pages/WorkflowsPage";
import { WorkflowMapPage } from "./pages/WorkflowMapPage";
import { TaxonomiesPage } from "./pages/TaxonomiesPage";
import { DictionaryPage } from "./pages/DictionaryPage";
import { FabricPage } from "./pages/FabricPage";
import { KnowledgePage } from "./pages/KnowledgePage";
import { DashboardsPage } from "./pages/DashboardsPage";
import { SEEnginePage } from "./pages/SEEnginePage";
import { DatabasePage } from "./pages/DatabasePage";
import { DatabaseApiDocsPage } from "./pages/DatabaseApiDocsPage";

export default function App() {
  return (
    <>
      <MeshCanvas />
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route
          path="/*"
          element={
            <AuthGate>
              <Layout>
                <Routes>
                  <Route path="/" element={<HomePage />} />
                  <Route path="/se-engine" element={<SEEnginePage />} />
                  <Route path="/database" element={<DatabasePage />} />
                  <Route path="/api-docs/database" element={<DatabaseApiDocsPage />} />
                  <Route path="/tables/*" element={<TablesPage />} />
                  <Route path="/users/*" element={<UsersPage />} />
                  <Route path="/tokens" element={<TokensPage />} />
                  <Route path="/api-keys" element={<ApiKeysPage />} />
                  <Route path="/prompts" element={<PromptsPage />} />
                  <Route path="/queues" element={<QueuesPage />} />
                  <Route path="/dashboards" element={<DashboardsPage />} />
                  <Route path="/audit" element={<AuditPage />} />
                  <Route path="/chats/*" element={<ChatsPage />} />
                  <Route path="/settings" element={<SettingsPage />} />
                  <Route path="/interactions" element={<InteractionsPage />} />
                  <Route path="/actions" element={<ActionsPage />} />
                  <Route path="/rules" element={<RulesPage />} />
                  <Route path="/workflows" element={<WorkflowsPage />} />
                  <Route path="/workflows/map" element={<WorkflowMapPage />} />
                  <Route path="/taxonomies" element={<TaxonomiesPage />} />
                  <Route path="/dictionary" element={<DictionaryPage />} />
                  <Route path="/fabric" element={<FabricPage />} />
                  <Route path="/knowledge" element={<KnowledgePage />} />
                  <Route path="*" element={<Navigate to="/" replace />} />
                </Routes>
              </Layout>
            </AuthGate>
          }
        />
      </Routes>
      <MeshHint />
    </>
  );
}

/**
 * Wraps the authenticated portion of the app. The actual gating is done
 * by the SessionAuthMiddleware on the backend — every /api/* call returns
 * 401 when there's no valid session cookie. We register a handler with
 * the api module that catches those 401s, clears the React Query cache,
 * and pushes to /login with the originally-requested route preserved.
 */
function AuthGate({ children }: { children: React.ReactNode }) {
  const nav = useNavigate();
  const loc = useLocation();
  const qc = useQueryClient();
  // Suppress redundant kicks if multiple queries 401 in the same tick.
  const [kicked, setKicked] = useState(false);

  useEffect(() => {
    setUnauthorizedHandler(() => {
      if (kicked) return;
      setKicked(true);
      qc.clear();
      nav("/login", {
        replace: true,
        state: { from: loc.pathname + loc.search },
      });
    });
    return () => setUnauthorizedHandler(null);
  }, [nav, loc.pathname, loc.search, qc, kicked]);

  return <>{children}</>;
}
