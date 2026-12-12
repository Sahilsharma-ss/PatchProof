import { lazy, Suspense } from "react";
import { Navigate, Route, Routes } from "react-router-dom";

import { PlannedPage } from "./components/common/PlannedPage";
import { AppLayout } from "./components/layout/AppLayout";
import { ProjectLayout } from "./components/layout/ProjectLayout";
import { PublicLayout } from "./components/layout/PublicLayout";
import { PLANNED } from "./constants/plannedPages";
import AuthCallback from "./pages/auth/AuthCallback";
import Login from "./pages/auth/Login";
import Signup from "./pages/auth/Signup";
import { Integrations, Profile, Settings } from "./pages/dashboard/Account";
import Dashboard from "./pages/dashboard/Dashboard";
import Projects from "./pages/dashboard/Projects";
import NewProject from "./pages/projects/NewProject";
import ProjectOverview from "./pages/projects/ProjectOverview";
import ProjectScans from "./pages/projects/ProjectScans";
import ReviewDetail from "./pages/projects/ReviewDetail";
import ProjectFindings from "./pages/projects/ProjectFindings";
import ProjectReviews from "./pages/projects/ProjectReviews";
import ProjectSettings from "./pages/projects/ProjectSettings";
import ProjectVersions from "./pages/projects/ProjectVersions";
import ProjectScanDetail from "./pages/projects/ProjectScanDetail";
import PullRequestDetail from "./pages/pullRequests/PullRequestDetail";
import PullRequests from "./pages/pullRequests/PullRequests";
import About from "./pages/public/About";
import Docs from "./pages/public/Docs";
import Landing from "./pages/public/Landing";
import { ProtectedRoute } from "./routes/ProtectedRoute";

// The explorer pulls in the syntax highlighter, so it loads on demand.
const KnowledgeBase = lazy(() => import("./pages/knowledge/KnowledgeBase"));
const Symbols = lazy(() => import("./pages/knowledge/Symbols"));
// React Flow and the layout engine load only when the graph is opened.
const DependencyGraph = lazy(() => import("./pages/knowledge/DependencyGraph"));
const lazyPage = (el) => <Suspense fallback={<p className="text-sm text-muted" aria-busy="true">Loading…</p>}>{el}</Suspense>;

const planned = (key) => <PlannedPage config={PLANNED[key]} />;

/**
 * Route table. Public pages use PublicLayout; everything behind login uses AppLayout;
 * /projects/:projectId/* additionally loads the project once (ProjectLayout).
 */
export default function App() {
  return (
    <Routes>
      <Route element={<PublicLayout />}>
        <Route index element={<Landing />} />
        <Route path="about" element={<About />} />
        <Route path="docs" element={<Docs />} />
      </Route>

      <Route path="login" element={<Login />} />
      <Route path="signup" element={<Signup />} />
      <Route path="auth/callback" element={<AuthCallback />} />

      <Route element={<ProtectedRoute />}>
        <Route element={<AppLayout />}>
          <Route path="dashboard" element={<Dashboard />} />
          <Route path="projects" element={<Projects />} />
          <Route path="projects/new" element={<NewProject />} />
          <Route path="activity" element={planned("activity")} />
          <Route path="settings" element={<Settings />} />
          <Route path="settings/integrations" element={<Integrations />} />
          <Route path="profile" element={<Profile />} />

          <Route path="projects/:projectId" element={<ProjectLayout />}>
            <Route index element={<ProjectOverview />} />
            <Route path="pull-requests" element={<PullRequests />} />
            <Route path="pull-requests/:prNumber" element={<PullRequestDetail />} />
            <Route path="scans" element={<ProjectScans />} />
            <Route path="scans/:scanId" element={<ProjectScanDetail />} />
            <Route path="reviews" element={<ProjectReviews />} />
            <Route path="reviews/:reviewId" element={<ReviewDetail />} />
            <Route path="findings" element={<ProjectFindings />} />
            <Route path="knowledge-base" element={lazyPage(<KnowledgeBase />)} />
            <Route path="symbols" element={lazyPage(<Symbols />)} />
            <Route path="dependencies" element={lazyPage(<DependencyGraph />)} />
            <Route path="versions" element={<ProjectVersions />} />
            <Route path="settings" element={<ProjectSettings />} />
          </Route>
        </Route>
      </Route>

      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
