"""
Run a review of one pull request from the command line, against the database named by DATABASE_URL.

    python -m scripts.run_review --github-repo-id 123456 --pr 3 [--no-persist] [--print-context]
    python -m scripts.run_review --github-repo-id 123456 --pr 3 --agent logic --script turns.json [--no-persist] [--trace]
        [--trace-file ~/patchproof-traces/pr3.json]

Without --agent it builds and prints the shared initial context only (what every agent will receive) and makes no LLM call.
With --agent the named agents run. Their model turns come from --script (a JSON list of scripted turns, no API call):

    [{"tool_calls": [["list_changed_symbols", {"offset": 0}]], "input_tokens": 3000, "output_tokens": 120},
     {"tool_calls": [["submit_review", {...}]]}]

A real (paid) provider is used only with --allow-paid instead of --script. With persistence (the default) it records a review row with trigger CLI; that needs migration 0015 on the database,
otherwise use --no-persist (read-only: nothing is written). --trace-file writes the full model transcript (it contains source
code) to a new local file outside any git work tree, mode 0600; it is never stored in the database. Repositories are selected by GitHub id, never by name (names are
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
    ap.add_argument("--agent", action="append", default=[], help="agent to run (repeatable), e.g. logic")
    ap.add_argument("--script", help="JSON file of scripted model turns (no API call)")
    ap.add_argument("--allow-paid", action="store_true", help="use the configured real provider (makes paid API calls)")
    ap.add_argument("--trace", action="store_true", help="print each agent's result and tool trace")
    ap.add_argument("--trace-file", help="write the full model transcript to this new local JSON file (outside git)")
    args = ap.parse_args(argv)
    if args.agent and not (args.script or args.allow_paid):
        ap.error("--agent needs --script (scripted turns) or, for real API calls, --allow-paid")
    if args.script and args.allow_paid:
        ap.error("--script and --allow-paid are exclusive")
    trace_path = None
    if args.trace_file:
        from pathlib import Path
        from app.agents.llm.recording import refuse_inside
        if not args.agent:
            ap.error("--trace-file needs --agent (there is no transcript without a model)")
        trace_path = Path(args.trace_file)
        problem = refuse_inside(trace_path, [Path(__file__).resolve().parents[2]])
        if problem is None and trace_path.expanduser().exists():
            problem = f"{trace_path} already exists"
        if problem:
            ap.error(problem)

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

    provider, agents = None, []
    if args.agent:
        from app.agents.orchestration import create_agents
        agents = create_agents(args.agent)
        provider = _scripted(args.script) if args.script else _paid()
        if trace_path is not None:
            from app.agents.llm.recording import RecordingProvider
            provider = RecordingProvider(provider)

    store = None if args.no_persist else ReviewStore(conn.SessionLocal)
    result = ReviewOrchestrator(store=store, session_factory=conn.SessionLocal, provider=provider).run(
        access, args.pr, agents, trigger="CLI")

    print(f"review {result.review_id} ({'persisted' if result.persisted else 'not persisted'}): {result.status.value}"
          f"{' / ' + result.reason if result.reason else ''}")
    if result.error:
        print("error:", result.error)
    if result.context is not None:
        print(json.dumps(result.context.stats(), indent=2, default=str))
        if args.print_context:
            print("\n" + result.context.text)
    for name, o in result.outcomes.items():
        print(f"\n== {name}: {o.status.value}{' / ' + o.reason if o.reason else ''} -- {o.summary or ''}")
        if o.error:
            print("   error:", o.error)
        if o.result and args.trace:
            print(json.dumps(o.result, indent=2, default=str))
    if args.trace and provider is not None and hasattr(provider, "requests"):
        print(f"\n{len(provider.requests)} model turn(s) were requested; notes sent: "
              f"{[r.note[:40] for r in provider.requests if r.note]}")
    if trace_path is not None:
        from app.agents.llm.recording import write_transcript
        out = write_transcript(trace_path, {"review_id": str(result.review_id), "pr_number": args.pr,
                                            "github_repo_id": args.github_repo_id, **provider.to_json()})
        print(f"transcript written to {out}")
    return 0 if result.status.value == "COMPLETED" else 1


def _scripted(path: str):
    from app.agents.llm.base import StopReason
    from app.agents.llm.fake import ScriptedProvider, scripted_turn
    with open(path) as f:
        items = json.load(f)
    turns = [scripted_turn(t.get("text", ""), tool_calls=[tuple(c) for c in t.get("tool_calls", [])],
                           stop=StopReason(t["stop"]) if t.get("stop") else None,
                           input_tokens=t.get("input_tokens", 2000), output_tokens=t.get("output_tokens", 150),
                           model=t.get("model", "claude-opus-5-5"), refusal_category=t.get("refusal_category"))
             for t in items]
    # priced as the configured model so cost limits apply exactly as they would to real calls
    return ScriptedProvider(turns, model="claude-opus-5-5", max_tokens=8000)


def _paid():
    from app.agents.llm.factory import create_provider
    return create_provider()


if __name__ == "__main__":
    sys.exit(main())
