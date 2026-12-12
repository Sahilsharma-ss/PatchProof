"""
Where a Logic Agent run spends its calls, tokens and time, from an evaluation trace (scripts/eval_logic_agent.py --trace).

    python -m evals.logic.trace_stats TRACE.json [--cases bug03] [--calls]

Every investigation call is classified from what the tool returned, not from what the model intended:
    useful              returned something the review context did not already show
    already_in_context  source the initial context had already shown (whole requested range)
    shown_again         the tool said ALREADY_SHOWN (the context had it; logic-v2 tools answer this way)
    empty               a search or list with no rows
    invalid             refused before running (schema / argument rules)
    duplicate           identical to an earlier call
    error:<CODE>        the lookup failed (NOT_FOUND, INVALID_ARGUMENT, ...)
    guessed_path        a path that appeared nowhere in the conversation before the call (added to the tags above)
Per turn: input tokens (uncached + cache reads: the whole history is sent again each turn), output tokens, latency, and the
part of the latency spent waiting before retries (rate limits). Traces written before retry waits were recorded
(retry_wait_ms absent) report it as unknown.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
from collections import Counter, defaultdict
from typing import Optional


def _context_spans(text: str) -> dict:
    """(version, path) -> [(first, last)] of source the review context showed (changed symbols and caller sources)."""
    spans, cur = defaultdict(list), None
    for line in text.splitlines():
        m = re.match(r"### (?:\d+\. .*|Caller .+?) in (\S+)", line)
        if m:
            cur = m.group(1)
            continue
        m = re.match(r"(Before|After|Source) \((base|PR), (?:whole file, )?lines (\d+)-(\d+)(;[^)]*)?\)", line)
        if m and cur:
            a, b = int(m.group(3)), int(m.group(4))
            spans[("base" if m.group(2) == "base" else "pr", cur)].append((a, b))
            if m.group(1) == "Source" and "base is identical" in (m.group(5) or ""):
                spans[("base", cur)].append((a, b))
    return spans


def _covered(spans: dict, version: str, path: str, a: int, b: int) -> bool:
    merged: list[list[int]] = []
    for s, e in sorted(spans.get((version, path), [])):
        if merged and s <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return any(s <= a and b <= e for s, e in merged)


def classify(name: str, args: dict, content: str, spans: dict, seen_text: str) -> list[str]:
    tags = []
    if content.startswith("INVALID_ARGUMENTS"):
        tags.append("invalid")
    elif content.startswith("DUPLICATE"):
        tags.append("duplicate")
    elif content.startswith("ALREADY_SHOWN") and not re.search(r"lines \d+-\d+ of \d+", content):
        tags.append("shown_again")                       # all of it was in the context (a "both" call may be partly new)
    elif re.match(r"^[A-Z][A-Z_]+( \(|:)", content) and not content.startswith("ALREADY_SHOWN"):
        tags.append("error:" + re.split(r"[ :(]", content, maxsplit=1)[0])
    elif re.match(r"^0 (symbols|files)", content) or content.rstrip().endswith("(none)"):
        tags.append("empty")
    path = args.get("path")
    if path and name in ("get_file_source", "list_file_symbols") and path not in seen_text:
        tags.append("guessed_path")
    if not tags and name == "get_file_source":
        parts = re.findall(r"^(pr|base) (\S+) lines (\d+)-(\d+) of \d+", content, re.M)
        if parts and all(_covered(spans, v, p, int(a), int(b)) for v, p, a, b in parts):
            tags.append("already_in_context")
    if not tags and name == "get_symbol_source":
        m = re.search(r"^(pr|base) source of .* in (\S+), symbol lines (\d+)-(\d+)", content)
        if m and _covered(spans, m.group(1), m.group(2), int(m.group(3)), int(m.group(4))):
            tags.append("already_in_context")
    return tags or ["useful"]


def run_stats(run: dict) -> Optional[dict]:
    if run.get("system") != "logic" or not run.get("sessions"):
        return None
    turns = [t for t in run["sessions"][0]["turns"] if "response" in t]
    if not turns:
        return None
    results = {}
    for t in turns:
        for r in t["request"].get("tool_results") or []:
            results[r["call_id"]] = r["content"]
    first = turns[0]["request"]["text"] or ""
    spans, seen = _context_spans(first), first
    calls = []
    for i, t in enumerate(turns, 1):
        for c in t["response"]["tool_calls"]:
            if c["name"] == "submit_review":
                continue
            content = results.get(c["id"], "")
            calls.append({"turn": i, "tool": c["name"], "arguments": c["arguments"],
                          "tags": classify(c["name"], c["arguments"], content, spans, seen)})
            seen += content
    use = [t["response"]["usage"] for t in turns]
    waits = [t["response"].get("retry_wait_ms") for t in turns]
    return {
        "case": run["case"], "status": run.get("status"), "turns": len(turns), "calls": calls,
        "input_per_turn": [u["input_tokens"] + u["cache_read_tokens"] for u in use],
        "cache_read": sum(u["cache_read_tokens"] for u in use),
        "output_per_turn": [u["output_tokens"] for u in use],
        "latency_ms": [t["response"]["latency_ms"] for t in turns],
        "retry_wait_ms": None if any(w is None for w in waits) else sum(waits),
    }


def summarize(runs: list[dict]) -> dict:
    tags, tools = Counter(), Counter()
    for r in runs:
        for c in r["calls"]:
            tools[c["tool"]] += 1
            tags.update(c["tags"])
    first = sum(r["input_per_turn"][0] for r in runs)
    total_in = sum(sum(r["input_per_turn"]) for r in runs)
    waits = [r["retry_wait_ms"] for r in runs]
    n = len(runs) or 1
    return {
        "runs": len(runs),
        "turns_per_run": round(sum(r["turns"] for r in runs) / n, 2),
        "tool_calls_per_run": round(sum(len(r["calls"]) for r in runs) / n, 2),
        "tool_calls_by_tool": dict(tools.most_common()),
        "call_classes": dict(tags.most_common()),
        "input_tokens_per_run": round(total_in / n), "first_turn_input_per_run": round(first / n),
        "history_resend_factor": round(total_in / first, 2) if first else None,
        "output_tokens_per_run": round(sum(sum(r["output_per_turn"]) for r in runs) / n),
        "final_turn_output_share": round(sum(r["output_per_turn"][-1] for r in runs) / max(sum(sum(r["output_per_turn"]) for r in runs), 1), 2),
        "latency_s_per_run": round(sum(sum(r["latency_ms"]) for r in runs) / n / 1000, 1),
        "median_turn_latency_s": round(statistics.median([x for r in runs for x in r["latency_ms"]]) / 1000, 2) if runs else None,
        "retry_wait_s_per_run": None if any(w is None for w in waits) else round(sum(waits) / n / 1000, 1),
        "slow_small_turns": sum(1 for r in runs for lat, out in zip(r["latency_ms"], r["output_per_turn"]) if lat > 20_000 and out < 300),
    }


def load(path: str, cases: Optional[list[str]] = None) -> list[dict]:
    with open(path) as f:
        data = json.load(f)
    out = []
    for run in data.get("runs", []):
        if cases and not any(run["case"].startswith(c) for c in cases):
            continue
        s = run_stats(run)
        if s:
            out.append(s)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("trace")
    ap.add_argument("--cases", nargs="*")
    ap.add_argument("--calls", action="store_true", help="also list every call with its class")
    args = ap.parse_args(argv)
    runs = load(args.trace, args.cases)
    print(json.dumps(summarize(runs), indent=2))
    if args.calls:
        for r in runs:
            print(f"\n{r['case']}: {r['turns']} turns, input/turn {r['input_per_turn']}, output/turn {r['output_per_turn']}, "
                  f"latency/turn {[round(x / 1000, 1) for x in r['latency_ms']]}")
            for c in r["calls"]:
                print(f"  t{c['turn']} {c['tool']} {json.dumps(c['arguments'], sort_keys=True)[:120]} -> {','.join(c['tags'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
