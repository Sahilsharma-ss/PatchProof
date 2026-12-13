"""
Where a review's time goes besides the model (docs/34). No API call is made.

    # 1. replay a recorded tool sequence with a scripted model on a LOCAL database copy, counting database round trips
    #    (statements, plus transaction begin/commit/rollback and pool pings) and time per step of the loop:
    DATABASE_URL=postgresql+psycopg://...@localhost/patchproof_eval_real DB_SSLMODE=disable \
        python -m scripts.measure_review_overhead replay --github-repo-id 123 --pr 4 --script turns.json [--version logic-v3]
    # 2. measure the round-trip time of a database (read-only: SELECT 1), e.g. the live one:
    python -m scripts.measure_review_overhead rtt --samples 30

Multiplying the replay's round trips per step by the live database's round-trip time estimates the per-turn overhead a review
pays on that database; the timing recorded with every run (agent result "timing") then confirms it on a real review.
"""
from __future__ import annotations

import argparse
import contextvars
import json
import statistics
import sys
import time
from collections import defaultdict
from contextlib import contextmanager

_step = contextvars.ContextVar("step", default="orchestrator")


def _labelled(obj, attr: str, label: str):
    fn = getattr(obj, attr)

    def wrapper(*a, **k):
        token = _step.set(label)
        try:
            return fn(*a, **k)
        finally:
            _step.reset(token)
    setattr(obj, attr, wrapper)


def rtt(samples: int) -> int:
    import database.connection as conn
    from sqlalchemy import text
    times = []
    with conn.engine.connect() as c:
        c.execute(text("SET TRANSACTION READ ONLY"))
        for _ in range(samples):
            t = time.perf_counter()
            c.execute(text("SELECT 1"))
            times.append((time.perf_counter() - t) * 1000)
        c.rollback()
    print(json.dumps({"samples": samples, "median_ms": round(statistics.median(times), 1),
                      "p90_ms": round(sorted(times)[int(0.9 * (samples - 1))], 1), "min_ms": round(min(times), 1)}))
    return 0


def replay(args) -> int:
    import os

    url = os.environ.get("DATABASE_URL", "")
    if "@localhost" not in url and "@127.0.0.1" not in url:
        raise SystemExit("replay persists a review: DATABASE_URL must be a local database copy")
    from sqlalchemy import event, select

    import database.connection as conn
    from app.agents.context import pinned as pinned_mod
    from app.agents.logic import LogicAgent
    from app.agents.logic.tools import ToolBox
    from app.agents.orchestration.review import ReviewOrchestrator
    from app.agents.usage import ledger, store
    from app.agents.usage.store import ReviewStore
    from app.retrieval import system_access
    from database.models.repository import Repository
    from scripts.run_review import _scripted

    counts: dict[str, int] = defaultdict(int)
    ms: dict[str, float] = defaultdict(float)

    def on_exec(*_a, **_k):
        counts[_step.get()] += 1
    event.listen(conn.engine, "before_cursor_execute", on_exec)
    for ev in ("begin", "commit", "rollback"):
        event.listen(conn.engine, ev, on_exec)
    event.listen(conn.engine, "engine_connect", on_exec)       # pool_pre_ping runs on checkout

    _labelled(ledger.DbBudget, "reserve_llm", "llm_reserve")
    _labelled(ledger.DbBudget, "reserve_tool_calls", "tool_reserve")
    _labelled(store.DbRecorder, "on_llm_call", "llm_record")
    _labelled(store.DbRecorder, "on_tool_trace", "tool_trace_record")
    orig_read = pinned_mod.PinnedPr.read

    @contextmanager
    def timed_read(self):                                       # opening the pinned read (pin proof); the body keeps its label
        token = _step.set("pinned_read_open")
        try:
            with orig_read(self) as view:
                _step.reset(token)
                token = None
                yield view
        finally:
            if token is not None:
                _step.reset(token)
    pinned_mod.PinnedPr.read = timed_read
    _labelled(ToolBox, "run_turn", "tools")

    with conn.SessionLocal() as db:
        repo = db.execute(select(Repository).where(Repository.github_repo_id == args.github_repo_id)).scalar_one()
        access = system_access(db, repo.repo_id, reason="overhead measurement (scripted model, no API call)")
        db.rollback()
    provider = _scripted(args.script)
    t = time.perf_counter()
    res = ReviewOrchestrator(provider=provider, store=ReviewStore(conn.SessionLocal), session_factory=conn.SessionLocal).run(
        access, args.pr, [LogicAgent(version=args.version)], trigger="TEST")
    total = (time.perf_counter() - t) * 1000
    o = next(iter(res.outcomes.values()))
    turns = (o.result or {}).get("investigation", {}).get("turns")
    print(json.dumps({"status": o.status.value, "turns": turns, "total_ms": round(total), "round_trips_by_step": dict(counts),
                      "round_trips_total": sum(counts.values()), "timing": (o.result or {}).get("timing")}, indent=1))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("replay")
    r.add_argument("--github-repo-id", type=int, required=True)
    r.add_argument("--pr", type=int, required=True)
    r.add_argument("--script", required=True)
    r.add_argument("--version", default=None)
    q = sub.add_parser("rtt")
    q.add_argument("--samples", type=int, default=30)
    args = ap.parse_args(argv)
    return rtt(args.samples) if args.cmd == "rtt" else replay(args)


if __name__ == "__main__":
    sys.exit(main())
