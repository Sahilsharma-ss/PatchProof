# PatchProof frontend

React 19 + Vite + Tailwind CSS v4 + React Router. Dark theme by default, light theme available.

## Run

```bash
npm install
npm run dev          # http://localhost:5173, talks to the backend at VITE_API_URL
npm run lint
npm run build
```

Environment variables (all optional, all public: never put secrets in `VITE_*`):

| Variable | Default | Purpose |
|---|---|---|
| `VITE_API_URL` | `http://localhost:8000` | FastAPI backend |
| `VITE_API_MOCK` | off | `true` = demo mode with simulated API responses (`src/mocks`, clearly bannered) |
| `VITE_GITHUB_APP_URL` | none | Enables the "Manage repository permissions" link |
| `VITE_PROJECT_GITHUB_URL` | none | Footer GitHub link |

Demo mode lets you click through login, dashboard, onboarding (including a failing repository) and a project
without a backend: `VITE_API_MOCK=true npm run dev`.

## Layout

```
src/
  config/        env
  services/      api client + auth / repository / project services (the only code that calls the backend)
  context/       AuthContext, ThemeContext
  hooks/         useAsync, useDismiss
  routes/        ProtectedRoute
  components/    common (Button, StatusBadge, MetricCard, feedback...), layout, projects, landing
  pages/         public, auth, dashboard, projects
  constants/     navigation, plannedPages
  mocks/         demo-mode data (never mixed with real responses)
  utils/         format, activity
docs/API_CONTRACTS.md   endpoints in use + endpoints the planned pages need
```

## Status

Real (backend exists): landing, login via GitHub, dashboard, project list, create-project wizard with live status,
project overview, repository scans (latest scan), versions (current MAIN snapshot), project settings (general,
GitHub integration, indexing with manual rescan).

Partly planned: each of those pages also has clearly labelled "Planned" sections for data the backend does not
return yet (scan history, version history, PR overlays, review and verification configuration, danger zone).

Fully planned (routed, show the API they need): pull requests, reviews, findings, knowledge base, dependency graph,
scan detail, activity. See `docs/API_CONTRACTS.md`.

Project pages share one status poll (`ProjectLayout`): while a clone or scan is running they refresh every 3 s.
