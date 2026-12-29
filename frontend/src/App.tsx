import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { lazy, Suspense, useState } from "react";
import { createBrowserRouter, Link, RouterProvider } from "react-router-dom";
import { AppShell } from "./app/AppShell";
import { AutoDesignPage } from "./features/auto/AutoDesignPage";
import { PurposePage } from "./features/workspace/PurposePage";
import { ToolRunPage } from "./features/workspace/ToolRunPage";
import { ToolsPage } from "./features/workspace/ToolsPage";
import { EmptyState, Spinner } from "./components/ui";
import { ToastProvider } from "./components/Toast";
import { useI18n } from "./i18n";
import { AppSettings } from "./routes/AppSettings";
import { ProjectHome } from "./routes/ProjectHome";
import { ProjectSettings } from "./routes/ProjectSettings";
import { ProjectsPage } from "./routes/ProjectsPage";
import { BuilderPage } from "./routes/BuilderPage";
import { CaseReviewPage } from "./routes/CaseReviewPage";
import { DatasetsPage } from "./routes/DatasetsPage";
import { EvalReportPage } from "./routes/EvalReportPage";
import { EvaluationsPage } from "./routes/EvaluationsPage";
import { ComparePage } from "./routes/ComparePage";
import { ExperimentsPage } from "./routes/ExperimentsPage";
import { ExportPage } from "./routes/ExportPage";
import { FailureCasePage } from "./routes/FailureCasePage";
import { ContractPage } from "./routes/ContractPage";
import { PlaygroundPage } from "./routes/PlaygroundPage";
import { JobsPage } from "./routes/JobsPage";
import { ReviewPage } from "./routes/ReviewPage";
import { SourcesPage } from "./routes/SourcesPage";
import { VersionComparePage } from "./routes/VersionComparePage";
import { OptimizationPage } from "./routes/OptimizationPage";
import { FeedsPage } from "./routes/FeedsPage";
import { ResearchPage } from "./routes/ResearchPage";
import { AcceptancePage } from "./routes/AcceptancePage";
import { ConnectionsPage } from "./routes/ConnectionsPage";
import { TemplatesPage } from "./routes/TemplatesPage";

// 실험 상세(P15)는 차트 라이브러리(Recharts)를 쓰므로 열 때만 불러온다(번들 분리)
const ExperimentPage = lazy(() => import("./routes/ExperimentPage").then((m) => ({ default: m.ExperimentPage })));

function NotFound() {
  const { t } = useI18n();
  return (
    <div className="page">
      <EmptyState title={t("notFound.title")} body={t("notFound.body")} actions={<Link to="/">{t("notFound.action")}</Link>} />
    </div>
  );
}

export function routes() {
  return [
    {
      element: <AppShell />,
      children: [
        { path: "/", element: <ProjectsPage /> },
        { path: "/templates", element: <TemplatesPage /> },
        { path: "/settings", element: <AppSettings /> },
        { path: "/settings/:section", element: <AppSettings /> },
        { path: "/projects/:pid", element: <ProjectHome /> },
        { path: "/projects/:pid/settings", element: <ProjectSettings /> },
        { path: "/projects/:pid/purpose", element: <PurposePage /> },
        { path: "/projects/:pid/tools", element: <ToolsPage /> },
        { path: "/projects/:pid/tools/:rid", element: <ToolRunPage /> },
        { path: "/projects/:pid/contract", element: <ContractPage /> },
        { path: "/projects/:pid/sources", element: <SourcesPage /> },
        { path: "/projects/:pid/sources/:doc/review", element: <ReviewPage /> },
        { path: "/projects/:pid/jobs", element: <JobsPage /> },
        { path: "/projects/:pid/export", element: <ExportPage /> },
        { path: "/projects/:pid/auto", element: <AutoDesignPage /> },
        { path: "/projects/:pid/builder", element: <BuilderPage /> },
        { path: "/projects/:pid/builder/versions", element: <VersionComparePage /> },
        { path: "/projects/:pid/playground", element: <PlaygroundPage /> },
        { path: "/projects/:pid/datasets", element: <DatasetsPage /> },
        { path: "/projects/:pid/datasets/:did/cases/:cid", element: <CaseReviewPage /> },
        { path: "/projects/:pid/evaluations", element: <EvaluationsPage /> },
        { path: "/projects/:pid/compare", element: <ComparePage /> },
        { path: "/projects/:pid/evaluations/:eid", element: <EvalReportPage /> },
        { path: "/projects/:pid/evaluations/:eid/cases/:crid", element: <FailureCasePage /> },
        { path: "/projects/:pid/experiments", element: <ExperimentsPage /> },
        { path: "/projects/:pid/optimize", element: <OptimizationPage /> },
        { path: "/projects/:pid/feeds", element: <FeedsPage /> },
        { path: "/projects/:pid/research", element: <ResearchPage /> },
        { path: "/projects/:pid/research/:rid", element: <ResearchPage /> },
        { path: "/projects/:pid/connections", element: <ConnectionsPage /> },
        { path: "/projects/:pid/acceptance", element: <AcceptancePage /> },
        { path: "/projects/:pid/acceptance/studies/:sid", element: <AcceptancePage /> },
        { path: "/projects/:pid/experiments/:xid", element: (
            <Suspense fallback={<Spinner />}>
              <ExperimentPage />
            </Suspense>
          ),
        },
        { path: "*", element: <NotFound /> },
      ],
    },
  ];
}

export function App() {
  const [qc] = useState(() => new QueryClient({ defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } } }));
  const [router] = useState(() => createBrowserRouter(routes()));
  return (
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <RouterProvider router={router} />
      </ToastProvider>
    </QueryClientProvider>
  );
}
