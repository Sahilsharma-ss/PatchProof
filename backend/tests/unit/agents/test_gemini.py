"""
Gemini provider: settings, request shape, multi-turn function calling, usage, stop reasons, errors and retries, pricing.

The provider runs its real code against an in-process HTTP transport (httpx.MockTransport): requests are inspected and canned
responses returned. Nothing leaves the machine and no real key is used.
"""
import json
import unittest
from decimal import Decimal

import httpx

from app.agents.core.errors import ConfigurationError
from app.agents.llm import factory
from app.agents.llm.base import (LLMAuthError, LLMBadRequest, LLMRateLimited, LLMTimeout, StopReason, ToolResult, ToolSpec,
                                 Usage)
from app.agents.llm.config import LLMSettings
from app.agents.llm.gemini import BASE_URL, GeminiProvider, GeminiSettings
from app.agents.llm.pricing import PriceBook, load_prices
from app.agents.usage.guard import UsageGuard
from app.agents.usage.limits import Limits, LimitSet
from app.agents.usage.metered import MeteredProvider

KEY = "test-key-not-real"
TOOL = ToolSpec("get_symbol", "Read one symbol.", {"type": "object", "properties": {"symbol_id": {"type": ["string", "null"]}},
                                                   "required": ["symbol_id"], "additionalProperties": False})
USAGE = {"promptTokenCount": 1000, "cachedContentTokenCount": 400, "candidatesTokenCount": 50, "thoughtsTokenCount": 150,
         "totalTokenCount": 1200}


def reply(parts, finish="STOP", usage=None, **extra):
    return {"candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": finish}],
            "usageMetadata": usage or USAGE, "modelVersion": "gemini-4-hydrogen", "responseId": "resp_1", **extra}


class Wire:
    def __init__(self, *responses):
        self.responses, self.requests = list(responses), []

    def __call__(self, request):
        self.requests.append(request)
        status, body = self.responses.pop(0)
        if isinstance(body, Exception):
            raise body
        return httpx.Response(status, json=body)

    def body(self, i):
        return json.loads(self.requests[i].content)


def provider(wire, sleeps=None, *, retries=0, max_wait=60.0, **settings):
    s = LLMSettings(**{"provider": "gemini", "model": "gemini-4-hydrogen", "fallback": "off", "max_retries": retries, **settings})
    return GeminiProvider(s, GeminiSettings(api_key=KEY, max_retry_wait_s=max_wait),
                          client=httpx.Client(transport=httpx.MockTransport(wire)),
                          sleep=(sleeps.append if sleeps is not None else lambda _: None))


