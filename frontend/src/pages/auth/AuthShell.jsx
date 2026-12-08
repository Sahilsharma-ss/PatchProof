import { Link, Navigate, useLocation } from "react-router-dom";
import { Info } from "lucide-react";

import { GitHubIcon, GoogleIcon } from "../../components/common/icons";
import { Button } from "../../components/common/Button";
import { Logo } from "../../components/common/Logo";
import { Notice, Skeleton } from "../../components/common/feedback";
import { ThemeToggle } from "../../components/layout/HeaderControls";
import { useAuth } from "../../context/AuthContext";
import { AUTH_METHODS, loginWithGitHub } from "../../services/authService";

/** Shared frame for the login and signup pages. Sends logged-in users onward. */
export function AuthShell({ title, subtitle, footer, children }) {
  const { status } = useAuth();
  const location = useLocation();

  if (status === "authenticated") {
    return <Navigate to={location.state?.from || "/dashboard"} replace />;
  }

  return (
    <div className="flex min-h-screen flex-col">
      <header className="flex h-14 items-center justify-between px-4 sm:px-6">
        <Logo />
        <ThemeToggle />
      </header>
      <main className="flex flex-1 items-center justify-center px-4 pb-16">
        <div className="page-enter w-full max-w-sm">
          <h1 className="text-xl font-semibold tracking-tight">{title}</h1>
          <p className="mt-1 text-sm text-muted">{subtitle}</p>
          <div className="mt-6">
            {status === "loading" ? <Skeleton className="h-11 w-full" /> : children}
          </div>
          <p className="mt-6 text-center text-sm text-muted">{footer}</p>
        </div>
      </main>
    </div>
  );
}

export function ProviderButtons({ verb }) {
  return (
    <div className="space-y-3">
      <Button variant="primary" size="lg" className="w-full" onClick={loginWithGitHub}>
        <GitHubIcon size={17} /> {verb} with GitHub
      </Button>
      <Button
        variant="secondary"
        size="lg"
        className="w-full"
        disabled={!AUTH_METHODS.google.available}
        title="Google sign-in is not available yet"
      >
        <GoogleIcon size={17} /> {verb} with Google
        <span className="rounded bg-neutral-soft px-1.5 py-px text-[10px] uppercase tracking-wide text-subtle">Soon</span>
      </Button>
    </div>
  );
}

export function Divider({ children = "or" }) {
  return (
    <div className="my-5 flex items-center gap-3 text-xs text-subtle" role="separator">
      <span className="h-px flex-1 bg-line" /> {children} <span className="h-px flex-1 bg-line" />
    </div>
  );
}

export function UnavailableNote({ children }) {
  return <Notice tone="neutral" icon={Info}>{children}</Notice>;
}

export function Field({ id, label, type = "text", ...props }) {
  return (
    <div>
      <label htmlFor={id} className="mb-1.5 block text-[13px] font-medium">{label}</label>
      <input
        id={id}
        type={type}
        disabled
        className="h-10 w-full rounded-md border border-line-strong bg-surface px-3 text-sm placeholder:text-subtle disabled:opacity-60"
        {...props}
      />
    </div>
  );
}

export function AuthLink({ to, children }) {
  return <Link to={to} className="font-medium text-fg underline-offset-4 hover:underline">{children}</Link>;
}
