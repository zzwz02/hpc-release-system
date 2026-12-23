/**
 * AppRouter — maps ROUTES to lazy-loaded feature pages.
 *
 * Placeholder components are used here for Wave-1; impl-2/impl-3 replace them
 * in Waves 2-3.  Each tab is wrapped in RequireRole so a URL-bar navigation
 * to a forbidden route shows a fallback instead of crashing.
 */
import { lazy, Suspense } from "react";
import { Routes, Route, Navigate, useLocation } from "react-router-dom";
import { useAuth } from "../api/AuthContext";
import { EmptyState } from "../components/EmptyState";
import { lazyWithReload } from "../lib/lazyWithReload";
import { RequireRole } from "./RequireRole";
import {
  ROUTES,
  canAccessRoute,
  pathMatches,
  routeForView,
  type Role,
} from "./routeConfig";

// Placeholder until each feature is implemented by its owner wave.
function Placeholder({ label }: { label: string }) {
  return (
    <section className="view active p-2r muted">
      <h2>{label}</h2>
      <p className="muted">（功能开发中）</p>
    </section>
  );
}

// Feature imports — replace placeholders as waves progress.
import { DashboardPage } from "../features/dashboard/DashboardPage";
import { ReleaseCyclePage } from "../features/init/ReleaseCyclePage";
import { AppWorkbenchPage } from "../features/appWorkbench/AppWorkbenchPage";
import { QaPage } from "../features/qa/QaPage";
import { ArtifactsPage } from "../features/artifacts/ArtifactsPage";
import { DependenciesPage } from "../features/dependencies/DependenciesPage";
import { LookupPage } from "../features/lookup/LookupPage";
import { CicdPage } from "../features/cicd/CicdPage";
import { JenkinsFailuresPage } from "../features/cicdAgent/JenkinsFailuresPage";
import { WeeklyReportPage } from "../features/weeklyReport/WeeklyReportPage";
import { WikiPage } from "../features/wiki/WikiPage";
import { AdminPage } from "../features/admin/AdminPage";

const CicdAssistantPage = lazyWithReload("cicd-assistant", () =>
  import("../features/cicdAgent/CicdAssistantPage").then((module) => ({
    default: module.CicdAssistantPage,
  })),
);

const JiraAgentPage = lazy(() =>
  import("../features/jiraAgent/JiraAgentPage").then((module) => ({
    default: module.JiraAgentPage,
  })),
);

const McpPage = lazy(() =>
  import("../features/mcp/McpPage").then((module) => ({
    default: module.McpPage,
  })),
);

const PlatformConfigPage = lazy(() =>
  import("../features/platformConfig/PlatformConfigPage").then((module) => ({ default: module.PlatformConfigPage })),
);

const CoveragePage = lazy(() => import("../features/coverage/CoveragePage"));

const FEATURE_MAP: Record<string, React.ReactNode> = {
  dashboard: <DashboardPage />,
  init:      <ReleaseCyclePage />,
  apps:      <AppWorkbenchPage />,
  qa:        <QaPage />,
  artifacts: <ArtifactsPage />,
  dependencies: <DependenciesPage />,
  lookup:    <LookupPage />,
  cicd:      <CicdPage />,
  coverage: <Suspense fallback={<p>正在读取覆盖率…</p>}><CoveragePage /></Suspense>,
  "jenkins-failures": <JenkinsFailuresPage />,
  "cicd-assistant": (
    <Suspense fallback={<section className="view active p-2r muted">加载 CICD助手 中...</section>}>
      <CicdAssistantPage />
    </Suspense>
  ),
  "jira-agent": (
    <Suspense fallback={<section className="view active p-2r muted">加载 JIRA agent 中...</section>}>
      <JiraAgentPage />
    </Suspense>
  ),
  "weekly-report": <WeeklyReportPage />,
  mcp: (
    <Suspense fallback={<section className="view active p-2r muted">加载 MCP 中...</section>}>
      <McpPage />
    </Suspense>
  ),
  wiki:      <WikiPage />,
  "platform-config": (
    <Suspense fallback={<section className="view active p-2r muted">加载平台配置中...</section>}>
      <PlatformConfigPage />
    </Suspense>
  ),
  admin:     <AdminPage />,
};

export function AppRouter() {
  const { user } = useAuth();
  const { pathname } = useLocation();
  const role = user?.role as Role | undefined;
  const adminRoute = routeForView("admin");
  const cicdRoute = routeForView("cicd");
  const appsRoute = routeForView("apps");

  // Ruling C keeps Admin confined to system management. Direct navigation to
  // every other page, including CICD Agent diagnostics, returns to /admin.
  if (role && canAccessRoute(adminRoute, role) && !pathMatches(pathname, adminRoute.path)) {
    return <Navigate to={adminRoute.path} replace />;
  }

  // Users who can access App 工作台 but not CICD 工作台 are bounced to the
  // former. Both permission checks consume the shared route matrix.
  if (
    role
    && pathMatches(pathname, cicdRoute.path)
    && !canAccessRoute(cicdRoute, role)
    && canAccessRoute(appsRoute, role)
  ) {
    return <Navigate to={appsRoute.path} replace />;
  }

  return (
    <Routes>
      {ROUTES.map((route) => (
        <Route
          key={route.view}
          path={route.path}
          element={
            <RequireRole
              roles={route.roles}
              fallback={
                <section className="view active p-2r">
                  <EmptyState compact title="无权限访问此页面。" />
                </section>
              }
            >
              {FEATURE_MAP[route.view] ?? <Placeholder label={route.label} />}
            </RequireRole>
          }
        />
      ))}
      <Route path="/cicd-assistant-v2" element={<Navigate to="/cicd-assistant" replace />} />
      {/* Catch-all: redirect to root */}
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
