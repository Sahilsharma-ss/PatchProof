
import { useEffect, useState, useRef, useCallback } from "react";
import {
  ShieldCheck,
  GitPullRequest,
  Code2,
  Search,
  RefreshCw,
  Lock,
  Globe,
  GitBranch,
  LogOut,
  FolderGit2,
  AlertCircle,
  CheckCircle2,
  Plus,
  ChevronLeft,
  Database,
  Activity,
  Clock,
  ExternalLink,
  Layers,
  BarChart3,
  Cpu,
  FileCode2,
  Tag,
  Zap,
} from "lucide-react";

import "./styles.css";
import "./landing-animations.css";

const API_URL = "http://localhost:8000";

/* ------------------------------------------------------------------ */
/*  GitHub SVG                                                          */
/* ------------------------------------------------------------------ */
function GithubIcon({ size = 18 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="currentColor">
      <path d="M12 .9a11.1 11.1 0 0 0-3.51 21.63c.55.1.76-.24.76-.54v-2.1c-3.1.67-3.76-1.32-3.76-1.32-.5-1.28-1.23-1.62-1.23-1.62-1.01-.69.08-.68.08-.68 1.12.08 1.71 1.15 1.71 1.15.99 1.7 2.59 1.21 3.22.92.1-.72.39-1.21.7-1.49-2.48-.28-5.09-1.24-5.09-5.52 0-1.22.44-2.22 1.15-3-.12-.28-.5-1.42.11-2.95 0 0 .94-.3 3.05 1.15a10.6 10.6 0 0 1 5.55 0c2.11-1.45 3.05-1.15 3.05-1.15.61 1.53.23 2.67.11 2.95.72.78 1.15 1.78 1.15 3 0 4.29-2.62 5.23-5.11 5.51.4.35.75 1.02.75 2.06v3.04c0 .3.2.65.77.54A11.1 11.1 0 0 0 12 .9Z" />
    </svg>
  );
}

/* ------------------------------------------------------------------ */
/*  Shared Navbar                                                        */
/* ------------------------------------------------------------------ */
function Navbar({ user, onLogout }) {
  return (
    <nav className="navbar">
      <div className="logo">
        <ShieldCheck size={22} />
        <span>PatchProof</span>
        <span className="logo-badge">BETA</span>
      </div>

      <div className="nav-right">
        {user ? (
          <>
            <div className="user-pill">
              {user.avatar_url && (
                <img src={user.avatar_url} alt="" className="avatar" />
              )}
              <span className="user-login">{user.name || user.login}</span>
            </div>
            <button className="nav-btn" onClick={onLogout}>
              <LogOut size={14} />
              Sign out
            </button>
          </>
        ) : (
          <span style={{ fontSize: 13, color: "var(--text-muted)" }}>
            AI-Powered PR Verification
          </span>
        )}
      </div>
    </nav>
  );
}

/* ================================================================== */
/*  PARTICLE CANVAS BACKGROUND                                          */
/* ================================================================== */
function ParticleCanvas() {
  const canvasRef = useRef(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    let animId;

    const resize = () => {
      canvas.width = canvas.offsetWidth;
      canvas.height = canvas.offsetHeight;
    };
    resize();
    window.addEventListener("resize", resize);

    // Nodes
    const COUNT = 72;
    const nodes = Array.from({ length: COUNT }, () => ({
      x: Math.random() * canvas.width,
      y: Math.random() * canvas.height,
      vx: (Math.random() - 0.5) * 0.35,
      vy: (Math.random() - 0.5) * 0.35,
      r: Math.random() * 1.8 + 0.6,
      alpha: Math.random() * 0.5 + 0.3,
    }));

    const LINK_DIST = 155;
    const BRAND = "6,182,212";

    const draw = () => {
      ctx.clearRect(0, 0, canvas.width, canvas.height);

      // Update
      nodes.forEach((n) => {
        n.x += n.vx;
        n.y += n.vy;
        if (n.x < 0 || n.x > canvas.width) n.vx *= -1;
        if (n.y < 0 || n.y > canvas.height) n.vy *= -1;
      });

      // Links
      for (let i = 0; i < nodes.length; i++) {
        for (let j = i + 1; j < nodes.length; j++) {
          const dx = nodes[i].x - nodes[j].x;
          const dy = nodes[i].y - nodes[j].y;
          const dist = Math.sqrt(dx * dx + dy * dy);
          if (dist < LINK_DIST) {
            const opacity = (1 - dist / LINK_DIST) * 0.18;
            ctx.beginPath();
            ctx.moveTo(nodes[i].x, nodes[i].y);
            ctx.lineTo(nodes[j].x, nodes[j].y);
            ctx.strokeStyle = `rgba(${BRAND},${opacity})`;
            ctx.lineWidth = 1;
            ctx.stroke();
          }
        }
      }

      // Dots
      nodes.forEach((n) => {
        ctx.beginPath();
        ctx.arc(n.x, n.y, n.r, 0, Math.PI * 2);
        ctx.fillStyle = `rgba(${BRAND},${n.alpha})`;
        ctx.fill();
      });

      animId = requestAnimationFrame(draw);
    };
    draw();

    return () => {
      cancelAnimationFrame(animId);
      window.removeEventListener("resize", resize);
    };
  }, []);

  return (
    <canvas
      ref={canvasRef}
      style={{
        position: "absolute",
        inset: 0,
        width: "100%",
        height: "100%",
        pointerEvents: "none",
        zIndex: 0,
      }}
    />
  );
}

