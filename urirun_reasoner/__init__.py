# Author: Tom Sapletta · https://tom.sapletta.com
# Part of the ifURI solution.
"""urirun-reasoner — intent → need → capability → contract-bound URI plan, headless-first.

Model the GOAL, not the app. A missing GUI editor is one blocked method in a graph, not
the end of the road: the reasoner reframes "test office" into "produce a document
artifact" and resolves it through the cheapest feasible URI path (served route → host
fallback → install connector → GUI last). Deterministic core; LLM only where rules can't.
"""
from __future__ import annotations

from typing import Any

from . import capabilities, contracts, executor, gates, intent, needs, nl_compiler, planner
from .contracts import ContractError, ContractRegistry, ContractSpec
from .executor import PlanExecutor, execute_plan, verify_plan, verify_step
from .needs import NeedSpec
from .nl_compiler import compile_nl
from .planner import Context, resolve

__all__ = [
    "capabilities",
    "contracts",
    "executor",
    "gates",
    "intent",
    "needs",
    "nl_compiler",
    "planner",
    "ContractError",
    "ContractRegistry",
    "ContractSpec",
    "NeedSpec",
    "Context",
    "PlanExecutor",
    "compile_nl",
    "execute_plan",
    "resolve",
    "resolve_prompt",
    "verify_plan",
    "verify_step",
]


def resolve_prompt(
    prompt: str,
    ctx: Context,
    *,
    llm=None,
    compiler=None,
    registry: ContractRegistry | None = None,
    arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compile natural language via semantic-v1, then resolve deterministically to a contract-bound URI plan."""
    compiled = compile_nl(prompt, compiler=compiler or llm)
    if compiled.get("status") != "ok":
        return {
            "schema": compiled["schema"],
            "profile": compiled["profile"],
            "compiler_pin": compiled["compiler_pin"],
            "compilation_executes": False,
            "status": compiled["status"],
            "resolved": False,
            "need": None,
            "candidates": compiled.get("candidates", []),
            "reason": compiled.get("reason", f"could not classify intent: {prompt!r}"),
        }

    need = compiled["need_spec"]
    merged_args = {**dict(compiled.get("arguments") or {}), **dict(arguments or {})}
    plan = resolve(need, ctx, registry=registry, arguments=merged_args or None)
    plan["compiler_pin"] = compiled["compiler_pin"]
    plan["goal"] = need.goal
    return plan
