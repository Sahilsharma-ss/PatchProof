import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { Link, NavLink, Outlet, useLocation, useMatch } from "react-router-dom";
import { ChevronDown, ChevronRight, FlaskConical, PanelLeftClose, PanelLeftOpen, Menu, X } from "lucide-react";

import { MAIN_NAV, projectNav, SEGMENT_LABELS } from "../../constants/navigation";
import { USE_MOCK_API } from "../../config/env";
import { useDismiss } from "../../hooks/useDismiss";
import { listProjects } from "../../services/projectService";
import { Logo } from "../common/Logo";
import { NotificationsButton, ThemeToggle, UserMenu } from "./HeaderControls";

/* ---------------------------------------------------------- breadcrumb labels */

const CrumbContext = createContext({ labels: {}, setLabel: () => {} });

// A page registers a readable name for a dynamic URL segment (e.g. a repository name).
// eslint-disable-next-line react-refresh/only-export-components
export function useCrumbLabel(segment, label) {
  const { setLabel } = useContext(CrumbContext);
  useEffect(() => {
    if (segment && label) setLabel(String(segment), label);
  }, [segment, label, setLabel]);
}

function Breadcrumbs() {
  const { pathname } = useLocation();
  const { labels } = useContext(CrumbContext);
  const parts = pathname.split("/").filter(Boolean);

  const crumbs = parts.map((part, i) => ({
    to: `/${parts.slice(0, i + 1).join("/")}`,
    label: SEGMENT_LABELS[part] || labels[part] || part,
  }));

  return (
    <nav aria-label="Breadcrumb" className="hidden min-w-0 items-center text-sm text-muted md:flex">
      {crumbs.map((c, i) => (
        <span key={c.to} className="flex min-w-0 items-center">
          {i > 0 && <ChevronRight size={14} className="mx-1 shrink-0 text-subtle" aria-hidden="true" />}
          {i === crumbs.length - 1 ? (
            <span className="truncate text-fg" aria-current="page">{c.label}</span>
          ) : (
            <Link to={c.to} className="truncate hover:text-fg">{c.label}</Link>
          )}
        </span>
      ))}
    </nav>
  );
}

/* --------------------------------------------------------------- selectors */

function ProjectSwitcher({ projectId }) {
  const { labels } = useContext(CrumbContext);
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState(null);
  const [error, setError] = useState(false);
  const ref = useRef(null);
  const close = useCallback(() => setOpen(false), []);
  useDismiss(ref, open, close);

  const toggle = () => {
    const next = !open;
    setOpen(next);
    if (next && items === null) {
      listProjects()
        .then((all) => setItems(all.filter((p) => p.connected)))
        .catch(() => setError(true));
    }
  };

  return (
    <div className="relative hidden sm:block" ref={ref}>
      <button
        type="button"
        onClick={toggle}
        aria-haspopup="listbox"
        aria-expanded={open}
        className="flex h-8 max-w-52 items-center gap-1.5 rounded-md border border-line px-2.5 text-[13px] hover:bg-surface-2"
      >
        <span className="truncate">{labels[String(projectId)] || "Project"}</span>
        <ChevronDown size={14} className="shrink-0 text-subtle" aria-hidden="true" />
      </button>
      {open && (
        <div role="listbox" className="absolute left-0 z-30 mt-2 w-64 rounded-lg border border-line bg-surface p-1 shadow-lg">
          {error && <p className="px-3 py-2 text-sm text-danger">Could not load projects.</p>}
          {!error && items === null && <p className="px-3 py-2 text-sm text-muted">Loading...</p>}
          {items?.length === 0 && <p className="px-3 py-2 text-sm text-muted">No connected projects.</p>}
          {items?.map((p) => (
            <Link
              key={p.id}
              to={`/projects/${p.id}`}
              onClick={close}
              role="option"
              aria-selected={String(p.id) === String(projectId)}
              className="block truncate rounded-md px-3 py-2 text-sm hover:bg-surface-2"
            >
              {p.repo.full_name}
            </Link>
          ))}
          <Link to="/projects" onClick={close} className="mt-1 block border-t border-line px-3 py-2 text-xs text-muted hover:text-fg">
            All projects
          </Link>
        </div>
      )}
    </div>
  );
}

/* ----------------------------------------------------------------- sidebar */

function NavItem({ item, collapsed, onNavigate }) {
  const Icon = item.icon;
  return (
    <NavLink
      to={item.to}
      end={item.end}
      onClick={onNavigate}
      title={collapsed ? item.label : undefined}
      className={({ isActive }) =>
        `group flex items-center gap-3 rounded-md px-2.5 py-1.5 text-sm transition-colors ${
          isActive ? "bg-surface-2 font-medium text-fg" : "text-muted hover:bg-surface-2 hover:text-fg"
        } ${collapsed ? "justify-center" : ""}`
      }
    >
      <Icon size={16} className="shrink-0" aria-hidden="true" />
      {!collapsed && <span className="truncate">{item.label}</span>}
      {!collapsed && !item.live && (
        <span className="ml-auto rounded bg-neutral-soft px-1.5 py-px text-[10px] uppercase tracking-wide text-subtle">
          Soon
        </span>
      )}
    </NavLink>
  );
}