/* ================================================================== */
/*  LIVE TERMINAL  — animated PR review output                          */
/* ================================================================== */
const TERMINAL_LINES = [
  { delay: 0,    color: "#2d6a72", text: "$ patchproof analyze --pr 142" },
  { delay: 500,  color: "#06b6d4", text: "▸ Fetching diff from GitHub..." },
  { delay: 1100, color: "#7ba8b0", text: "  › 7 files changed, +312 −48" },
  { delay: 1700, color: "#06b6d4", text: "▸ Building AST index..." },
  { delay: 2300, color: "#7ba8b0", text: "  › 142 symbols resolved" },
  { delay: 2900, color: "#06b6d4", text: "▸ Running Security Agent..." },
  { delay: 3600, color: "#fbbf24", text: "  ⚠ Potential SQL injection — src/api/search.py:84" },
  { delay: 4200, color: "#06b6d4", text: "▸ Running Logic Agent..." },
  { delay: 4800, color: "#7ba8b0", text: "  › No behavioral regressions detected" },
  { delay: 5400, color: "#06b6d4", text: "▸ Generating patch & tests..." },
  { delay: 6100, color: "#06b6d4", text: "▸ Sandbox execution (Docker)..." },
  { delay: 7000, color: "#34d399", text: "  ✓ 93/93 tests passed" },
  { delay: 7600, color: "#34d399", text: "  ✓ Patch verified — posting review to PR" },
  { delay: 8300, color: "#2d6a72", text: "$ _" },
];

function LiveTerminal() {
  const [visibleCount, setVisibleCount] = useState(0);
  const [cycle, setCycle] = useState(0);
  const containerRef = useRef(null);

  useEffect(() => {
    setVisibleCount(0);
    const timers = TERMINAL_LINES.map((line, i) =>
      setTimeout(() => setVisibleCount(i + 1), line.delay)
    );
    // After last line + pause, restart
    const restart = setTimeout(
      () => setCycle((c) => c + 1),
      TERMINAL_LINES[TERMINAL_LINES.length - 1].delay + 3000
    );
    return () => { timers.forEach(clearTimeout); clearTimeout(restart); };
  }, [cycle]);

  // Auto-scroll
  useEffect(() => {
    if (containerRef.current) {
      containerRef.current.scrollTop = containerRef.current.scrollHeight;
    }
  }, [visibleCount]);

  return (
    <div className="terminal-window">
      {/* titlebar */}
      <div className="terminal-bar">
        <span className="t-dot" style={{ background: "#ff5f56" }} />
        <span className="t-dot" style={{ background: "#ffbd2e" }} />
        <span className="t-dot" style={{ background: "#27c93f" }} />
        <span className="terminal-title">patchproof — pr-review</span>
      </div>
      {/* body */}
      <div className="terminal-body" ref={containerRef}>
        {TERMINAL_LINES.slice(0, visibleCount).map((line, i) => (
          <div
            key={`${cycle}-${i}`}
            className="t-line"
            style={{ color: line.color }}
          >
            {line.text}
            {i === visibleCount - 1 && visibleCount < TERMINAL_LINES.length && (
              <span className="t-cursor" />
            )}
          </div>
        ))}
      </div>
    </div>
  );
}

/* ================================================================== */
/*  FLOATING ACTIVITY FEED                                              */
/* ================================================================== */
const FEED_EVENTS = [
  { icon: "✓", color: "#34d399", repo: "sahilsharma-ss/patchproof",    msg: "PR #38 passed — 0 issues" },
  { icon: "⚠", color: "#fbbf24", repo: "team/api-service",              msg: "PR #12 — SQL injection flagged" },
  { icon: "✓", color: "#34d399", repo: "org/frontend-app",              msg: "PR #74 passed — patch applied" },
  { icon: "⚑", color: "#6366f1", repo: "startup/backend",               msg: "PR #5  — indexing repository" },
  { icon: "✓", color: "#34d399", repo: "acme/payments",                 msg: "PR #21 passed — 2 warnings" },
  { icon: "⚠", color: "#fbbf24", repo: "dev/data-pipeline",             msg: "PR #9  — logic regression found" },
];

