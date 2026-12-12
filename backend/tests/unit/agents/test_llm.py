"""
LLM layer: settings, prices, the Claude adapter and the scripted provider.

The Claude adapter is tested against the real Anthropic SDK with an in-process HTTP transport (httpx2.MockTransport): the
request the SDK would send is inspected and canned responses are returned. Nothing leaves the machine and no API key is used.
"""
import json
import unittest
from decimal import Decimal

import anthropic
import httpx2

from app.agents.core.errors import ConfigurationError
from app.agents.llm import factory
from app.agents.llm.base import (LLMAuthError, LLMBadRequest, LLMRateLimited, LLMTimeout, LLMUnavailable, StopReason, ToolResult,
                                 ToolSpec, Usage)
from app.agents.llm.claude import FALLBACK_BETA, ClaudeProvider
from app.agents.llm.config import LLMSettings
from app.agents.llm.fake import ScriptExhausted, ScriptedProvider, scripted_turn
from app.agents.llm.pricing import PriceBook, load_prices

TOOL = ToolSpec("get_symbol", "Read one symbol.", {"type": "object", "properties": {"symbol_id": {"type": "string"}},
                                                   "required": ["symbol_id"], "additionalProperties": False})


def message(content, stop="end_turn", model="claude-opus-5-5", usage=None, **extra):
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": content, "stop_reason": stop,
            "stop_sequence": None, "usage": usage or {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 30,
                                                      "cache_creation_input_tokens": 10}, **extra}


class Wire:
    """Records every request and answers with the next queued (status, body) pair."""

    def __init__(self, *responses):
        self.responses, self.requests = list(responses), []

    def __call__(self, request):
        self.requests.append(request)
        status, body = self.responses.pop(0)
        if isinstance(body, Exception):
            raise body
        return httpx2.Response(status, json=body, headers={"request-id": f"req_{len(self.requests)}"})

    def body(self, i):
        return json.loads(self.requests[i].content)


def provider(wire, **settings):
    client = anthropic.Anthropic(api_key="test-key-not-real", max_retries=0,
                                 http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(wire)))
    return ClaudeProvider(LLMSettings(**settings), client=client)


class TestSettings(unittest.TestCase):
    def test_defaults(self):
        s = LLMSettings.from_env({})
        self.assertEqual((s.provider, s.model, s.effort, s.fallback), ("claude", "claude-opus-5-5", "high", "default"))

    def test_env_overrides_and_validation(self):
        s = LLMSettings.from_env({"LLM_MODEL": "claude-sonnet-5-5", "LLM_EFFORT": "Medium", "LLM_MAX_TOKENS": "8000", "LLM_FALLBACK": "off"})
        self.assertEqual((s.model, s.effort, s.max_tokens, s.fallback), ("claude-sonnet-5-5", "medium", 8000, "off"))
        for bad in ({"LLM_EFFORT": "extreme"}, {"LLM_MAX_TOKENS": "10"}, {"LLM_MAX_TOKENS": "x"}, {"LLM_FALLBACK": "on"},
                    {"LLM_MODEL": " "}):
            with self.assertRaises(ConfigurationError, msg=bad):
                LLMSettings.from_env(bad)

    def test_unknown_provider_is_a_configuration_error(self):
        with self.assertRaises(ConfigurationError):
            factory.create_provider(LLMSettings(provider="nope"))


class TestPricing(unittest.TestCase):
    def test_cost_uses_each_token_class(self):
        book = PriceBook()
        cost = book.cost("claude-opus-5-5", Usage(input_tokens=1_000_000, output_tokens=100_000, cache_read_tokens=1_000_000,
                                                  cache_write_tokens=1_000_000))
        self.assertEqual(cost, Decimal("4") + Decimal("2") + Decimal("0.2") + Decimal("5"))

    def test_worst_case_prices_all_input_at_the_dearest_class(self):
        self.assertEqual(PriceBook().worst_case_cost("claude-opus-5-5", 1_000_000, 1_000_000), Decimal("25"))   # 5 + 20

    def test_unknown_model_has_no_cost_never_a_guess(self):
        self.assertIsNone(PriceBook().cost("some-model", Usage(10, 10)))
        self.assertIsNone(PriceBook().worst_case_cost("some-model", 10, 10))

    def test_pricing_override(self):
        prices = load_prices({"PATCHPROOF_LLM_PRICING_JSON": json.dumps({"m": {"input": 1, "output": 2}})})
        self.assertEqual(PriceBook(prices).cost("m", Usage(1_000_000, 1_000_000)), Decimal("3"))
        self.assertTrue(prices["m"].derived)
        with self.assertRaises(ConfigurationError):
            load_prices({"PATCHPROOF_LLM_PRICING_JSON": "{\"m\": 3}"})


