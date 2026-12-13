"""
Logic Agent evaluation (docs/30 §L4-B) on the corpus in evals/logic/cases, built on the LOCAL test database.

    python -m scripts.eval_logic_agent                      # dry run (default): build every case, measure prompts, print the
                                                            #   cost estimate. No LLM call.
    python -m scripts.eval_logic_agent --cases bug03 --repeats 1 --allow-paid --max-total-usd 2
                                                            # real API calls: one case once, both systems (the plan's first step)

Systems: `logic` (the Logic Agent with its tools), `baseline` (same model, unified diff only, one call) and `security` (the
Security Agent; use it with --corpus security, the cases in evals/security/cases). The dry run also prints the Security
Agent's gate decision for every case (skip = no model call), so the gate can be checked on both corpora for free. Findings of both are
validated at the pins (L3) before scoring. --allow-paid needs --max-total-usd: the run stops before the next run once the
recorded cost reaches it (each run is also bounded by the configured run limits). Results go to --out (default
~/patchproof-evals), never into the git work tree.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

SYSTEMS = ("logic", "baseline")                    # the default systems (the Logic Agent evaluation)
ALL_SYSTEMS = SYSTEMS + ("security",)


def measure(case, engine, version=None) -> dict:
    """Prompt sizes of both systems for one case (PatchProof's estimator), and what the initial context contained."""
    from app.agents.context.builder import build_initial_context
    from app.agents.context.pinned import PinnedPr
    from app.agents.llm.base import estimate_tokens, static_prefix_tokens
    from app.agents.logic.profiles import get_profile
    from app.agents.logic.tools import TOOLS
    from evals.logic import baseline
    from evals.logic.corpus import unified_diff
    from evals.logic.world import case_world

    with case_world(case, engine) as (access, pr, sf, _):
        pinned = PinnedPr.pin(access, pr, session_factory=sf)
        ctx = build_initial_context(pinned)
        from app.agents.security.gate import decide
        gate = decide(ctx, pinned)
    diff = unified_diff(case)
    from app.agents.logic import prompts
    return {"case": case.id, "kind": case.kind, "prefix": static_prefix_tokens(get_profile(version).system_prompt, TOOLS),
            "first_message": estimate_tokens(prompts.first_message(ctx.text, "0" * 16)),
            "baseline_prompt": static_prefix_tokens(baseline.SYSTEM, [baseline.SUBMIT]) + estimate_tokens(diff) + 40,
            "context": ctx.stats(), "security_gate": "skip" if gate.skip else "run", "security_gate_reason": gate.reason}


def _agent(system: str, case, version=None):
    from app.agents.logic import LogicAgent
    from evals.logic.baseline import DiffOnlyAgent
    from evals.logic.corpus import diff_blocks, unified_diff
    if system == "security":
        from app.agents.security import SecurityAgent
        return SecurityAgent()
    return LogicAgent(version=version) if system == "logic" else DiffOnlyAgent(unified_diff(case), diff_blocks(case))


QUOTA = "QUOTA_EXHAUSTED"


def _prompt_version(version=None, systems=SYSTEMS) -> str:
    from app.agents.logic.profiles import get_profile
    logic = get_profile(version).version
    if "security" in systems:
        from app.agents.security import prompts as sp
        return ", ".join(v for v in (logic if set(systems) - {"security"} else None, sp.PROMPT_VERSION) if v)
    return logic


def run_case(case, engine, provider_factory, *, systems=SYSTEMS, repeats=1, limits=None, budget_left=None, traces=None,
             version=None):
    """Build the case once, run every system `repeats` times through the orchestrator (persisted on the test database, so
    limits are enforced as in production), score each run. budget_left: callable -> Decimal or None; stops when <= 0.
    traces: a list to append each run's full transcript to (RecordingProvider: prompts, tool calls, tool results, usage)."""
    from app.agents.llm.recording import RecordingProvider
    from app.agents.orchestration import ReviewOrchestrator
    from app.agents.usage.store import ReviewStore
    from evals.logic.scoring import score_run
    from evals.logic.world import case_world

    scores = []
    with case_world(case, engine) as (access, pr, sf, _):
        for k in range(1, repeats + 1):
            for system in systems:
                if budget_left is not None and budget_left() <= 0:
                    return scores
                started = time.monotonic()
                provider = provider_factory()
                if traces is not None:
                    provider = RecordingProvider(provider)
                orch = ReviewOrchestrator(provider=provider, store=ReviewStore(sf), session_factory=sf,
                                          **({"limits": limits} if limits else {}))
                result = orch.run(access, pr, [_agent(system, case, version)], trigger="TEST")
                out = next(iter(result.outcomes.values()), None)
                res = (out.result or {}) if out else {}
                u = result.usage
                if traces is not None:
                    traces.append({"case": case.id, "system": system, "repeat": k, "status": out.status.value if out else None,
                                   "reason": getattr(out, "reason", None), "error": getattr(out, "error", None),
                                   "investigation": res.get("investigation"), "validated_findings": res.get("validated_findings"),
                                   "rejected_findings": res.get("rejected_findings"), "timing": res.get("timing"),
                                   **provider.to_json()})
                status = out.status.value if out else result.status.value
                if out is not None and out.reason == "LLM_RATE_LIMITED":
                    status = QUOTA                             # the provider's quota, not the model's answer: not scored
                scores.append(score_run(
                    case, system, k, status, res.get("validated_findings") or [],
                    tokens=u.input_tokens + u.output_tokens, input_tokens=u.input_tokens, output_tokens=u.output_tokens,
                    llm_calls=u.llm_calls, llm_latency_ms=u.llm_latency_ms, cost_usd=None if u.cost_unknown_calls else float(u.cost_usd),
                    wall_ms=int((time.monotonic() - started) * 1000), turns=(res.get("investigation") or {}).get("turns", 0),
                    tool_calls=u.tool_calls, version=res.get("agent_version") if system == "logic" else None))
                if status == QUOTA:
                    return scores
    return scores


def _out_dir(arg: str | None) -> Path:
    from app.agents.llm.recording import refuse_inside
    d = Path(arg).expanduser() if arg else Path.home() / "patchproof-evals"
    problem = refuse_inside(d / "x.json", [Path(__file__).resolve().parents[2]])
    if problem:
        raise SystemExit(problem)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _write(d: Path, name: str, data: dict) -> Path:
    p = d / f"{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{name}.json"
    p.write_text(json.dumps(data, indent=1, default=str))
    return p


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cases", nargs="*", help="case ids or prefixes (default: all)")
    ap.add_argument("--systems", nargs="*", default=list(SYSTEMS), choices=ALL_SYSTEMS)
    ap.add_argument("--corpus", choices=("logic", "security"), default="logic",
                    help="evals/logic/cases (default) or evals/security/cases")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--allow-paid", action="store_true", help="make real API calls (billed, or free-tier with GEMINI_BILLING=free)")
    ap.add_argument("--max-total-usd", type=Decimal, help="required with --allow-paid: stop once this much is spent")
    ap.add_argument("--trace", action="store_true", help="also write every run's full transcript (owner-only file in --out)")
    ap.add_argument("--out", help="results directory, outside git (default ~/patchproof-evals)")
    ap.add_argument("--logic-version", help="Logic Agent version (app/agents/logic/profiles.py; default LOGIC_AGENT_VERSION or "
                                            "the configured default)")
    args = ap.parse_args(argv)
    from app.agents.logic.profiles import get_profile
    version = get_profile(args.logic_version).version          # fails early on an unknown name
    if args.allow_paid and not args.max_total_usd:
        ap.error("--allow-paid needs --max-total-usd")

    from app.agents.llm.config import LLMSettings
    from app.agents.llm.pricing import DEFAULT_PRICES, PriceBook
    from app.agents.usage.limits import load_limits
    from evals.logic.corpus import load_cases
    from evals.logic.cost import estimate, uncached
    from evals.logic.world import local_engine

    from pathlib import Path
    cases = load_cases(args.cases, root=Path(__file__).resolve().parents[1] / "evals" / args.corpus / "cases")
    if not cases:
        ap.error("no case matches")
    engine, out_dir = local_engine(), _out_dir(args.out)
    settings = LLMSettings.from_env()
    model = settings.model
    price = PriceBook().price(model)
    if price is None:
        raise SystemExit(f"no price is configured for {model}; refusing to estimate (PATCHPROOF_LLM_PRICING_JSON)")
    explicit_cache = settings.provider == "claude"          # Claude: cache_control sent; others: implicit caching, no promise
    list_price = DEFAULT_PRICES.get(model)
    free = list_price is not None and price.input == 0 and list_price.input > 0
    cap = load_limits().run.cost_usd

    if not args.allow_paid:
        measured = [measure(c, engine, version) for c in cases]
        est_price = price if explicit_cache else uncached(price)
        est = estimate(measured, est_price, repeats=args.repeats, run_cap_usd=cap)
        print(f"provider {settings.provider}, model {model}: ${est_price.input}/${est_price.output} per MTok in/out, "
              f"cache read ${est_price.cache_read}, write ${est_price.cache_write}"
              + ("" if explicit_cache else " (no cache hits assumed)") + (" [GEMINI_BILLING=free: not billed]" if free else ""))
        print(f"{'case':42} {'prefix':>7} {'context':>8} {'diff call':>9}  symbols  security gate")
        for m in measured:
            c = m["context"]
            print(f"{m['case']:42} {m['prefix']:7} {m['first_message']:8} {m['baseline_prompt']:9}  "
                  f"{c['symbols_rendered_with_source']}/{c['symbols_total']:<5}  {m['security_gate']:4} ({m['security_gate_reason']})")
        for name, s in est["scenarios"].items():
            print(f"{name:9} {s['assumptions']}: one case once ${s['one_case_once_usd']}, "
                  f"full ({len(cases)} cases x {args.repeats} x 2 systems) ${s['total_usd']}")
        print(f"hard ceiling (every run stopped at the ${cap} run limit): ${est['ceiling_usd']}")
        if free:
            billed = estimate(measured, list_price if explicit_cache else uncached(list_price), repeats=args.repeats, run_cap_usd=cap)
            print("if billed at the list price: " + ", ".join(f"{n} ${s['total_usd']}" for n, s in billed["scenarios"].items()))
            est["if_billed"] = billed
        print("written:", _write(out_dir, "estimate", {"provider": settings.provider, "model": model, "measured": measured,
                                                        "estimate": est}))
        return 0

    from app.agents.llm.factory import create_provider
    from evals.logic.scoring import aggregate
    spent = [Decimal(0)]
    scores = []
    traces = [] if args.trace else None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    safe_model = "".join(ch if ch.isalnum() or ch in ".-" else "_" for ch in model)
    results_path = out_dir / f"{stamp}-{version}-{safe_model}-results.json"
    stopped = None
    for c in cases:
        # the only caller allowed onto a free tier: the corpus is synthetic code written for this evaluation
        got = run_case(c, engine, lambda: create_provider(allow_free_tier=True), systems=args.systems, repeats=args.repeats,
                       budget_left=lambda: args.max_total_usd - spent[0], traces=traces, version=version)
        scores += got
        spent[0] += sum(Decimal(str(s.cost_usd or 0)) for s in got)
        for s in got:
            print(f"{c.id:36} {s.system:8} {s.status:16} reported={s.reported} tp={s.true_positive_findings} "
                  f"fp={s.false_positives} tokens={s.tokens} llm_calls={s.llm_calls} wall={s.wall_ms}ms", flush=True)
        if any(s.status == QUOTA for s in got):
            stopped = (f"stopped at {c.id}: rate limited (LLM_RATE_LIMITED: a daily quota, or a per-minute limit that "
                       f"LLM_MAX_RETRIES retries did not outlast); later cases were not run")
        scored = [s for s in scores if s.status != QUOTA]
        report = {"provider": settings.provider, "model": model, "spent_usd": str(spent[0]),
                  "prompt_version": _prompt_version(version, args.systems), "corpus": args.corpus,
                  "complete": stopped is None and c is cases[-1], "stopped": stopped,
                  "cases_run": sorted({s.case for s in scored}), "cases_not_run": [x.id for x in cases if x.id not in {s.case for s in scored}],
                  "excluded_runs": [asdict(s) for s in scores if s.status == QUOTA],
                  "runs": [asdict(s) for s in scored], "summary": aggregate(scored)}
        results_path.write_text(json.dumps(report, indent=1, default=str))      # partial results survive an interruption
        if stopped:
            print(stopped, flush=True)
            break
    print(json.dumps(report["summary"]["systems"], indent=1, default=str))
    print("written:", results_path)
    if traces is not None:
        from app.agents.llm.recording import write_transcript
        print("trace:", write_transcript(out_dir / f"{stamp}-{version}-{safe_model}-trace.json", {"runs": traces}))
    return 0 if stopped is None else 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