function ActivityFeed() {
  const [items, setItems] = useState([FEED_EVENTS[0]]);
  const idxRef = useRef(1);

  useEffect(() => {
    const t = setInterval(() => {
      const next = FEED_EVENTS[idxRef.current % FEED_EVENTS.length];
      idxRef.current += 1;
      setItems((prev) => [next, ...prev].slice(0, 4));
    }, 2400);
    return () => clearInterval(t);
  }, []);

  return (
    <div className="activity-feed">
      <div className="feed-header">
        <span className="feed-live-dot" />
        Live activity
      </div>
      {items.map((ev, i) => (
        <div key={i} className={`feed-item ${i === 0 ? "feed-item-new" : ""}`}>
          <span className="feed-icon" style={{ color: ev.color }}>{ev.icon}</span>
          <div className="feed-info">
            <span className="feed-repo">{ev.repo}</span>
            <span className="feed-msg">{ev.msg}</span>
          </div>
        </div>
      ))}
    </div>
  );
}

/* ================================================================== */
/*  ANIMATED STAT (count-up)                                           */
/* ================================================================== */
function AnimatedStat({ target, suffix = "", label }) {
  const [val, setVal] = useState(0);
  const ref = useRef(null);

  useEffect(() => {
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (!entry.isIntersecting) return;
        observer.disconnect();
        const numeric = parseInt(String(target).replace(/\D/g, ""), 10) || 0;
        const duration = 1200;
        const start = performance.now();
        const tick = (now) => {
          const p = Math.min((now - start) / duration, 1);
          const ease = 1 - Math.pow(1 - p, 3);
          setVal(Math.round(ease * numeric));
          if (p < 1) requestAnimationFrame(tick);
        };
        requestAnimationFrame(tick);
      },
      { threshold: 0.4 }
    );
    if (ref.current) observer.observe(ref.current);
    return () => observer.disconnect();
  }, [target]);

  const display =
    typeof target === "string" && /[^\d]/.test(target)
      ? target
      : `${val.toLocaleString()}${suffix}`;

  return (
    <div className="stat" ref={ref}>
      <div className="stat-num">{display}</div>
      <div className="stat-label">{label}</div>
    </div>
  );
}

/* ================================================================== */
/*  LANDING PAGE                                                        */
/* ================================================================== */
function LandingPage() {
  const handleLogin = () => {
    window.location.href = `${API_URL}/api/auth/github/login`;
  };

  return (
    <div className="landing">
      {/* ---- Particle canvas ---- */}
      <div className="canvas-bg">
        <ParticleCanvas />
        {/* aurora blobs */}
        <div className="aurora aurora-1" />
        <div className="aurora aurora-2" />
        <div className="aurora aurora-3" />
      </div>

      <Navbar />

      {/* ---- HERO ---- */}
      <main className="hero hero-split" style={{ position: "relative", zIndex: 1 }}>
        {/* Left copy */}
        <div className="hero-left">
          <div className="eyebrow hero-reveal">
            <Zap size={12} />
            AI-POWERED CODE VERIFICATION
          </div>

          <h1 className="hero-reveal hero-reveal-1">
            Automated PR Review.
            <br />
            <span className="accent gradient-text">Ship With Confidence.</span>
          </h1>

          <p className="hero-sub hero-reveal hero-reveal-2">
            PatchProof connects your GitHub repositories and builds an intelligent
            knowledge base so every pull request gets verified — before it ships.
          </p>

          <div className="cta-row hero-reveal hero-reveal-3">
            <button className="btn-primary btn-glow" onClick={handleLogin}>
              <GithubIcon size={18} />
              Continue with GitHub
            </button>
            <button className="btn-secondary">
              <ExternalLink size={15} />
              View documentation
            </button>
          </div>

          {/* Trust badges */}
          <div className="trust-row hero-reveal hero-reveal-4">
            <span className="trust-badge"><ShieldCheck size={12} /> SOC 2 Ready</span>
            <span className="trust-badge"><CheckCircle2 size={12} /> No token storage</span>
            <span className="trust-badge"><GitBranch size={12} /> GitHub App</span>
          </div>
        </div>

        {/* Right — terminal + feed */}
        <div className="hero-right hero-reveal hero-reveal-2">
          <LiveTerminal />
          <ActivityFeed />
        </div>
      </main>

      {/* ---- STATS ---- */}
      <div className="stats-row" style={{ position: "relative", zIndex: 1 }}>
        <AnimatedStat target="100" suffix="%" label="Automated review" />
        <div className="stats-divider" />
        <AnimatedStat target="< 2 min" label="Avg review time" />
        <div className="stats-divider" />
        <AnimatedStat target={3} suffix="×" label="Self-repair loops" />
        <div className="stats-divider" />
        <AnimatedStat target="Zero" label="Token plain-text storage" />
      </div>

      {/* ---- FEATURES ---- */}
      <div className="features-section" style={{ position: "relative", zIndex: 1 }}>
        <div className="section-label">HOW IT WORKS</div>
        <h2 className="section-title">
          From PR open to verified in minutes
        </h2>
        <div className="features">
          {[
            {
              Icon: GitPullRequest,
              title: "PR Analysis",
              desc: "Deep analysis of every PR across your AST, call graphs, and test coverage.",
              glow: "#06b6d4",
            },
            {
              Icon: ShieldCheck,
              title: "Security Scanning",
              desc: "Dedicated security agent catches vulnerabilities, auth flaws, and injection risks.",
              glow: "#34d399",
            },
            {
              Icon: Cpu,
              title: "Sandbox Execution",
              desc: "Patches run in isolated Docker containers. Regressions caught before they ship.",
              glow: "#f59e0b",
            },
            {
              Icon: Database,
              title: "Knowledge Base",
              desc: "AST-indexed codebase understanding built once, reused across every review.",
              glow: "#22d3ee",
            },
            {
              Icon: Activity,
              title: "Regression Detection",
              desc: "Baseline vs PR test results compared automatically to surface new failures.",
              glow: "#10b981",
            },
            {
              Icon: FileCode2,
              title: "Evidence-Based Reports",
              desc: "Every comment is backed by execution output — not static guesses.",
              glow: "#06b6d4",
            },
          ].map(({ Icon, title, desc, glow }) => (
            <div className="feature-card feature-card-hover" key={title}
              style={{ "--card-glow": glow }}>
              <div className="feature-icon" style={{ background: `${glow}18`, borderColor: `${glow}30`, color: glow }}>
                <Icon size={20} />
              </div>
              <h3>{title}</h3>
              <p>{desc}</p>
            </div>
          ))}
        </div>
      </div>

      {/* ---- CTA BOTTOM ---- */}
      <div className="cta-bottom" style={{ position: "relative", zIndex: 1 }}>
        <div className="cta-bottom-glow" />
        <div className="eyebrow" style={{ marginBottom: 20 }}>
          <Zap size={12} />
          GET STARTED FREE
        </div>
        <h2 style={{ fontSize: "clamp(26px, 4vw, 42px)", fontWeight: 700, letterSpacing: "-0.5px", color: "var(--text-primary)", marginBottom: 14 }}>
          Ready to verify every PR?
        </h2>
        <p style={{ color: "var(--text-secondary)", fontSize: 15, maxWidth: 480, margin: "0 auto 30px" }}>
          Connect your GitHub account in 30 seconds. No credit card required.
        </p>
        <button className="btn-primary btn-glow btn-lg" onClick={handleLogin}>
          <GithubIcon size={20} />
          Connect GitHub — it&apos;s free
        </button>
      </div>

      <p className="landing-footer-note" style={{ position: "relative", zIndex: 1 }}>
        <ShieldCheck size={13} style={{ verticalAlign: "middle", marginRight: 6 }} />
        Your credentials stay on your server. PatchProof never stores tokens in plain text.
      </p>
    </div>
  );
}

