"""
Exact token cost of the Logic Agent's fixed prefix (system prompt + tool declarations), which is sent with EVERY turn.

    GEMINI_API_KEY=... python -m evals.logic.prefix_tokens [--model gemini-3.5-flash-lite]

Uses Gemini's countTokens endpoint (free; not a generation request). It sends only PatchProof's own prompt and tool schemas,
never repository content. Counts are by difference against a one-word request, so they exclude request framing.
"""
from __future__ import annotations

import argparse
import json
import os

import httpx

from app.agents.llm.gemini import BASE_URL, _declaration
from app.agents.logic import prompts
from app.agents.logic.tools import TOOLS


def _count(model: str, key: str, system=None, tools=None) -> int:
    req: dict = {"model": f"models/{model}", "contents": [{"role": "user", "parts": [{"text": "x"}]}]}
    if system:
        req["systemInstruction"] = {"parts": [{"text": system}]}
    if tools:
        req["tools"] = [{"functionDeclarations": [_declaration(t) for t in tools]}]
    r = httpx.post(f"{BASE_URL}/models/{model}:countTokens", json={"generateContentRequest": req},
                   headers={"x-goog-api-key": key}, timeout=30)
    r.raise_for_status()
    return int(r.json()["totalTokens"])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", default=os.environ.get("LLM_MODEL", "gemini-3.5-flash-lite"))
    args = ap.parse_args(argv)
    key = os.environ["GEMINI_API_KEY"]
    bare = _count(args.model, key)
    out = {"prompt_version": prompts.PROMPT_VERSION, "model": args.model,
           "system": _count(args.model, key, system=prompts.SYSTEM_PROMPT) - bare,
           "tools": _count(args.model, key, tools=TOOLS) - bare,
           "system_plus_tools": _count(args.model, key, system=prompts.SYSTEM_PROMPT, tools=TOOLS) - bare,
           "per_tool": {t.name: _count(args.model, key, tools=[t]) - bare for t in TOOLS}}
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
