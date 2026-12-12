"""L4-B harness end to end with a ScriptedProvider (no API calls): a case is built on the local test database, both systems run
through the real orchestrator, L3 validates at the pins and the scorer counts what survived."""
from __future__ import annotations

import json

import pytest

from app.agents.llm.fake import ScriptedProvider, scripted_turn
from evals.logic.corpus import load_cases
from scripts.eval_logic_agent import run_case

MODEL = "claude-opus-5-5"   # scripted: only its price is used, so cost limits are enforced as in production
CASES = {c.id: c for c in load_cases()}


def _submit(case, quote_line=None, line=None):
    findings = []
    if quote_line is not None:
        l = case.labels[0]
        findings = [{"title": "suspected bug", "category": l.category, "severity": "high", "confidence": "high",
                     "pr_relation": "introduced", "symbol": "x", "path": l.path, "start_line": line, "end_line": line,
                     "explanation": "e", "trigger": "t",
                     "evidence": [{"version": "pr", "path": l.path, "start_line": line, "end_line": line, "quote": quote_line}]}]
    return scripted_turn(tool_calls=[("submit_review", {"summary": "s", "findings": findings})], model=MODEL)


@pytest.mark.parametrize("system", ["logic", "baseline"])
def test_a_quoted_bug_line_is_a_true_positive(engine, system):
    case = CASES["bug02_py_off_by_one"]
    l = case.labels[0]
    (s,) = _run_one(case, engine, system, _submit(case, l.line.strip(), l.start_line))
    assert s.status == "COMPLETED" and (s.reported, s.true_positive_findings, s.labels_found) == (1, 1, 1)


def test_a_fabricated_quote_is_rejected_and_does_not_count(engine):
    case = CASES["bug02_py_off_by_one"]
    (s,) = _run_one(case, engine, "logic", _submit(case, "return items[: page_size * 99]", case.labels[0].start_line),
                     _submit(case), _submit(case))           # the rejected submission is sent back; then it gives up
    assert s.reported == 0 and s.labels_found == 0


def test_a_clean_case_with_no_findings_has_no_false_positives(engine):
    case = CASES["clean03_py_docstring"]
    (s,) = _run_one(case, engine, "logic", _submit(case))
    assert s.status == "COMPLETED" and s.false_positives == 0


def _run_one(case, engine, system, *turns):
    """`engine` is the integration conftest's session engine (skipped without DATABASE_URL_TEST)."""
    return run_case(case, engine, lambda: ScriptedProvider(list(turns), model=MODEL, max_tokens=500), systems=(system,))


# --- the same harness on the Gemini provider: its real wire code, with Google's endpoint replaced by an in-process transport ----

def _gemini_factory(case, requests):
    import httpx

    from app.agents.llm.config import LLMSettings
    from app.agents.llm.gemini import GeminiProvider, GeminiSettings

    finding = _submit(case, case.labels[0].line.strip(), case.labels[0].start_line).tool_calls[0].arguments

    def handler(request):
        requests.append(json.loads(request.content))
        part = {"functionCall": {"id": f"fc_{len(requests)}", "name": "submit_review", "args": finding},
                "thoughtSignature": "c2ln"}
        return httpx.Response(200, json={
            "candidates": [{"content": {"role": "model", "parts": [part]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 3000, "cachedContentTokenCount": 0, "candidatesTokenCount": 300,
                              "thoughtsTokenCount": 700, "totalTokenCount": 4000}, "responseId": f"r{len(requests)}"})

    settings = LLMSettings(provider="gemini", model="gemini-4-hydrogen", fallback="off", max_retries=0, max_tokens=4000)
    return lambda: GeminiProvider(settings, GeminiSettings(api_key="test-key-not-real"),
                                  client=httpx.Client(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize("system", ["logic", "baseline"])
def test_gemini_runs_through_the_harness_with_usage_and_cost(engine, system, monkeypatch):
    monkeypatch.setenv("GEMINI_BILLING", "paid")          # backend/.env may say free (load_dotenv); list prices are asserted here
    case = CASES["bug02_py_off_by_one"]
    requests = []
    (s,) = run_case(case, engine, _gemini_factory(case, requests), systems=(system,))
    assert s.status == "COMPLETED" and (s.true_positive_findings, s.labels_found) == (1, 1)
    assert s.tokens == 4000 and s.cost_usd == pytest.approx(3000 * 1.5e-6 + 1000 * 7.5e-6)     # list price, thinking as output
    tools = {d["name"] for d in requests[0]["tools"][0]["functionDeclarations"]}
    assert "submit_review" in tools and (system == "baseline") == (tools == {"submit_review"})


def test_a_quota_failure_is_marked_and_stops_the_case(engine):
    from app.agents.llm.base import LLMRateLimited
    from scripts.eval_logic_agent import QUOTA

    case = CASES["bug02_py_off_by_one"]
    scores = run_case(case, engine, lambda: ScriptedProvider([LLMRateLimited("RESOURCE_EXHAUSTED: per day", status=429)],
                                                             model=MODEL, max_tokens=500))
    assert [(s.system, s.status) for s in scores] == [("logic", QUOTA)]          # the baseline was not attempted