/* ================================================================== */
/*  DASHBOARD — shared shell with sidebar                               */
/* ================================================================== */
function Dashboard() {
  const [view, setView] = useState("projects"); // "projects" | "new-project" | "project-detail"
  const [user, setUser] = useState(null);
  const [authLoading, setAuthLoading] = useState(true);

  /* Active project (selected from "Your Projects") */
  const [activeProject, setActiveProject] = useState(null);

  /* ---- Bootstrap: load session user ---- */
  useEffect(() => {
    (async () => {
      try {
        const res = await fetch(`${API_URL}/api/auth/me`, { credentials: "include" });
        if (res.status === 401) { window.location.href = "/"; return; }
        const data = await res.json();
        setUser(data.user);
      } catch {
        window.location.href = "/";
      } finally {
        setAuthLoading(false);
      }
    })();
  }, []);

  const handleLogout = async () => {
    await fetch(`${API_URL}/api/auth/logout`, { method: "POST", credentials: "include" });
    window.location.href = "/";
  };

  const openProject = (project) => {
    setActiveProject(project);
    setView("project-detail");
  };

  if (authLoading) {
    return (
      <div className="dashboard">
        <Navbar />
        <div className="state-center" style={{ flex: 1 }}>
          <RefreshCw className="spin" size={28} style={{ color: "var(--brand-light)" }} />
          <p style={{ color: "var(--text-secondary)", fontSize: 14 }}>Loading your workspace…</p>
        </div>
      </div>
    );
  }

  return (
    <div className="dashboard">
      <Navbar user={user} onLogout={handleLogout} />

      <div className="dashboard-body">
        {/* ---- Sidebar ---- */}
        <aside className="sidebar">
          <span className="sidebar-label">Workspace</span>

          <button
            className={`sidebar-link ${view === "projects" ? "active" : ""}`}
            onClick={() => setView("projects")}
          >
            <Layers size={15} />
            Your Projects
          </button>

          <button
            className={`sidebar-link ${view === "new-project" ? "active" : ""}`}
            onClick={() => setView("new-project")}
          >
            <Plus size={15} />
            New Project
          </button>

          <span className="sidebar-label" style={{ marginTop: 20 }}>
            Account
          </span>

          {user && (
            <div
              style={{
                display: "flex",
                alignItems: "center",
                gap: 9,
                padding: "8px 10px",
                borderRadius: 8,
                background: "var(--bg-pill)",
                border: "1px solid var(--border)",
              }}
            >
              {user.avatar_url && (
                <img src={user.avatar_url} alt="" className="avatar" />
              )}
              <div style={{ minWidth: 0 }}>
                <div
                  style={{
                    fontSize: 12,
                    fontWeight: 600,
                    color: "var(--text-primary)",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                >
                  {user.name || user.login}
                </div>
                <div
                  style={{
                    fontSize: 11,
                    color: "var(--text-muted)",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                >
                  @{user.login}
                </div>
              </div>
            </div>
          )}

          <div className="sidebar-spacer" />

          <button className="sidebar-link" onClick={handleLogout}>
            <LogOut size={15} />
            Sign out
          </button>
        </aside>

        {/* ---- Main content ---- */}
        <main className="main-content">
          {view === "projects" && (
            <YourProjects user={user} onOpenProject={openProject} />
          )}
          {view === "new-project" && (
            <NewProject
              user={user}
              onProjectCreated={(proj) => openProject(proj)}
            />
          )}
          {view === "project-detail" && activeProject && (
            <ProjectDetail
              project={activeProject}
              onBack={() => setView("projects")}
            />
          )}
        </main>
      </div>
    </div>
  );
}

/* ================================================================== */
/*  VIEW: YOUR PROJECTS                                                 */
/* ================================================================== */
function YourProjects({ user, onOpenProject }) {
  const [projects, setProjects] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [search, setSearch] = useState("");

  const load = async () => {
    setLoading(true);
    setError("");
    try {
      const res = await fetch(`${API_URL}/api/repositories`, { credentials: "include" });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        throw new Error(d.detail || "Failed to load projects.");
      }
      const data = await res.json();
      setProjects(data.repositories || []);
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { load(); }, []);

  const filtered = projects.filter((p) => {
    const q = search.toLowerCase();
    return (
      p.name?.toLowerCase().includes(q) ||
      p.full_name?.toLowerCase().includes(q) ||
      p.description?.toLowerCase().includes(q)
    );
  });

  return (
    <>
      <div className="page-header">
        <div>
          <div className="page-title">Your Projects</div>
          <div className="page-subtitle">
            Repositories connected to PatchProof — click any to view details.
          </div>
        </div>
        <button className="btn btn-ghost btn-sm" onClick={load} disabled={loading}>
          <RefreshCw size={14} className={loading ? "spin" : ""} />
          Refresh
        </button>
      </div>

      {error && (
        <div className="alert alert-error" style={{ marginBottom: 20 }}>
          <AlertCircle size={15} />
          {error}
        </div>
      )}

      {/* Search */}
      {!loading && projects.length > 0 && (
        <div className="search-wrap" style={{ marginBottom: 16 }}>
          <Search size={15} />
          <input
            placeholder="Search your projects…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
      )}

      {loading ? (
        <div className="state-center">
          <RefreshCw className="spin" size={26} style={{ color: "var(--brand-light)" }} />
          <p style={{ fontSize: 13 }}>Loading your projects…</p>
        </div>
      ) : projects.length === 0 ? (
        <div className="state-center">
          <div className="state-icon"><FolderGit2 size={24} /></div>
          <div className="state-title">No projects yet</div>
          <div className="state-desc">
            Install PatchProof on your GitHub account and grant it access to at
            least one repository. Then click <strong>New Project</strong> to get started.
          </div>
        </div>
      ) : filtered.length === 0 ? (
        <div className="state-center">
          <div className="state-icon"><Search size={22} /></div>
          <div className="state-desc">No projects match "{search}".</div>
        </div>
      ) : (
        <div className="repo-grid">
          {filtered.map((p) => (
            <div
              key={p.id}
              className="repo-card"
              onClick={() => onOpenProject(p)}
            >
              <div className="repo-icon-wrap">
                <FolderGit2 size={20} />
              </div>

              <div className="repo-info">
                <div className="repo-name">{p.full_name || p.name}</div>
                <div className="repo-desc">
                  {p.description || "No description provided."}
                </div>
                <div className="repo-meta">
                  <span className="repo-meta-item">
                    {p.private ? <Lock size={11} /> : <Globe size={11} />}
                    {p.private ? "Private" : "Public"}
                  </span>
                  {p.language && (
                    <span className="repo-meta-item">
                      <Code2 size={11} />
                      {p.language}
                    </span>
                  )}
                  {p.default_branch && (
                    <span className="repo-meta-item">
                      <GitBranch size={11} />
                      {p.default_branch}
                    </span>
                  )}
                </div>
              </div>

              <div style={{ display: "flex", alignItems: "center", gap: 8, flexShrink: 0 }}>
                <span className="badge badge-green">
                  <Activity size={9} />
                  Active
                </span>
                <ExternalLink size={15} style={{ color: "var(--text-muted)" }} />
              </div>
            </div>
          ))}
        </div>
      )}

      {!loading && (
        <div className="security-note" style={{ marginTop: 28 }}>
          <ShieldCheck size={14} />
          Repository access is managed by your GitHub App installation.
        </div>
      )}
    </>
  );
}

/* ================================================================== */
/*  VIEW: NEW PROJECT (repo selector + clone wizard)                    */
/* ================================================================== */
function NewProject({ onProjectCreated }) {
  const [step, setStep] = useState(1); // 1 = pick repo, 2 = confirm & clone
  const [repos, setRepos] = useState([]);
  const [selected, setSelected] = useState(null);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [cloning, setCloning] = useState(false);
  const [error, setError] = useState("");

  const load = async () => {
    setLoading(true);
    setError("");
    try {
      const res = await fetch(`${API_URL}/api/repositories`, { credentials: "include" });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        throw new Error(d.detail || "Could not load repositories.");
      }
      const data = await res.json();
      setRepos(data.repositories || []);
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { load(); }, []);

  const filtered = repos.filter((r) => {
    const q = search.toLowerCase();
    return (
      r.name?.toLowerCase().includes(q) ||
      r.full_name?.toLowerCase().includes(q) ||
      r.description?.toLowerCase().includes(q)
    );
  });

  const handleClone = async () => {
    if (!selected) return;
    setCloning(true);
    setError("");
    try {
      const res = await fetch(
        `${API_URL}/api/repositories/${selected.id}/clone`,
        { method: "POST", credentials: "include", headers: { "Content-Type": "application/json" } }
      );
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Clone failed.");
      onProjectCreated({ ...selected, cloneInfo: data });
    } catch (e) {
      setError(e.message);
      setCloning(false);
    }
  };

  return (
    <>
      <div className="page-header">
        <div>
          <div className="page-title">New Project</div>
          <div className="page-subtitle">
            Connect a GitHub repository to PatchProof and build its knowledge base.
          </div>
        </div>
      </div>

      {/* Stepper */}
      <div className="stepper">
        {[
          { n: 1, label: "Select repository" },
          { n: 2, label: "Confirm & clone" },
        ].map((s, i, arr) => (
          <>
            <div
              key={s.n}
              className={`step ${step === s.n ? "active" : step > s.n ? "done" : ""}`}
            >
              <div className="step-num">
                {step > s.n ? <CheckCircle2 size={13} /> : s.n}
              </div>
              {s.label}
            </div>
            {i < arr.length - 1 && <div className="step-line" />}
          </>
        ))}
      </div>

      {error && (
        <div className="alert alert-error" style={{ marginBottom: 16 }}>
          <AlertCircle size={15} />
          {error}
        </div>
      )}

      {/* ---- STEP 1: pick repo ---- */}
      {step === 1 && (
        <div className="card">
          <div className="card-header">
            <span className="card-title">
              <GithubIcon size={15} />
              &nbsp; Available Repositories
            </span>
            <button className="btn btn-ghost btn-sm" onClick={load} disabled={loading}>
              <RefreshCw size={13} className={loading ? "spin" : ""} />
              Refresh
            </button>
          </div>

          <div className="card-body" style={{ padding: "16px 20px" }}>
            {!loading && repos.length > 0 && (
              <div className="search-wrap" style={{ marginBottom: 14 }}>
                <Search size={14} />
                <input
                  placeholder="Search repositories…"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                />
              </div>
            )}

            {loading ? (
              <div className="state-center">
                <RefreshCw className="spin" size={24} style={{ color: "var(--brand-light)" }} />
                <p style={{ fontSize: 13 }}>Loading available repositories…</p>
              </div>
            ) : repos.length === 0 ? (
              <div className="state-center">
                <div className="state-icon"><FolderGit2 size={22} /></div>
                <div className="state-title">No repositories found</div>
                <div className="state-desc">
                  Install PatchProof on your GitHub account and grant it
                  access to at least one repository.
                </div>
              </div>
            ) : (
              <div className="repo-grid">
                {filtered.map((r) => (
                  <div
                    key={r.id}
                    className={`repo-card ${selected?.id === r.id ? "selected" : ""}`}
                    onClick={() => setSelected(r)}
                  >
                    <div className="repo-icon-wrap">
                      <FolderGit2 size={18} />
                    </div>

                    <div className="repo-info">
                      <div className="repo-name">{r.full_name || r.name}</div>
                      <div className="repo-desc">
                        {r.description || "No description."}
                      </div>
                      <div className="repo-meta">
                        <span className="repo-meta-item">
                          {r.private ? <Lock size={10} /> : <Globe size={10} />}
                          {r.private ? "Private" : "Public"}
                        </span>
                        {r.language && (
                          <span className="repo-meta-item">
                            <Code2 size={10} />
                            {r.language}
                          </span>
                        )}
                        {r.default_branch && (
                          <span className="repo-meta-item">
                            <GitBranch size={10} />
                            {r.default_branch}
                          </span>
                        )}
                      </div>
                    </div>

                    <div className="repo-select-indicator">
                      {selected?.id === r.id ? (
                        <CheckCircle2 size={20} />
                      ) : (
                        <div className="radio-circle" />
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="card-footer">
            <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
              {selected
                ? `Selected: ${selected.full_name || selected.name}`
                : "Select a repository to continue."}
            </span>
            <button
              className="btn btn-indigo"
              disabled={!selected}
              onClick={() => setStep(2)}
            >
              Continue →
            </button>
          </div>
        </div>
      )}

      {/* ---- STEP 2: confirm & clone ---- */}
      {step === 2 && selected && (
        <div className="card">
          <div className="card-header">
            <span className="card-title">Confirm Repository</span>
            <button
              className="btn btn-ghost btn-sm"
              onClick={() => { setStep(1); setError(""); }}
            >
              <ChevronLeft size={14} />
              Back
            </button>
          </div>

          <div className="card-body">
            <div
              style={{
                display: "flex",
                alignItems: "flex-start",
                gap: 16,
                padding: "16px 0",
                borderBottom: "1px solid var(--border)",
                marginBottom: 20,
              }}
            >
              <div className="repo-icon-wrap" style={{ width: 48, height: 48, borderRadius: 12 }}>
                <FolderGit2 size={22} />
              </div>
              <div>
                <div style={{ fontSize: 16, fontWeight: 700, color: "var(--text-primary)" }}>
                  {selected.full_name || selected.name}
                </div>
                <div style={{ fontSize: 13, color: "var(--text-secondary)", marginTop: 4 }}>
                  {selected.description || "No description."}
                </div>
                <div className="repo-meta" style={{ marginTop: 10 }}>
                  <span className="repo-meta-item">
                    {selected.private ? <Lock size={11} /> : <Globe size={11} />}
                    {selected.private ? "Private" : "Public"}
                  </span>
                  {selected.language && (
                    <span className="repo-meta-item">
                      <Code2 size={11} />
                      {selected.language}
                    </span>
                  )}
                  {selected.default_branch && (
                    <span className="repo-meta-item">
                      <GitBranch size={11} />
                      {selected.default_branch}
                    </span>
                  )}
                </div>
              </div>
            </div>

            <div
              className="alert alert-info"
              style={{ marginBottom: 20, fontSize: 13 }}
            >
              <Database size={14} />
              <span>
                PatchProof will clone this repository into a secure workspace and
                index its AST, call graphs, and test suite to build the knowledge
                base. This may take a minute.
              </span>
            </div>

            <div className="info-grid">
              {[
                { label: "Repository", value: selected.full_name || selected.name },
                { label: "Visibility", value: selected.private ? "Private" : "Public" },
                { label: "Default branch", value: selected.default_branch || "main" },
                { label: "Language", value: selected.language || "—" },
              ].map(({ label, value }) => (
                <div className="info-tile" key={label}>
                  <div className="info-tile-label">{label}</div>
                  <div className="info-tile-value">{value}</div>
                </div>
              ))}
            </div>
          </div>

          <div className="card-footer">
            <div className="security-note" style={{ margin: 0 }}>
              <ShieldCheck size={13} />
              Cloned using a temporary GitHub App token. No credentials are stored.
            </div>
            <button
              className="btn btn-indigo"
              disabled={cloning}
              onClick={handleClone}
            >
              {cloning ? (
                <>
                  <RefreshCw className="spin" size={14} />
                  Cloning…
                </>
              ) : (
                <>
                  <Database size={14} />
                  Clone & Index Repository
                </>
              )}
            </button>
          </div>
        </div>
      )}
    </>
  );
}

/* ================================================================== */
/*  VIEW: PROJECT DETAIL                                                */
/* ================================================================== */
function ProjectDetail({ project, onBack }) {
  /* Simulated knowledge-base and PR data — replace with real API calls */
  const kbVersion = project.cloneInfo?.commit_sha || "No index yet";
  const kbShort = kbVersion.length > 10 ? kbVersion.slice(0, 10) : kbVersion;

  /* Mock stats — in production these come from your backend */
  const kbStats = {
    files: 142,
    symbols: 1_840,
    callEdges: 7_312,
    testCases: 93,
  };

  const mockPRs = [
    { id: 1, num: 42, title: "feat: add OAuth2 token refresh", status: "passed", branch: "feature/auth-refresh", date: "2h ago" },
    { id: 2, num: 41, title: "fix: SQL injection in search query", status: "failed", branch: "fix/search-sqli", date: "5h ago" },
    { id: 3, num: 40, title: "chore: update dependencies", status: "passed", branch: "chore/deps", date: "1d ago" },
    { id: 4, num: 39, title: "refactor: split auth service", status: "pending", branch: "refactor/auth-svc", date: "2d ago" },
  ];

  const statusBadge = (s) => {
    if (s === "passed") return <span className="badge badge-green"><CheckCircle2 size={9} /> Passed</span>;
    if (s === "failed") return <span className="badge" style={{ color: "var(--error)", background: "var(--error-bg)", borderColor: "var(--error-border)" }}><AlertCircle size={9} /> Failed</span>;
    return <span className="badge badge-gray"><Clock size={9} /> Pending</span>;
  };

  return (
    <div className="project-detail">
      {/* Back + header */}
      <div>
        <button className="btn btn-ghost btn-sm" onClick={onBack} style={{ marginBottom: 16 }}>
          <ChevronLeft size={14} />
          Back to Projects
        </button>

        <div className="detail-header">
          <div className="detail-icon">
            <FolderGit2 size={24} />
          </div>
          <div>
            <div className="detail-title">{project.full_name || project.name}</div>
            <div className="detail-sub">
              {project.description || "No description provided."}
            </div>
            <div className="repo-meta" style={{ marginTop: 10 }}>
              {project.private ? (
                <span className="repo-meta-item"><Lock size={11} /> Private</span>
              ) : (
                <span className="repo-meta-item"><Globe size={11} /> Public</span>
              )}
              {project.language && (
                <span className="repo-meta-item"><Code2 size={11} /> {project.language}</span>
              )}
              {project.default_branch && (
                <span className="repo-meta-item"><GitBranch size={11} /> {project.default_branch}</span>
              )}
              <a
                href={project.html_url}
                target="_blank"
                rel="noreferrer"
                className="repo-meta-item"
                style={{ color: "var(--brand-light)", textDecoration: "none" }}
              >
                <ExternalLink size={11} /> View on GitHub
              </a>
            </div>
          </div>
        </div>
      </div>

      {/* ---- Repository Knowledge Base ---- */}
      <div className="card">
        <div className="card-header">
          <span className="card-title" style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <Database size={15} style={{ color: "var(--brand-light)" }} />
            Repository Knowledge Base
          </span>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <span className="badge badge-green">
              <CheckCircle2 size={9} />
              Indexed
            </span>
            <button className="btn btn-outline-indigo btn-sm">
              <RefreshCw size={12} />
              Re-index
            </button>
          </div>
        </div>

        <div className="card-body">
          <div className="kb-row" style={{ marginBottom: 20 }}>
            {[
              { num: kbStats.files, label: "Files indexed", Icon: FileCode2 },
              { num: kbStats.symbols.toLocaleString(), label: "Symbols", Icon: Tag },
              { num: kbStats.callEdges.toLocaleString(), label: "Call edges", Icon: Activity },
              { num: kbStats.testCases, label: "Test cases", Icon: BarChart3 },
            ].map(({ num, label, Icon }) => (
              <div className="kb-stat" key={label}>
                <div style={{ color: "var(--brand-light)", marginBottom: 6 }}>
                  <Icon size={18} />
                </div>
                <div className="kb-stat-num">{num}</div>
                <div className="kb-stat-label">{label}</div>
              </div>
            ))}
          </div>

          <div className="info-grid">
            <div className="info-tile">
              <div className="info-tile-label">Current KB Version</div>
              <div className="info-tile-value mono">{kbShort || "—"}</div>
            </div>
            <div className="info-tile">
              <div className="info-tile-label">Indexed At</div>
              <div className="info-tile-value">
                {project.cloneInfo ? "Just now" : "—"}
              </div>
            </div>
            <div className="info-tile">
              <div className="info-tile-label">Default Branch</div>
              <div className="info-tile-value">{project.default_branch || "main"}</div>
            </div>
            <div className="info-tile">
              <div className="info-tile-label">Installation ID</div>
              <div className="info-tile-value mono">
                {project.installation_id || "—"}
              </div>
            </div>
          </div>
        </div>
      </div>

      {/* ---- Pull Requests ---- */}
      <div className="card">
        <div className="card-header">
          <span className="card-title" style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <GitPullRequest size={15} style={{ color: "var(--brand-light)" }} />
            Pull Requests
          </span>
          <span className="badge badge-indigo">{mockPRs.length} recent</span>
        </div>

        <div style={{ overflowX: "auto" }}>
          <table className="pr-table">
            <thead>
              <tr>
                <th>#</th>
                <th>Title</th>
                <th>Branch</th>
                <th>Status</th>
                <th>Time</th>
              </tr>
            </thead>
            <tbody>
              {mockPRs.map((pr) => (
                <tr key={pr.id}>
                  <td className="pr-num">#{pr.num}</td>
                  <td>
                    <span className="pr-link">{pr.title}</span>
                  </td>
                  <td>
                    <span className="repo-meta-item">
                      <GitBranch size={11} />
                      <span style={{ fontFamily: "ui-monospace, monospace", fontSize: 11 }}>
                        {pr.branch}
                      </span>
                    </span>
                  </td>
                  <td>{statusBadge(pr.status)}</td>
                  <td>
                    <span className="repo-meta-item">
                      <Clock size={11} />
                      {pr.date}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <div className="card-footer">
          <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
            Showing last 4 pull requests
          </span>
          <button className="btn btn-ghost btn-sm">
            View all →
          </button>
        </div>
      </div>
    </div>
  );
}

/* ================================================================== */
/*  ROOT ROUTER                                                         */
/* ================================================================== */
function App() {
  const path = window.location.pathname;
  if (path === "/dashboard") return <Dashboard />;
  return <LandingPage />;
}

export default App;
