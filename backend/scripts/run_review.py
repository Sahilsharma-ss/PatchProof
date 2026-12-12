"""
Run a review of one pull request from the command line, against the database named by DATABASE_URL.

    python -m scripts.run_review --github-repo-id 123456 --pr 3 [--no-persist] [--print-context]

L1 has no agents yet, so this builds and prints the shared initial context only (what every agent will receive) and makes no
LLM call. With persistence (the default) it records a review row with trigger CLI; that needs migration 0015 on the database,
otherwise use --no-persist (read-only: nothing is written). Repositories are selected by GitHub id, never by name (names are
not unique in the table).
"""
from __future__ import annotations

import argparse
import json
import sys

from sqlalchemy import select


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--github-repo-id", type=int, required=True)
    ap.add_argument("--pr", type=int, required=True)
    ap.add_argument("--no-persist", action="store_true", help="write nothing (read-only run)")
    ap.add_argument("--print-context", action="store_true", help="print the rendered initial context")
    args = ap.parse_args(argv)

    import database.connection as conn
    from app.agents.orchestration import ReviewOrchestrator
    from app.agents.usage.store import ReviewStore, tables_available
    from app.retrieval import system_access
    from database.models.repository import Repository

    with conn.SessionLocal() as db:
        repo = db.execute(select(Repository).where(Repository.github_repo_id == args.github_repo_id)).scalar_one_or_none()
        if repo is None:
            print(f"No repository with GitHub id {args.github_repo_id}.", file=sys.stderr)
            return 2
        access = system_access(db, repo.repo_id, reason=f"cli review of PR #{args.pr}")
        can_persist = tables_available(db)
        db.rollback()

    if not args.no_persist and not can_persist:
        print("This database has no agent usage tables (migration 0015). Re-run with --no-persist.", file=sys.stderr)
        return 2

    store = None if args.no_persist else ReviewStore(conn.SessionLocal)
    result = ReviewOrchestrator(store=store, session_factory=conn.SessionLocal).run(access, args.pr, (), trigger="CLI")

    print(f"review {result.review_id} ({'persisted' if result.persisted else 'not persisted'}): {result.status.value}"
          f"{' / ' + result.reason if result.reason else ''}")
    if result.error:
        print("error:", result.error)
    if result.context is not None:
        print(json.dumps(result.context.stats(), indent=2, default=str))
        if args.print_context:
            print("\n" + result.context.text)
    return 0 if result.status.value == "COMPLETED" else 1


if __name__ == "__main__":
    sys.exit(main())
