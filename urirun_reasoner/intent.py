# Author: Tom Sapletta · Part of the ifURI solution.
"""Intent classification — prompt → NeedSpec through the pinned NL compiler.

Most needs are recognizable deterministically by rule. Ambiguous or unknown
requests abstain (return ``None``) instead of guessing. An injected LLM/compiler
fallback resolves novel prompts to a known need id; it never invents URIs.
"""
from __future__ import annotations

from . import needs as _needs
from . import nl_compiler as _nl_compiler

Completer = _nl_compiler.SharedCompiler


def classify(prompt: str, llm: Completer | None = None) -> _needs.NeedSpec | None:
    """Return the unambiguous NeedSpec for a prompt, or abstain (``None``)."""
    compiled = _nl_compiler.compile_nl(prompt, compiler=llm)
    if compiled.get("status") != "ok":
        return None
    return compiled.get("need_spec") or _needs.get(str(compiled.get("need") or ""))
