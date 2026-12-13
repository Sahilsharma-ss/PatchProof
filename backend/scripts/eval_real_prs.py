"""
Logic Agent evaluation on REAL pull requests (docs/34), complementing the synthetic corpus (scripts/eval_logic_agent.py).

    DATABASE_URL=postgresql+psycopg://...@localhost/patchproof_eval_real DB_SSLMODE=disable \
    REVIEW_FREE_TIER_REPOS=<github repo id> python -m scripts.eval_real_prs --github-repo-id <id> --prs 3 4 \
        --labels ~/path/labels.json --versions logic-v3 logic-v4 --repeats 2 --out ~/patchproof-evals/real [--trace]

Safety:
  * Run it against a LOCAL copy of the database (a restored backup): reviews are persisted there (so the usage limits apply
    exactly as in production), never in the live database. It refuses a database URL that is not on localhost.
  * A free provider tier (Gemini GEMINI_BILLING=free) is used only when the review-job gate allows it for that pull request
    (jobs.free_tier_refusal: opted in through REVIEW_FREE_TIER_REPOS, stored visibility public, and GitHub says now that the
    repository is public). Otherwise the run is refused; a paid provider needs --allow-paid.
  * Labels (the known bugs) are read from a file outside the repository, so answer keys are never committed:

        {"repository": "<owner/name>", "github_repo_id": 123, "slack": 1,
         "prs": {"4": {"kind": "bug", "labels": [{"id": "B1", "path": "src/x.js", "spans": [[15, 21], [56, 56]],
                                                  "cross_file": true, "summary": "..."}]},
                 "3": {"kind": "clean", "labels": []}}}

A finding matches a label when it is in the label's file and its line range overlaps one of the label's spans within `slack`
lines. That is a location match only: whether the finding names the right CAUSE is checked by reading the findings (the result
file keeps each finding's title and explanation for that).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def _match(f: dict, label: dict, slack: int) -> bool:
    if f.get("path") != label["path"]:
        return False
    s = int(f.get("start_line") or 0)
    e = max(int(f.get("end_line") or s), s)
    return any(s <= b + slack and a <= e + slack for a, b in label["spans"])


def score(findings: list[dict], pr: dict, slack: int) -> dict:
    reported = [f for f in findings if f.get("status") == "SUSPECTED"]
    labels = pr.get("labels") or []
    tp = [f for f in reported if any(_match(f, lab, slack) for lab in labels)]
    found = [lab["id"] for lab in labels if any(_match(f, lab, slack) for f in reported)]
    return {"reported": len(reported), "true_positive_findings": len(tp), "false_positives": len(reported) - len(tp),
            "labels": len(labels), "labels_found": found,
            "cross_file_labels": [lab["id"] for lab in labels if lab.get("cross_file")],
            "findings": [{k: f.get(k) for k in ("path", "start_line", "end_line", "category", "severity", "title", "explanation")}
                         | {"matches": [lab["id"] for lab in labels if _match(f, lab, slack)]} for f in reported]}


def summarize(runs: list[dict]) -> dict:
    out = {}
    for v in sorted({r["version"] for r in runs}):
        mine = [r for r in runs if r["version"] == v and r["status"] == "COMPLETED"]
        n = len(mine)
        rep = sum(r["reported"] for r in mine)
        tp = sum(r["true_positive_findings"] for r in mine)
        lab = sum(r["labels"] for r in mine)
        found = sum(len(r["labels_found"]) for r in mine)
        xl = sum(len(r["cross_file_labels"]) for r in mine)
        xf = sum(len(set(r["labels_found"]) & set(r["cross_file_labels"])) for r in mine)
        p = tp / rep if rep else None
        rc = found / lab if lab else None
        f1 = (2 * p * rc / (p + rc) if p is not None and rc is not None and p + rc else (0.0 if p is not None and rc is not None else None))

        def mean(k):
            vals = [r[k] for r in mine if r.get(k) is not None]
            return round(sum(vals) / len(vals), 1) if vals else None
        out[v] = {"runs": n, "incomplete": sum(1 for r in runs if r["version"] == v and r["status"] != "COMPLETED"),
                  "precision": p, "recall": rc, "f1": f1, "cross_file_recall": xf / xl if xl else None,
                  "false_positives": sum(r["false_positives"] for r in mine),
                  "tokens": mean("tokens"), "input_tokens": mean("input_tokens"), "output_tokens": mean("output_tokens"),
                  "llm_calls": mean("llm_calls"), "tool_calls": mean("tool_calls"), "wall_ms": mean("wall_ms"),
                  "llm_latency_ms": mean("llm_latency_ms")}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--github-repo-id", type=int, required=True)
    ap.add_argument("--prs", type=int, nargs="+", required=True)
    ap.add_argument("--labels", required=True, help="labels JSON (outside the repository)")
    ap.add_argument("--versions", nargs="+", default=["logic-v3", "logic-v4"])
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--allow-paid", action="store_true", help="allow a billed provider (never needed for a free-tier run)")
    ap.add_argument("--trace", action="store_true", help="also write the full transcripts (contain source; owner-only file)")
    ap.add_argument("--out", help="results directory outside git (default ~/patchproof-evals/real)")
    args = ap.parse_args(argv)

    url = os.environ.get("DATABASE_URL", "")
    if "@localhost" not in url and "@127.0.0.1" not in url:
        ap.error("DATABASE_URL must point at a local copy of the database (localhost); this script persists reviews")
    labels = json.loads(Path(args.labels).expanduser().read_text())
    if labels.get("github_repo_id") != args.github_repo_id:
        ap.error("the labels file is for another repository")
    slack = int(labels.get("slack", 1))

    from sqlalchemy import select

    import database.connection as conn
    from app.agents.llm.factory import create_provider
    from app.agents.llm.recording import RecordingProvider, refuse_inside, write_transcript
    from app.agents.logic import LogicAgent
    from app.agents.logic.profiles import get_profile
    from app.agents.orchestration.jobs import ReviewSettings, free_tier_configured, free_tier_refusal
    from app.agents.orchestration.review import ReviewOrchestrator
    from app.agents.usage.store import ReviewStore
    from app.retrieval import system_access
    from database.models.repository import Repository

    versions = [get_profile(v).version for v in args.versions]
    out_dir = Path(args.out).expanduser() if args.out else Path.home() / "patchproof-evals" / "real"
    problem = refuse_inside(out_dir / "x.json", [Path(__file__).resolve().parents[2]])
    if problem:
        ap.error(problem)
    out_dir.mkdir(parents=True, exist_ok=True)

    with conn.SessionLocal() as db:
        repo = db.execute(select(Repository).where(Repository.github_repo_id == args.github_repo_id)).scalar_one_or_none()
        if repo is None:
            ap.error(f"no repository with GitHub id {args.github_repo_id} in this database")
        repo_id = repo.repo_id
        db.rollback()

    free = free_tier_configured()
    if not free and not args.allow_paid:
        ap.error("the configured provider is billed; pass --allow-paid to use it")
    settings = ReviewSettings.from_env()
    for n in args.prs:
        if free:
            with conn.SessionLocal() as db:
                why = free_tier_refusal(db, repo_id, n, settings)
            if why:
                ap.error(f"free tier refused for PR #{n}: {why}")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    res_path = out_dir / f"{stamp}-real-results.json"
    runs, traces = [], ([] if args.trace else None)
    for k in range(1, args.repeats + 1):
        for n in args.prs:
            pr_labels = labels["prs"].get(str(n)) or {"kind": "unlabelled", "labels": []}
            for v in versions:                                 # versions interleaved, so drift in the API hits both alike
                with conn.SessionLocal() as db:
                    access = system_access(db, repo_id, reason=f"real-PR evaluation, PR #{n}")
                    db.rollback()
                provider = create_provider(allow_free_tier=free)
                if traces is not None:
                    provider = RecordingProvider(provider)
                started = time.monotonic()
                result = ReviewOrchestrator(provider=provider, store=ReviewStore(conn.SessionLocal),
                                            session_factory=conn.SessionLocal).run(access, n, [LogicAgent(version=v)],
                                                                                   trigger="TEST")
                wall = int((time.monotonic() - started) * 1000)
                o = next(iter(result.outcomes.values()), None)
                res = (o.result or {}) if o else {}
                u = result.usage
                row = {"pr": n, "kind": pr_labels.get("kind"), "version": v, "repeat": k,
                       "status": o.status.value if o else result.status.value, "reason": getattr(o, "reason", None),
                       "review_id": str(result.review_id), "tokens": u.input_tokens + u.output_tokens,
                       "input_tokens": u.input_tokens, "output_tokens": u.output_tokens, "llm_calls": u.llm_calls,
                       "tool_calls": u.tool_calls, "llm_latency_ms": u.llm_latency_ms, "wall_ms": wall,
                       "turns": (res.get("investigation") or {}).get("turns"),
                       "investigation": res.get("investigation"), "timing": res.get("timing"),
                       "coverage": {k2: (res.get("coverage") or {}).get(k2) for k2 in ("reviewed", "symbols_total")},
                       **score(res.get("validated_findings") or [], pr_labels, slack)}
                runs.append(row)
                if traces is not None:
                    traces.append({"pr": n, "version": v, "repeat": k, **provider.to_json()})
                print(f"PR #{n} {v} r{k}: {row['status']} found={row['labels_found']} fp={row['false_positives']} "
                      f"tokens={row['tokens']} calls={row['llm_calls']} tools={row['tool_calls']} wall={wall}ms", flush=True)
                res_path.write_text(json.dumps({"github_repo_id": args.github_repo_id, "slack": slack, "runs": runs,
                                                "summary": summarize(runs)}, indent=1, default=str))
    print(json.dumps(summarize(runs), indent=1, default=str))
    print("written:", res_path)
    if traces is not None:
        print("trace:", write_transcript(out_dir / f"{stamp}-real-trace.json", {"runs": traces}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
