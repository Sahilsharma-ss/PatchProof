import { Link } from "react-router-dom";
import { Moon, Sun } from "lucide-react";

import { Button, LinkButton } from "../../components/common/Button";
import { Card, Row, Unavailable } from "../../components/common/Card";
import { GitHubIcon, GoogleIcon } from "../../components/common/icons";
import { Notice } from "../../components/common/feedback";
import { StatusBadge } from "../../components/common/StatusBadge";
import { Avatar } from "../../components/layout/HeaderControls";
import { GITHUB_APP_URL } from "../../config/env";
import { useAuth } from "../../context/AuthContext";
import { useTheme } from "../../context/ThemeContext";
import { useAsync } from "../../hooks/useAsync";
import { listRepositories } from "../../services/repositoryService";

export function Profile() {
  const { user } = useAuth();
  return (
    <div className="max-w-2xl space-y-6">
      <h1 className="text-2xl font-semibold tracking-tight">Profile</h1>
      <Card title="Account">
        <div className="mb-3 flex items-center gap-4">
          <Avatar user={user} size={56} />
          <div>
            <div className="font-medium">{user.name || user.login}</div>
            <div className="text-sm text-muted">@{user.login}</div>
          </div>
        </div>
        <div className="divide-y divide-line">
          <Row label="Full name">{user.name || <Unavailable />}</Row>
          <Row label="Username">@{user.login}</Row>
          <Row label="Email address">{user.email || <Unavailable />}</Row>
          <Row label="Account created"><Unavailable /></Row>
        </div>
      </Card>
      <Card title="Sign-in methods">
        <div className="divide-y divide-line">
          <Row label={<span className="inline-flex items-center gap-2"><GitHubIcon size={15} /> GitHub</span>}>
            <StatusBadge tone="success">Connected</StatusBadge>
          </Row>
          <Row label={<span className="inline-flex items-center gap-2"><GoogleIcon size={15} /> Google</span>}>
            <StatusBadge tone="neutral">Not available yet</StatusBadge>
          </Row>
        </div>
      </Card>
    </div>
  );
}

export function Settings() {
  const { theme, setTheme } = useTheme();
  return (
    <div className="max-w-2xl space-y-6">
      <h1 className="text-2xl font-semibold tracking-tight">Account settings</h1>

      <Card title="Appearance">
        <div className="flex gap-2" role="radiogroup" aria-label="Theme">
          {[["dark", Moon, "Dark"], ["light", Sun, "Light"]].map(([key, Icon, label]) => (
            <button
              key={key}
              type="button"
              role="radio"
              aria-checked={theme === key}
              onClick={() => setTheme(key)}
              className={`flex h-10 items-center gap-2 rounded-md border px-4 text-sm ${
                theme === key ? "border-brand text-fg" : "border-line-strong text-muted hover:text-fg"
              }`}
            >
              <Icon size={15} aria-hidden="true" /> {label}
            </button>
          ))}
        </div>
      </Card>

      <Card title="Connected accounts" action={<Link to="/settings/integrations" className="text-sm text-muted hover:text-fg">Manage →</Link>}>
        <p className="text-sm text-muted">GitHub connection and repository permissions.</p>
      </Card>

      {[
        ["Personal information", "Editing your name and email needs backend support."],
        ["Password", "Email and password sign-in is not available, so there is no password to manage."],
        ["Notification preferences", "Notifications are not available yet."],
        ["Active sessions", "Listing and revoking sessions needs a sessions endpoint."],
      ].map(([title, text]) => (
        <Card key={title} title={title} action={<StatusBadge tone="neutral">Planned</StatusBadge>}>
          <p className="text-sm text-muted">{text}</p>
        </Card>
      ))}

      <Card title="Delete account" action={<StatusBadge tone="neutral">Planned</StatusBadge>}>
        <p className="mb-3 text-sm text-muted">Account deletion is not available yet.</p>
        <Button variant="danger" size="sm" disabled>Delete account</Button>
      </Card>
    </div>
  );
}

export function Integrations() {
  const { user } = useAuth();
  const { data, error, loading } = useAsync((signal) => listRepositories(signal), []);

  const installation = loading
    ? ["neutral", "Checking..."]
    : error ? ["warning", "Could not check"]
    : data.length > 0 ? ["success", `Installed · ${data.length} ${data.length === 1 ? "repository" : "repositories"}`]
    : ["warning", "No repositories accessible"];

  return (
    <div className="max-w-2xl space-y-6">
      <h1 className="text-2xl font-semibold tracking-tight">Integrations</h1>

      <Card title="GitHub">
        <div className="divide-y divide-line">
          <Row label="Account">@{user.login} <StatusBadge tone="success" className="ml-2">Connected</StatusBadge></Row>
          <Row label="PatchProof GitHub App"><StatusBadge tone={installation[0]}>{installation[1]}</StatusBadge></Row>
          <Row label="Webhooks"><Unavailable /></Row>
        </div>
        <div className="mt-4">
          {GITHUB_APP_URL ? (
            <LinkButton href={GITHUB_APP_URL} variant="secondary" size="sm">Manage repository permissions</LinkButton>
          ) : (
            <Button variant="secondary" size="sm" disabled title="Set VITE_GITHUB_APP_URL to enable this link">
              Manage repository permissions
            </Button>
          )}
        </div>
      </Card>

      <Notice tone="neutral" title="Signing in is separate from repository access">
        Logging in with GitHub does not give PatchProof access to your repositories. Access is controlled by the
        repositories you grant to the GitHub App.
      </Notice>
    </div>
  );
}
