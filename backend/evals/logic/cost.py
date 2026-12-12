"""
Cost estimate for the evaluation BEFORE any paid call, from measured prompt sizes and stated assumptions.

What is measured (per case, by the dry run): the Logic Agent's fixed prefix (system prompt + tool schemas) and its first message
(the rendered initial context), and the baseline's prompt (instructions + unified diff). Sizes are PatchProof's own estimate
(chars / 3.5, the budget estimator), not the model's tokenizer: the real count can differ, which is why the plan measures one
case with real calls before the full run.

What is assumed (cannot be known without running): how many turns the agent takes, how much each tool result adds, and how many
output tokens (including adaptive thinking, billed as output) each turn produces. Three scenarios make that explicit.

Billing model (prompt caching on, as ClaudeProvider sends it): turn 1 writes the prompt to the cache; each later turn reads the
cached history and writes what was added since (the previous turn's output and the new tool results). The baseline is one call
without a cache hit (nothing is reused across cases). Providers without explicit caching (Gemini caches implicitly, with no
guaranteed hit) are estimated with `uncached(price)`: every input token at the full input price, an upper bound.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.agents.llm.pricing import Price


@dataclass(frozen=True)
class Scenario:
    name: str
    turns: int
    tool_result_tokens: int          # added to the history by each turn's tool results
    output_tokens: int               # per turn, thinking included


SCENARIOS = (Scenario("low", 3, 1_500, 1_200), Scenario("expected", 6, 2_500, 2_000), Scenario("high", 10, 4_000, 3_500))
BASELINE_OUTPUT = {"low": 800, "expected": 1_500, "high": 3_000}
M = Decimal(1_000_000)


def uncached(p: Price) -> Price:
    """The price as if no cache hit and no write premium: for providers whose caching is implicit (no guaranteed hit)."""
    return Price(p.input, p.output, p.input, p.input, p.derived)


def logic_run_cost(prefix: int, first_message: int, s: Scenario, p: Price) -> tuple[Decimal, int]:
    """-> (USD, total tokens billed) for one Logic Agent run."""
    cost, tokens, history = Decimal(0), 0, prefix + first_message
    cost += Decimal(history) * p.cache_write / M                  # turn 1: whole prompt written to the cache
    tokens += history
    for t in range(1, s.turns + 1):
        cost += Decimal(s.output_tokens) * p.output / M
        tokens += s.output_tokens
        if t == s.turns:
            break
        added = s.output_tokens + s.tool_result_tokens
        cost += Decimal(history) * p.cache_read / M + Decimal(added) * p.cache_write / M
        tokens += history + added
        history += added
    return cost, tokens


def baseline_run_cost(prompt: int, scenario: str, p: Price) -> tuple[Decimal, int]:
    out = BASELINE_OUTPUT[scenario]
    return Decimal(prompt) * p.input / M + Decimal(out) * p.output / M, prompt + out


def estimate(measured: list[dict], price: Price, *, repeats: int, run_cap_usd: Decimal) -> dict:
    """measured: [{case, prefix, first_message, baseline_prompt}] -> per scenario totals, plus the hard ceiling from the run cap."""
    out = {"repeats": repeats, "cases": len(measured), "scenarios": {}}
    for s in SCENARIOS:
        logic = sum((logic_run_cost(m["prefix"], m["first_message"], s, price)[0] for m in measured), Decimal(0))
        base = sum((baseline_run_cost(m["baseline_prompt"], s.name, price)[0] for m in measured), Decimal(0))
        out["scenarios"][s.name] = {
            "assumptions": {"turns": s.turns, "tool_result_tokens": s.tool_result_tokens, "output_tokens_per_turn": s.output_tokens,
                            "baseline_output_tokens": BASELINE_OUTPUT[s.name]},
            "logic_per_pass_usd": round(float(logic), 4), "baseline_per_pass_usd": round(float(base), 4),
            "total_usd": round(float((logic + base) * repeats), 2),
            "one_case_once_usd": round(float((logic + base) / max(len(measured), 1)), 4),
        }
    # Every Logic Agent run is stopped by the run cost limit before it can exceed it (usage.guard); a baseline run is one call
    # bounded by max_tokens.
    out["ceiling_usd"] = round(float(run_cap_usd * len(measured) * repeats * 2), 2)
    return out
