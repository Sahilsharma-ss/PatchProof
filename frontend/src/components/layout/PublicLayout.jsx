import { Link, NavLink, Outlet } from "react-router-dom";
import { Plus } from "lucide-react";

import { PROJECT_GITHUB_URL } from "../../config/env";
import { useAuth } from "../../context/AuthContext";
import { LinkButton } from "../common/Button";
import { Logo } from "../common/Logo";
import { NotificationsButton, ThemeToggle, UserMenu } from "./HeaderControls";

const navLink = ({ isActive }) =>
  `rounded-md px-3 py-1.5 text-sm transition-colors hover:text-fg ${isActive ? "text-fg" : "text-muted"}`;

export function PublicNavbar() {
  const { status } = useAuth();
  const signedIn = status === "authenticated";

  return (
    <header className="sticky top-0 z-40 border-b border-line bg-bg/85 backdrop-blur">
      <div className="mx-auto flex h-14 max-w-6xl items-center justify-between px-4 sm:px-6">
        <div className="flex items-center gap-4 sm:gap-6">
          <Logo />
          <nav aria-label="Product" className="hidden items-center gap-1 sm:flex">
            <a href="/#how-it-works" className="rounded-md px-3 py-1.5 text-sm text-muted transition-colors hover:text-fg">
              How it works
            </a>
            <NavLink to="/docs" className={navLink}>Documentation</NavLink>
            <NavLink to="/about" className={navLink}>About</NavLink>
          </nav>
        </div>

        <div className="flex items-center gap-1.5">
          <ThemeToggle />
          {signedIn ? (
            <>
              <Link to="/projects" className="hidden rounded-md px-3 py-1.5 text-sm text-muted hover:text-fg sm:block">
                My Projects
              </Link>
              <LinkButton to="/projects/new" variant="primary" size="sm" className="hidden sm:inline-flex">
                <Plus size={14} aria-hidden="true" /> Create Project
              </LinkButton>
              <NotificationsButton />
              <UserMenu />
            </>
          ) : (
            <>
              <LinkButton to="/login" variant="ghost" size="sm">Login</LinkButton>
              <LinkButton to="/signup" variant="primary" size="sm">Create Account</LinkButton>
            </>
          )}
        </div>
      </div>
    </header>
  );
}

function FooterGroup({ title, children }) {
  return (
    <div>
      <h2 className="text-xs font-medium uppercase tracking-wider text-subtle">{title}</h2>
      <ul className="mt-3 space-y-2 text-sm">{children}</ul>
    </div>
  );
}

const Soon = ({ children }) => (
  <li>
    <span className="cursor-default text-subtle" title="Not available yet">{children}</span>
  </li>
);

export function PublicFooter() {
  return (
    <footer className="border-t border-line">
      <div className="mx-auto grid max-w-6xl gap-8 px-4 py-12 sm:grid-cols-2 sm:px-6 lg:grid-cols-4">
        <div>
          <Logo />
          <p className="mt-3 max-w-xs text-sm text-muted">Don't just review code. Verify it.</p>
        </div>
        <FooterGroup title="Product">
          <li><a href="/#how-it-works" className="text-muted hover:text-fg">How it works</a></li>
          <li><Link to="/docs" className="text-muted hover:text-fg">Documentation</Link></li>
        </FooterGroup>
        <FooterGroup title="Project">
          <li><Link to="/about" className="text-muted hover:text-fg">About</Link></li>
          {PROJECT_GITHUB_URL ? (
            <li><a href={PROJECT_GITHUB_URL} target="_blank" rel="noreferrer noopener" className="text-muted hover:text-fg">GitHub</a></li>
          ) : (
            <Soon>GitHub</Soon>
          )}
        </FooterGroup>
        <FooterGroup title="Legal">
          <Soon>Privacy</Soon>
          <Soon>Terms</Soon>
          <Soon>Contact</Soon>
        </FooterGroup>
      </div>
      <div className="border-t border-line py-5 text-center text-xs text-subtle">
        © {new Date().getFullYear()} PatchProof. All rights reserved.
      </div>
    </footer>
  );
}

export function PublicLayout() {
  return (
    <div className="flex min-h-screen flex-col">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:left-3 focus:top-3 focus:z-50 focus:rounded-md focus:bg-surface focus:px-3 focus:py-2">
        Skip to content
      </a>
      <PublicNavbar />
      <main id="main" className="flex-1">
        <Outlet />
      </main>
      <PublicFooter />
    </div>
  );
}