class TestSettings(unittest.TestCase):
    def test_gemini_defaults_and_claude_defaults_unchanged(self):
        g = LLMSettings.from_env({"LLM_PROVIDER": "gemini"})
        self.assertEqual((g.model, g.fallback, g.fallback_models), ("gemini-4-hydrogen", "off", None))
        c = LLMSettings.from_env({})
        self.assertEqual((c.provider, c.model, c.fallback), ("claude", "claude-opus-5-5", "default"))
        self.assertEqual(LLMSettings.from_env({"LLM_PROVIDER": "gemini", "LLM_MODEL": "gemini-3.8-flash"}).model, "gemini-3.8-flash")

    def test_claude_only_options_are_refused_for_gemini(self):
        for bad in ({"LLM_FALLBACK": "default"}, {"LLM_FALLBACK": "claude-opus-4-8"}, {"LLM_EFFORT": "max"}):
            with self.assertRaises(ConfigurationError, msg=bad):
                LLMSettings.from_env({"LLM_PROVIDER": "gemini", **bad})

    def test_key_is_required_and_never_in_repr(self):
        with self.assertRaises(ConfigurationError):
            GeminiSettings.from_env({})
        s = GeminiSettings.from_env({"GEMINI_API_KEY": KEY})
        self.assertEqual(s.billing, "paid")
        self.assertNotIn(KEY, repr(s))

    def test_free_tier_needs_an_explicit_data_use_acknowledgement(self):
        with self.assertRaisesRegex(ConfigurationError, "improve its products"):
            GeminiSettings.from_env({"GEMINI_API_KEY": KEY, "GEMINI_BILLING": "free"})
        s = GeminiSettings.from_env({"GEMINI_API_KEY": KEY, "GEMINI_BILLING": "free", "GEMINI_FREE_TIER_DATA_USE_OK": "yes"})
        self.assertEqual(s.billing, "free")
        with self.assertRaises(ConfigurationError):
            GeminiSettings.from_env({"GEMINI_API_KEY": KEY, "GEMINI_BILLING": "trial"})

    def test_factory_builds_gemini_from_the_environment(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": KEY, "GEMINI_BILLING": "paid"}, clear=False):
            p = factory.create_provider(LLMSettings.from_env({"LLM_PROVIDER": "gemini"}))
        self.assertIsInstance(p, GeminiProvider)
        self.assertEqual((p.name, p.model, p.fallback_models), ("gemini", "gemini-4-hydrogen", None))

    def test_free_tier_is_refused_outside_the_evaluation(self):
        """Normal backend operation (run_review, the orchestrator) never passes allow_free_tier: even with the free tier and
        its data-use acknowledgement in the environment, no provider is built, so repository source cannot reach it."""
        import os
        from unittest import mock
        env = {"GEMINI_API_KEY": KEY, "GEMINI_BILLING": "free", "GEMINI_FREE_TIER_DATA_USE_OK": "yes"}
        settings = LLMSettings.from_env({"LLM_PROVIDER": "gemini"})
        with mock.patch.dict(os.environ, env, clear=False):
            with self.assertRaisesRegex(ConfigurationError, "free is refused"):
                factory.create_provider(settings)
            p = factory.create_provider(settings, allow_free_tier=True)          # the synthetic evaluation only
        self.assertEqual(p.gemini.billing, "free")
        with self.assertRaisesRegex(ConfigurationError, "free is refused"):
            GeminiProvider(settings, GeminiSettings(api_key=KEY, billing="free"))


class TestRequests(unittest.TestCase):
    def test_first_request_shape(self):
        wire = Wire((200, reply([{"text": "hi"}])))
        provider(wire, effort="medium", max_tokens=4000).start_session(system="SYS", tools=[TOOL]).send("hello")
        req, body = wire.requests[0], wire.body(0)
        self.assertEqual(str(req.url), f"{BASE_URL}/models/gemini-4-hydrogen:generateContent")
        self.assertEqual(req.headers["x-goog-api-key"], KEY)
        self.assertNotIn(KEY, str(req.url))
        self.assertEqual(body["systemInstruction"], {"parts": [{"text": "SYS"}]})
        self.assertEqual(body["contents"], [{"role": "user", "parts": [{"text": "hello"}]}])
        decl = body["tools"][0]["functionDeclarations"][0]
        self.assertEqual(decl["parametersJsonSchema"], TOOL.input_schema)          # the JSON Schema as written
        self.assertNotIn("parameters", decl)
        self.assertEqual(body["generationConfig"], {"maxOutputTokens": 4000, "thinkingConfig": {"thinkingLevel": "MEDIUM"}})

    def test_multi_turn_function_calling_keeps_thought_signatures_and_matches_ids(self):
        call = {"functionCall": {"id": "fc_7", "name": "get_symbol", "args": {"symbol_id": "s1"}}, "thoughtSignature": "SIG=="}
        wire = Wire((200, reply([{"text": "thinking aloud", "thought": True}, call])), (200, reply([{"text": "done"}])))
        session = provider(wire).start_session(system="SYS", tools=[TOOL])
        t1 = session.send("review")
        self.assertEqual(t1.stop, StopReason.TOOL_USE)
        self.assertEqual(t1.text, "")                                                 # thought parts are not answer text
        (c,) = t1.tool_calls
        self.assertEqual((c.name, c.arguments), ("get_symbol", {"symbol_id": "s1"}))
        t2 = session.send([ToolResult(c.id, "def f(): ...")], note="BUDGET NOTE")
        self.assertEqual((t2.stop, t2.text), (StopReason.END, "done"))
        contents = wire.body(1)["contents"]
        self.assertEqual([x["role"] for x in contents], ["user", "model", "user"])
        self.assertEqual(contents[1]["parts"][1], call)                               # model content sent back verbatim
        self.assertEqual(contents[2]["parts"], [
            {"functionResponse": {"name": "get_symbol", "response": {"output": "def f(): ..."}, "id": "fc_7"}},
            {"text": "BUDGET NOTE"}])

    def test_calls_without_an_id_get_unique_local_ids_and_errors_use_the_error_key(self):
        two = [{"functionCall": {"name": "get_symbol", "args": {"symbol_id": "a"}}},
               {"functionCall": {"name": "get_symbol", "args": {"symbol_id": "b"}}}]
        wire = Wire((200, reply(two)), (200, reply([{"text": "ok"}])))
        session = provider(wire).start_session(system="S", tools=[TOOL])
        a, b = session.send("go").tool_calls
        self.assertNotEqual(a.id, b.id)
        session.send([ToolResult(a.id, "x"), ToolResult(b.id, "not found", is_error=True)])
        parts = wire.body(1)["contents"][2]["parts"]
        self.assertEqual(parts[0]["functionResponse"], {"name": "get_symbol", "response": {"output": "x"}})
        self.assertEqual(parts[1]["functionResponse"]["response"], {"error": "not found"})

    def test_usage_mapping(self):
        t = provider(Wire((200, reply([{"text": "x"}], usage={**USAGE, "toolUsePromptTokenCount": 7})))).start_session(
            system="S").send("q")
        self.assertEqual((t.usage.input_tokens, t.usage.cache_read_tokens, t.usage.cache_write_tokens, t.usage.output_tokens),
                         (607, 400, 0, 200))                       # prompt includes cached; thinking billed as output
        self.assertEqual((t.model, t.request_id), ("gemini-4-hydrogen", "resp_1"))

    def test_stop_reasons(self):
        cases = [("MAX_TOKENS", StopReason.MAX_TOKENS, None), ("SAFETY", StopReason.REFUSAL, "safety"),
                 ("MALFORMED_FUNCTION_CALL", StopReason.OTHER, None)]
        for finish, stop, cat in cases:
            t = provider(Wire((200, reply([{"text": "x"}], finish=finish)))).start_session(system="S").send("q")
            self.assertEqual((t.stop, t.refusal_category, t.raw_stop_reason), (stop, cat, finish))
        blocked = {"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}, "usageMetadata": {"promptTokenCount": 9}}
        t = provider(Wire((200, blocked))).start_session(system="S").send("q")
        self.assertEqual((t.stop, t.refusal_category, t.tool_calls), (StopReason.REFUSAL, "prohibited_content", []))

    def test_a_turn_without_model_content_keeps_user_model_alternation(self):
        wire = Wire((200, reply([], finish="MAX_TOKENS")), (200, reply([{"text": "ok"}])))
        session = provider(wire).start_session(system="S")
        session.send("first")
        session.send("continue")
        self.assertEqual(wire.body(1)["contents"], [{"role": "user", "parts": [{"text": "first"}, {"text": "continue"}]}])


class TestErrors(unittest.TestCase):
    def test_status_mapping_and_transcript_unchanged(self):
        for status, exc in ((400, LLMBadRequest), (403, LLMAuthError), (404, LLMBadRequest), (429, LLMRateLimited),
                            (504, LLMTimeout)):
            wire = Wire((status, {"error": {"code": status, "message": "nope", "status": "X"}}), (200, reply([{"text": "ok"}])))
            session = provider(wire).start_session(system="S")
            with self.assertRaises(exc) as ctx:
                session.send("q")
            self.assertEqual(ctx.exception.status, status)
            self.assertNotIn(KEY, ctx.exception.message)
            session.send("q")                                     # the same message again: nothing was appended
            self.assertEqual(len(wire.body(1)["contents"]), 1)

    def test_rate_limit_retry_honours_retry_info(self):
        err = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "quota",
                         "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "7s"}]}}
        sleeps = []
        t = provider(Wire((429, err), (200, reply([{"text": "ok"}]))), sleeps, retries=2).start_session(system="S").send("q")
        self.assertEqual((t.text, sleeps, t.retry_wait_ms), ("ok", [7.0], 7000))     # waiting is reported apart from latency

    def test_a_long_requested_wait_fails_fast(self):
        err = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "daily quota",
                         "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "3600s"}]}}
        sleeps = []
        with self.assertRaisesRegex(LLMRateLimited, "GEMINI_MAX_RETRY_WAIT_S"):
            provider(Wire((429, err)), sleeps, retries=3, max_wait=60).start_session(system="S").send("q")
        self.assertEqual(sleeps, [])

    def test_timeouts_are_retried_then_reported(self):
        boom = httpx.ReadTimeout("slow")
        sleeps = []
        with self.assertRaises(LLMTimeout):
            provider(Wire((0, boom), (0, boom)), sleeps, retries=1).start_session(system="S").send("q")
        self.assertEqual(len(sleeps), 1)


def _limits(run_cost):
    return Limits(run=LimitSet(cost_usd=run_cost), review=LimitSet(), repository=LimitSet(), user=LimitSet())


LIST = PriceBook(load_prices({}))          # explicit: backend/.env may set GEMINI_BILLING=free in this process (load_dotenv)


class TestPricingAndBudgets(unittest.TestCase):
    def test_list_prices_and_free_billing(self):
        self.assertEqual(LIST.cost("gemini-4-hydrogen", Usage(1_000_000, 1_000_000, 1_000_000)), Decimal("9.075"))
        free = PriceBook(load_prices({"GEMINI_BILLING": "free", "LLM_MODEL": "gemini-3.5-flash-lite"}))
        self.assertEqual(free.cost("gemini-4-hydrogen", Usage(10**6, 10**6)), Decimal(0))
        self.assertEqual(free.cost("gemini-3.5-flash-lite", Usage(10**6, 10**6)), Decimal(0))
        self.assertEqual(free.cost("claude-opus-5-5", Usage(10**6, 0)), Decimal(4))   # Claude unaffected
        self.assertIsNone(LIST.price("gemini-3.5-flash-lite"))                  # unknown price is never guessed

    def test_metered_provider_enforces_limits_on_gemini(self):
        class Rec:
            def on_llm_call(self, record, reservation): self.last = record
            def on_tool_trace(self, rows): pass

        guard = UsageGuard(_limits(Decimal("0.001")))
        wire = Wire((200, reply([{"text": "ok"}])))
        metered = MeteredProvider(provider(wire, max_tokens=4000), guard, Rec(), prices=LIST)
        from app.agents.usage.guard import BudgetExhausted
        with self.assertRaises(BudgetExhausted):                       # worst case 4000 output tokens at $7.50/MTok > $0.001
            metered.start_session(system="S").send("q")
        self.assertEqual(wire.requests, [])

    def test_unpriced_gemini_model_is_refused_under_a_cost_limit(self):
        guard = UsageGuard(_limits(Decimal("1")))
        with self.assertRaisesRegex(ConfigurationError, "No price"):
            MeteredProvider(provider(Wire(), model="gemini-3.5-flash-lite"), guard, object(), prices=LIST)


if __name__ == "__main__":
    unittest.main()