class TestClaudeAdapter(unittest.TestCase):
    def test_request_shape(self):
        wire = Wire((200, message([{"type": "text", "text": "ok"}])))
        provider(wire).start_session(system="You review code.", tools=[TOOL]).send("Review PR 3")
        req, body = wire.requests[0], wire.body(0)
        self.assertEqual(body["model"], "claude-opus-5-5")
        self.assertEqual(body["thinking"], {"type": "adaptive"})
        self.assertEqual(body["output_config"], {"effort": "high"})                 # explicit: Opus 5.5 would default to medium
        self.assertEqual(body["cache_control"], {"type": "ephemeral"})
        self.assertEqual(body["fallbacks"], "default")                               # refusal fallback on by default
        self.assertIn(FALLBACK_BETA, req.headers.get("anthropic-beta", ""))
        self.assertNotIn("tool_choice", body)                                        # forced tool choice is rejected by Opus 5.5
        self.assertTrue(body["tools"][0]["strict"])
        self.assertEqual(body["messages"], [{"role": "user", "content": "Review PR 3"}])
        for removed in ("temperature", "top_p", "top_k", "budget_tokens"):
            self.assertNotIn(removed, json.dumps(body))

    def test_fallback_off_uses_the_plain_endpoint(self):
        wire = Wire((200, message([{"type": "text", "text": "ok"}])))
        provider(wire, fallback="off").start_session(system="s").send("hi")
        self.assertNotIn("fallbacks", wire.body(0))
        self.assertNotIn(FALLBACK_BETA, wire.requests[0].headers.get("anthropic-beta", ""))

    def test_tool_use_turn_and_usage_are_parsed(self):
        wire = Wire((200, message([{"type": "thinking", "thinking": "", "signature": "sig-1"},
                                   {"type": "text", "text": "Let me look."},
                                   {"type": "tool_use", "id": "tu_1", "name": "get_symbol", "input": {"symbol_id": "s1"}}],
                                  stop="tool_use", model="claude-opus-5-5")))
        turn = provider(wire).start_session(system="s", tools=[TOOL]).send("go")
        self.assertEqual(turn.stop, StopReason.TOOL_USE)
        self.assertEqual(turn.text, "Let me look.")
        self.assertEqual([(c.id, c.name, c.arguments) for c in turn.tool_calls], [("tu_1", "get_symbol", {"symbol_id": "s1"})])
        self.assertEqual((turn.usage.input_tokens, turn.usage.output_tokens, turn.usage.cache_read_tokens,
                          turn.usage.cache_write_tokens), (100, 20, 30, 10))
        self.assertEqual(turn.request_id, "req_1")
        self.assertEqual(turn.model, "claude-opus-5-5")

    def test_note_is_a_text_block_after_the_tool_results(self):
        first = [{"type": "tool_use", "id": "tu_1", "name": "get_symbol", "input": {"symbol_id": "s1"}}]
        wire = Wire((200, message(first, stop="tool_use")), (200, message([{"type": "text", "text": "done"}])))
        session = provider(wire).start_session(system="s", tools=[TOOL])
        session.send("go", note="first note")
        session.send([ToolResult("tu_1", "def f(): pass")], note="Budget nearly used: submit now.")
        self.assertEqual(wire.body(0)["messages"][0]["content"],
                         [{"type": "text", "text": "go"}, {"type": "text", "text": "first note"}])
        last = wire.body(1)["messages"][-1]["content"]
        self.assertEqual([b["type"] for b in last], ["tool_result", "text"])          # tool results first, as the API requires
        self.assertEqual(last[0]["content"], "def f(): pass")                          # the note is not inside the tool result
        self.assertEqual(last[1]["text"], "Budget nearly used: submit now.")

    def test_assistant_content_is_replayed_unchanged_and_tool_results_follow(self):
        first = [{"type": "thinking", "thinking": "", "signature": "sig-xyz"},
                 {"type": "tool_use", "id": "tu_1", "name": "get_symbol", "input": {"symbol_id": "s1"}}]
        wire = Wire((200, message(first, stop="tool_use")), (200, message([{"type": "text", "text": "done"}])))
        session = provider(wire).start_session(system="s", tools=[TOOL])
        session.send("go")
        session.send([ToolResult("tu_1", "def f(): pass", is_error=False)])
        msgs = wire.body(1)["messages"]
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant", "user"])
        self.assertEqual(msgs[1]["content"][0]["signature"], "sig-xyz")              # the reasoning block goes back as it came
        self.assertEqual(msgs[1]["content"][1]["id"], "tu_1")
        self.assertEqual(msgs[2]["content"], [{"type": "tool_result", "tool_use_id": "tu_1", "content": "def f(): pass",
                                               "is_error": False}])

    def test_the_served_model_is_reported_after_a_fallback(self):
        wire = Wire((200, message([{"type": "text", "text": "ok"}], model="claude-opus-4-8")))
        self.assertEqual(provider(wire).start_session(system="s").send("hi").model, "claude-opus-4-8")

    def test_refusal(self):
        wire = Wire((200, message([], stop="refusal", stop_details={"type": "refusal", "category": "cyber"})))
        turn = provider(wire).start_session(system="s").send("hi")
        self.assertEqual(turn.stop, StopReason.REFUSAL)
        self.assertEqual(turn.raw_stop_reason, "refusal")
        self.assertEqual(turn.refusal_category, "cyber")

    def test_errors_are_mapped_and_leave_the_transcript_unchanged(self):
        err = lambda kind, msg: {"type": "error", "error": {"type": kind, "message": msg}}   # noqa: E731
        cases = [(401, err("authentication_error", "bad key"), LLMAuthError), (400, err("invalid_request_error", "bad"), LLMBadRequest),
                 (429, err("rate_limit_error", "slow down"), LLMRateLimited), (529, err("overloaded_error", "busy"), LLMUnavailable),
                 (500, err("api_error", "oops"), LLMUnavailable)]
        for status, body, kind in cases:
            wire = Wire((status, body), (200, message([{"type": "text", "text": "ok"}])))
            session = provider(wire).start_session(system="s")
            with self.assertRaises(kind, msg=status):
                session.send("hi")
            session.send("hi")                                                       # the same message can be sent again
            self.assertEqual(wire.body(1)["messages"], [{"role": "user", "content": "hi"}], status)

    def test_timeouts_and_connection_errors(self):
        wire = Wire((0, httpx2.ReadTimeout("slow")))
        with self.assertRaises(LLMTimeout):
            provider(wire).start_session(system="s").send("hi")
        wire = Wire((0, httpx2.ConnectError("down")))
        with self.assertRaises(LLMUnavailable):
            provider(wire).start_session(system="s").send("hi")

    def test_estimate_uses_the_last_billed_context(self):
        wire = Wire((200, message([{"type": "text", "text": "ok"}], usage={"input_tokens": 5000, "output_tokens": 300})))
        session = provider(wire).start_session(system="s")
        first = session.estimate_next_input_tokens("hello")
        session.send("hello")
        self.assertLess(first, 100)
        self.assertGreaterEqual(session.estimate_next_input_tokens("next"), 5300)


class TestScriptedProvider(unittest.TestCase):
    def test_replays_records_and_raises(self):
        p = ScriptedProvider([scripted_turn(tool_calls=[("get_symbol", {"symbol_id": "s1"})]), LLMRateLimited("busy"),
                              scripted_turn("done")])
        s = p.start_session(system="sys", tools=[TOOL])
        self.assertEqual(s.send("go").stop, StopReason.TOOL_USE)
        with self.assertRaises(LLMRateLimited):
            s.send([ToolResult("call_1", "x")])
        self.assertEqual(s.send([ToolResult("call_1", "x")]).text, "done")
        self.assertEqual(len(p.requests), 3)
        with self.assertRaises(ScriptExhausted):
            s.send("more")
