import {
  Activity, Bug, Database, FlaskConical, FolderGit2, GitPullRequest, History, LayoutDashboard,
  Network, Plug, ScanLine, Settings, Sigma,
} from "lucide-react";

// `live` = backed by a real endpoint today; false = planned (page shows the contract it needs).

export const MAIN_NAV = [
  { label: "Dashboard", to: "/dashboard", icon: LayoutDashboard, live: true },
  { label: "Projects", to: "/projects", icon: FolderGit2, live: true },
  { label: "Activity", to: "/activity", icon: Activity, live: false },
  { label: "Settings", to: "/settings", icon: Settings, live: true },
];

export const projectNav = (base) => [
  {
    group: "Workspace",
    items: [
      { label: "Overview", to: base, end: true, icon: LayoutDashboard, live: true },
      { label: "Pull Requests", to: `${base}/pull-requests`, icon: GitPullRequest, live: false },
      { label: "Review Runs", to: `${base}/reviews`, icon: FlaskConical, live: false },
      { label: "Findings", to: `${base}/findings`, icon: Bug, live: false },
    ],
  },
  {
    group: "Repository Intelligence",
    items: [
      { label: "Knowledge Base", to: `${base}/knowledge-base`, icon: Database, live: true },
      { label: "Symbols", to: `${base}/symbols`, icon: Sigma, live: true },
      { label: "Dependency Graph", to: `${base}/dependencies`, icon: Network, live: false },
      { label: "Repository Scans", to: `${base}/scans`, icon: ScanLine, live: true },
      { label: "Versions", to: `${base}/versions`, icon: History, live: true },
    ],
  },
  {
    group: "Configuration",
    items: [
      { label: "Project Settings", to: `${base}/settings`, icon: Settings, live: true },
      { label: "Integrations", to: "/settings/integrations", icon: Plug, live: true },
    ],
  },
];

// Breadcrumb labels for fixed path segments.
export const SEGMENT_LABELS = {
  dashboard: "Dashboard", projects: "Projects", new: "New project", activity: "Activity",
  settings: "Settings", integrations: "Integrations", profile: "Profile",
  "pull-requests": "Pull Requests", scans: "Scans", reviews: "Review Runs", findings: "Findings",
  "knowledge-base": "Knowledge Base", symbols: "Symbols", dependencies: "Dependency Graph", versions: "Versions",
};
