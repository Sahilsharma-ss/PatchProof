"""
Logic Agent (L2): finds logic and control-flow bugs that a pull request introduces or exposes, with evidence.

    agent.py     the reasoning loop (turns, submission, soft budget, partial results)
    tools.py     read-only retrieval tools over the pinned PR and base, validation, de-duplication, bounded results
    evidence.py  what the model was shown, and the mechanical check of a finding's quotes against it
    schemas.py   the submit_review schema and the stored finding (always SUSPECTED)
    prompts.py   the versioned system prompt and the loop's messages
"""
from .agent import LogicAgent

__all__ = ["LogicAgent"]