function SidebarContent({ collapsed, onNavigate }) {
  const projectMatch = useMatch("/projects/:projectId/*");
  const projectId = projectMatch?.params.projectId;
  const isNewProject = projectId === "new";

  if (projectId && !isNewProject) {
    const groups = projectNav(`/projects/${projectId}`);
    return (
      <div className="space-y-5">
        <Link
          to="/projects"
          onClick={onNavigate}
          className={`flex items-center gap-2 px-2.5 text-xs text-muted hover:text-fg ${collapsed ? "justify-center" : ""}`}
          title="All projects"
        >
          <ChevronRight size={13} className="rotate-180" aria-hidden="true" />
          {!collapsed && "All projects"}
        </Link>
        {groups.map((g) => (
          <div key={g.group}>
            {!collapsed && (
              <div className="mb-1 px-2.5 text-[11px] font-medium uppercase tracking-wider text-subtle">{g.group}</div>
            )}
            <div className="space-y-0.5">
              {g.items.map((item) => (
                <NavItem key={item.to} item={item} collapsed={collapsed} onNavigate={onNavigate} />
              ))}
            </div>
          </div>
        ))}
      </div>
    );
  }

  return (
    <div className="space-y-0.5">
      {MAIN_NAV.map((item) => (
        <NavItem key={item.to} item={item} collapsed={collapsed} onNavigate={onNavigate} />
      ))}
    </div>
  );
}

const COLLAPSE_KEY = "patchproof.sidebar.collapsed";

function readCollapsed() {
  try {
    return localStorage.getItem(COLLAPSE_KEY) === "1";
  } catch {
    return false;
  }
}

/* ------------------------------------------------------------------ layout */

export function AppLayout() {
  const [collapsed, setCollapsed] = useState(readCollapsed);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [labels, setLabels] = useState({});
  const { pathname } = useLocation();
  const projectMatch = useMatch("/projects/:projectId/*");
  const projectId = projectMatch?.params.projectId;
  const inProject = projectId && projectId !== "new";

  const setLabel = useCallback((segment, label) => {
    setLabels((prev) => (prev[segment] === label ? prev : { ...prev, [segment]: label }));
  }, []);
  const crumbs = useMemo(() => ({ labels, setLabel }), [labels, setLabel]);

  const toggleCollapsed = () => {
    setCollapsed((c) => {
      try {
        localStorage.setItem(COLLAPSE_KEY, c ? "0" : "1");
      } catch {
        /* preference is not persisted; it still applies now */
      }
      return !c;
    });
  };

  // Close the mobile drawer when the route changes.
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setMobileOpen(false);
  }, [pathname]);

  return (
    <CrumbContext.Provider value={crumbs}>
      <div className="flex min-h-screen flex-col">
        <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:left-3 focus:top-3 focus:z-50 focus:rounded-md focus:bg-surface focus:px-3 focus:py-2">
          Skip to content
        </a>

        {USE_MOCK_API && (
          <div role="status" className="flex items-center justify-center gap-2 bg-ai-soft px-4 py-1.5 text-xs text-ai">
            <FlaskConical size={13} aria-hidden="true" />
            Demo mode: the data on this page is simulated and is not from a real repository.
          </div>
        )}

        <header className="sticky top-0 z-30 flex h-14 items-center gap-3 border-b border-line bg-bg/90 px-3 backdrop-blur sm:px-4">
          <button
            type="button"
            onClick={() => setMobileOpen(true)}
            aria-label="Open navigation"
            className="flex h-9 w-9 items-center justify-center rounded-md text-muted hover:bg-surface-2 lg:hidden"
          >
            <Menu size={18} aria-hidden="true" />
          </button>
          <Logo to="/dashboard" />
          <span
            className="hidden rounded-md border border-line px-2 py-1 text-xs text-muted sm:block"
            title="Workspaces are not available yet; this is your personal workspace"
          >
            Personal
          </span>
          {inProject && <ProjectSwitcher projectId={projectId} />}
          <Breadcrumbs />
          <div className="ml-auto flex items-center gap-1.5">
            <ThemeToggle />
            <NotificationsButton />
            <UserMenu />
          </div>
        </header>

        <div className="flex flex-1">
          <aside
            className={`sticky top-14 hidden h-[calc(100vh-3.5rem)] shrink-0 flex-col border-r border-line p-3 transition-[width] duration-200 lg:flex ${
              collapsed ? "w-16" : "w-64"
            }`}
            aria-label="Sidebar"
          >
            <div className="flex-1 overflow-y-auto">
              <SidebarContent collapsed={collapsed} />
            </div>
            <button
              type="button"
              onClick={toggleCollapsed}
              aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
              className="mt-3 flex h-8 items-center gap-2 rounded-md px-2.5 text-xs text-muted hover:bg-surface-2 hover:text-fg"
            >
              {collapsed ? <PanelLeftOpen size={16} aria-hidden="true" /> : <PanelLeftClose size={16} aria-hidden="true" />}
              {!collapsed && "Collapse"}
            </button>
          </aside>

          {mobileOpen && (
            <div className="fixed inset-0 z-40 lg:hidden" role="dialog" aria-modal="true" aria-label="Navigation">
              <div className="absolute inset-0 bg-black/50" onClick={() => setMobileOpen(false)} />
              <div className="absolute inset-y-0 left-0 w-64 overflow-y-auto border-r border-line bg-bg p-3">
                <div className="mb-3 flex items-center justify-between px-1">
                  <Logo to="/dashboard" />
                  <button type="button" onClick={() => setMobileOpen(false)} aria-label="Close navigation" className="rounded-md p-1.5 text-muted hover:bg-surface-2">
                    <X size={17} aria-hidden="true" />
                  </button>
                </div>
                <SidebarContent collapsed={false} onNavigate={() => setMobileOpen(false)} />
              </div>
            </div>
          )}

          <main id="main" className="min-w-0 flex-1 px-4 py-6 sm:px-8">
            <div className="page-enter mx-auto max-w-6xl">
              <Outlet />
            </div>
          </main>
        </div>
      </div>
    </CrumbContext.Provider>
  );
}
