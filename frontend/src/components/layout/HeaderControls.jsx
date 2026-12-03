import { useCallback, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Bell, FolderGit2, LogOut, Moon, Plug, Settings, Sun, User } from "lucide-react";

import { useAuth } from "../../context/AuthContext";
import { useTheme } from "../../context/ThemeContext";
import { useDismiss } from "../../hooks/useDismiss";

export function ThemeToggle() {
  const { theme, toggleTheme } = useTheme();
  const Icon = theme === "dark" ? Sun : Moon;
  return (
    <button
      type="button"
      onClick={toggleTheme}
      aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
      className="flex h-9 w-9 items-center justify-center rounded-md text-muted transition-colors hover:bg-surface-2 hover:text-fg"
    >
      <Icon size={17} aria-hidden="true" />
    </button>
  );
}

export function NotificationsButton() {
  const [open, setOpen] = useState(false);
  const ref = useRef(null);
  const close = useCallback(() => setOpen(false), []);
  useDismiss(ref, open, close);

  return (
    <div className="relative" ref={ref}>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-label="Notifications"
        aria-expanded={open}
        className="flex h-9 w-9 items-center justify-center rounded-md text-muted transition-colors hover:bg-surface-2 hover:text-fg"
      >
        <Bell size={17} aria-hidden="true" />
      </button>
      {open && (
        <div className="absolute right-0 z-30 mt-2 w-72 rounded-lg border border-line bg-surface p-4 text-sm shadow-lg">
          <div className="font-medium">Notifications</div>
          <p className="mt-1 text-muted">Notifications are not available yet.</p>
        </div>
      )}
    </div>
  );
}

export function Avatar({ user, size = 32 }) {
  const initial = (user?.login || "?").charAt(0).toUpperCase();
  if (user?.avatar_url) {
    return (
      <img
        src={user.avatar_url}
        alt=""
        width={size}
        height={size}
        className="rounded-full border border-line object-cover"
        style={{ width: size, height: size }}
      />
    );
  }
  return (
    <span
      className="flex items-center justify-center rounded-full bg-surface-2 text-xs font-medium text-muted border border-line"
      style={{ width: size, height: size }}
      aria-hidden="true"
    >
      {initial}
    </span>
  );
}

const MENU = [
  { to: "/profile", label: "My Profile", icon: User },
  { to: "/projects", label: "My Projects", icon: FolderGit2 },
  { to: "/settings", label: "Account Settings", icon: Settings },
  { to: "/settings/integrations", label: "Connected Accounts", icon: Plug },
];

export function UserMenu() {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const ref = useRef(null);
  const close = useCallback(() => setOpen(false), []);
  useDismiss(ref, open, close);

  const handleLogout = async () => {
    close();
    await logout();
    navigate("/", { replace: true });
  };

  return (
    <div className="relative" ref={ref}>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label="Open account menu"
        className="flex items-center rounded-full ring-offset-2 ring-offset-bg transition hover:ring-2 hover:ring-line-strong"
      >
        <Avatar user={user} />
      </button>

      {open && (
        <div role="menu" className="absolute right-0 z-30 mt-2 w-64 rounded-lg border border-line bg-surface py-1 shadow-lg">
          <div className="border-b border-line px-4 py-3">
            <div className="truncate font-medium">{user?.name || user?.login}</div>
            <div className="truncate text-xs text-muted">
              {user?.email || `@${user?.login}`}
            </div>
          </div>
          {MENU.map(({ to, label, icon: Icon }) => (
            <Link
              key={to}
              to={to}
              role="menuitem"
              onClick={close}
              className="flex items-center gap-3 px-4 py-2 text-sm text-muted hover:bg-surface-2 hover:text-fg"
            >
              <Icon size={15} aria-hidden="true" /> {label}
            </Link>
          ))}
          <div className="my-1 border-t border-line" />
          <button
            type="button"
            role="menuitem"
            onClick={handleLogout}
            className="flex w-full items-center gap-3 px-4 py-2 text-left text-sm text-muted hover:bg-surface-2 hover:text-fg"
          >
            <LogOut size={15} aria-hidden="true" /> Logout
          </button>
        </div>
      )}
    </div>
  );
}
