<div align="center">

# 🛡️ PatchProof

### Verified pull-request review: understand the change, then prove it.

[![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/API-FastAPI-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![PostgreSQL](https://img.shields.io/badge/DB-PostgreSQL-4169E1?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![React](https://img.shields.io/badge/UI-React%2019-61DAFB?logo=react&logoColor=black)](https://react.dev/)
[![Status](https://img.shields.io/badge/status-foundation%20built%20%7C%20agents%20planned-orange)](#-status-at-a-glance)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)

</div>

---

## 📌 Overview

Most AI review tools post suggestions that nobody has checked. **PatchProof's goal** is to review a GitHub pull request, generate candidate tests and patches, **run them in an isolated sandbox**, compare against the base commit to catch regressions, and report only evidence-backed findings.

To do that reliably, an agent first needs an accurate, always-fresh picture of the repository: *what calls what, what a change can break, and what tests cover it*. **That foundation, the Repository Knowledge Base (RKB), is what is built and working today.** The agent, sandbox and PR-comment layers sit on top of it and are still ahead of us.

> **Read this first:** this README describes what the code does *now*. Earlier versions listed SQLite, Streamlit, LangGraph and OpenAI. None of those are in the code. See [Status at a glance](#-status-at-a-glance) for the honest split between built and planned.

---

## 🚦 Status at a glance

| Layer | What it does | State |
|---|---|---|
| **1. GitHub integration** | GitHub App, OAuth login, signed webhooks | ✅ Built |
| **2. Indexing & orchestration** | Durable job queue, worker, incremental indexing, PR overlays | ✅ Built |
| **3. Repository Knowledge Base** | Parse → symbols, imports, calls → resolve references → graph | ✅ Built |
| **4. Retrieval & impact analysis** | Authorised read API, "what does this PR affect?" | ✅ Built |
| **5. Web dashboard** | Repos, scans, files, symbols, call graph, PR view | ✅ Built |
| **6. Review agents** | Security / logic / test agents (LLM-driven) | 🟡 Planned |
| **7. Test & patch generation** | Candidate tests and fixes from agent findings | 🟡 Planned |
| **8. Docker sandbox** | Isolated execution, base-vs-PR regression comparison | 🟡 Planned |
| **9. Self-repair loop** | Retry failing patches (bounded) | 🟡 Planned |
| **10. PR review comment** | Post the verified report back to GitHub | 🟡 Planned |

---

## 🏛️ Architecture (as built)

```mermaid
flowchart LR
    GH["GitHub<br/>(App + Webhooks)"] -->|"signed webhook"| API
    UI["React Dashboard"] -->|"session cookie"| API

    subgraph Backend
        API["FastAPI API<br/>(enqueue only, HTTP 202)"]
        Q[("PostgreSQL<br/>job queue + RKB")]
        W["Indexing Worker<br/>(separate process)"]
        API -->|"enqueue job"| Q
        W -->|"claim · lease · heartbeat"| Q
    end

    W -->|"clone / fetch"| WS["Git workspace"]
    WS --> P["Parse<br/>(tree-sitter / ast)"]
    P --> R["Resolve references"]
    R -->|"atomic publish"| Q
    Q -->|"read-only retrieval"| API

    classDef built fill:#e8f5e9,stroke:#2e7d32,color:#1b5e20;
    class GH,UI,API,Q,W,WS,P,R built;
```

The API never does heavy work. It validates, authorises and **enqueues**; a separate worker process does the indexing. That is why a stuck scan almost always means *the worker isn't running*, not that the API is broken.

### The indexing pipeline

```mermaid
flowchart LR
    A["Webhook / manual scan"] --> B["Enqueue job<br/>(lane: MAIN or PR:n)"]
    B --> C["Worker claims<br/>(SKIP LOCKED + lease)"]
    C --> D["Clone / fetch<br/>+ snapshot"]
    D --> E["Diff → plan<br/>(changed files only)"]
    E --> F["Parse files<br/>(per-file budget)"]
    F --> G["Resolve<br/>calls / imports"]
    G --> H["Publish atomically<br/>(fence-checked)"]
```

### The future review pipeline (planned)

```mermaid
flowchart LR
    RKB["Repository Knowledge Base<br/>(built)"] --> CTX["Context retrieval<br/>(built)"]
    CTX --> AG["Security · Logic · Test agents"]
    AG --> GEN["Test & patch generation"]
    GEN --> SB["Docker sandbox"]
    SB --> CMP{"Base vs PR<br/>results"}
    CMP -->|"fail, ≤ 3 retries"| AG
    CMP -->|"pass / max retries"| REP["Report"] --> PRC["GitHub PR comment"]

    classDef built fill:#e8f5e9,stroke:#2e7d32,color:#1b5e20;
    classDef planned fill:#fff8e1,stroke:#f9a825,color:#6d4c00,stroke-dasharray: 5 3;
    class RKB,CTX built;
    class AG,GEN,SB,CMP,REP,PRC planned;
```

---

## ⚙️ Key concepts (what is actually implemented)

### 1. Durable job queue (orchestration)
Indexing runs as jobs stored in PostgreSQL, not in memory, so a crash loses nothing.
- **Claiming:** `FOR UPDATE SKIP LOCKED`, so workers never take the same job.
- **Lease + heartbeat:** a 60 s lease renewed every 20 s; a **reaper** requeues jobs whose lease expired.
- **Fencing:** a counter stops a stale worker from publishing after it lost its lease.
- **Retries:** exponential backoff, up to 5 attempts.
- **Lanes:** one running job per lane (`MAIN` or `PR:<n>`); duplicate requests are coalesced.
- **Job kinds:** `INCREMENTAL`, `FULL`, `PR_OVERLAY`, `RECONCILE_REPO`, `RECONCILE_INSTALLATION`; the worker also reconciles hourly.

### 2. Incremental indexing
A push re-indexes only changed files. The test suite includes differential tests asserting that *incremental result = full re-index result*.

### 3. Parsing with isolation
Languages: Python (`ast`), Java, JavaScript, TypeScript, HTML, CSS (tree-sitter), SQL (sqlglot). Each file can be parsed in its own OS process with a time budget so one bad file cannot hang a scan.

### 4. Reference resolution
Every call and import is classified as `EXACT`, `INFERRED`, `AMBIGUOUS`, `EXTERNAL`, `UNRESOLVED` or `PENDING`. Saying "unknown" is deliberate: a wrong edge in the graph is worse than a missing one.

### 5. PR overlays and impact analysis
A PR is stored as a *layer on top of* the main snapshot, not a copy. Impact analysis walks the call graph from changed symbols to find affected callers and tests.

### 6. Security model
- HMAC-verified webhooks (fail-closed)
- DB-backed sessions (HttpOnly, SameSite=Lax cookie; only a token hash is stored)
- Single-use OAuth state; repository-scoped installation tokens
- Repository isolation enforced by composite foreign keys
- Retrieval runs in read-only, repeatable-read transactions

---

## 💻 Tech stack (actual)

| Area | Technology |
|---|---|
| Language / runtime | Python 3.13 |
| API | FastAPI + Uvicorn |
| Database | PostgreSQL (Supabase) via psycopg 3, SQLAlchemy 2, Alembic (14 migrations) |
| Parsing | tree-sitter, Python `ast`, sqlglot |
| Auth / HTTP | PyJWT, httpx, GitHub App + OAuth |
| Frontend | React 19, Vite, React Router 7, TanStack Query, React Flow + dagre |
| Tests | pytest (backend), Vitest (frontend) |
| Dev tunnel | smee.io (webhook relay) |

**Not in the codebase yet:** LangGraph, any LLM client, Docker execution.

---

## 🚀 Getting started

### Prerequisites
Python 3.13, Node.js, a PostgreSQL database, and a GitHub App (setup steps in [docs/28](docs/28_GitHub_App_Webhook_Setup.md)).

### 1. Backend API
```bash
cd backend
python -m venv venv && venv\Scripts\activate      # Windows
pip install -r requirements.txt
alembic upgrade head
python -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

### 2. Indexing worker (separate terminal, required)
```bash
cd backend
venv\Scripts\activate
python -m app.indexing.worker
```
> Without the worker, scans stay **QUEUED** forever. This is the most common "stuck at cloning" cause.

### 3. Webhook relay (local development)
```bash
npx smee-client --url <your-smee-channel-url> --target http://127.0.0.1:8000/api/webhooks/github
```

### 4. Frontend
```bash
cd frontend
npm install
npm run dev
```

### Windows note
Per-file parser isolation uses `select()` on pipes, which Windows does not support. On Windows set `PARSER_ISOLATION=off` in `.env`. Never commit `.env` or any secret.

### Tests
```bash
cd backend && pytest          # backend
cd frontend && npm test       # frontend
```

---

## 📊 Reported results

These are the team's own measurements, documented in `docs/` (09, 11, 16, 19, 24). They use same-author labels and small samples, so treat them as indicative rather than independently validated.

| Language | Precision of resolved calls | Recall |
|---|---|---|
| Python | 100 % | 94.0 % |
| JavaScript | 100 % | 93.5 % |
| Java | 84 of 94 correct, 0 wrong | 89.4 % |

About half of real-world calls remain `UNRESOLVED`, by design. Test suite: 1,460 backend tests and 78 frontend tests passing at last report.

---

## 🗺️ Roadmap: what is left

| # | Milestone | Why it matters | Done when |
|---|---|---|---|
| 1 | **LLM review agents** (security, logic, test) over retrieval context | The core "AI" value | Findings produced with file/line evidence |
| 2 | **Test & patch generation** | Turns findings into checkable claims | Generated tests compile and target the change |
| 3 | **Docker sandbox** with CPU/memory/time limits and no network | Execution is the differentiator and the main security risk | Untrusted code runs isolated; escape tests pass |
| 4 | **Baseline vs PR regression comparison** | Separates new failures from pre-existing ones | Same suite run on base and PR commit, diffed |
| 5 | **Bounded self-repair loop** (≤ 3 retries) | Fixes failing patches without runaway cost | Retry count and cost capped and logged |
| 6 | **Post PR review comment** via GitHub App | Delivers value to developers | Comment appears on a real PR |
| 7 | **Evaluation against baselines** | Shows it beats a plain LLM reviewer or linter | Metrics on an independent benchmark |
| 8 | **Performance**: profile the slow publish stage; stop publish locking the job row against heartbeats | Large repos take ~10 min and trigger heartbeat timeouts | Publish profiled; no heartbeat failures on a large repo |
| 9 | **Hygiene**: add `.env.example`, tidy `runit.txt` | Easier onboarding | New clone runs from the README alone |

---

## 📚 Documentation

Design and evidence live in [`docs/`](docs/):

| Topic | Docs |
|---|---|
| Architecture & roadmap | [01](docs/01_Architecture_Review_and_Roadmap.md), [02](docs/02_Database_Architecture.md) |
| Retrieval layer | [06](docs/06_Retrieval_Layer_Design.md) |
| Reference resolution (design / evaluation) | [08](docs/08_Reference_Resolution_Design.md), [09](docs/09_Python_Resolution_Evaluation.md), [11](docs/11_JavaScript_Resolution_Evaluation.md), [16](docs/16_Java_Resolution_Evaluation.md) |
| Incremental indexing | [23](docs/23_M2_Incremental_Indexing_Design.md), [24](docs/24_M2_S0_S4_Implementation_Report.md), [25](docs/25_M2_S5_S6_Report.md) |
| GitHub App & webhooks | [28](docs/28_GitHub_App_Webhook_Setup.md) |
| Backlog | [14](docs/14_Backlog.md) |

---

## 👥 Team

**Team ID:** `MP2026CSE83`
**Institution:** Graphic Era Deemed to be University, Dehradun, India
**Department:** Computer Science & Engineering

| Member | Roll no. |
|---|---|
| Sahil Sharma | GE-232023583 |
| Ashirwad Kumar | GE-232023737 |
| Priyanshu Bisht | GE-232023534 |

**Project guide:** Prof. (Dr.) Akansha Gupta, Department of Computer Science & Engineering

---

## 📄 License

Released under the GNU GPL v3. See [LICENSE](LICENSE).
