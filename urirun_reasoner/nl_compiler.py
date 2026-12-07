# Author: Tom Sapletta · Part of the ifURI solution.
"""Deterministic semantic NL compiler front-end aligned with semantic-v1.

Rule-based multilingual normalization compiles unambiguous natural language to
a known NeedSpec identifier. Unknown or ambiguous natural-language prompts
abstain cleanly (``unsupported`` or ``clarify``) rather than guessing or
triggering execution. An optional external pinned compiler callable may be
injected, but its output is always validated locally against registered needs
and never grants authority or chooses execution strategies.
"""
from __future__ import annotations

import unicodedata
from typing import Any, Callable

from . import contracts as _contracts
from . import needs as _needs

SharedCompiler = Callable[[str], str | dict[str, Any] | None]

DEFAULT_COMPILER_PIN = "nl-uri-dsl-llm:semantic-v1@1.0"

_PL_MAP = str.maketrans("ąćęłńóśźż", "acelnoszz")

# Folded ASCII keyword tuples mapped deterministically to catalog need IDs.
_RULES: list[tuple[tuple[str, ...], str]] = [
    (("arkusz", "spreadsheet", "xlsx", "excel", "tabela"), "office.spreadsheet.create"),
    (
        (
            "dokument", "document", "artykul", "article", "biuro", "office",
            "notatk", "pismo", "edytor", "editor", "napisz", "write",
            "libreoffice", "onlyoffice", "faktur", "invoice",
        ),
        "office.document.create",
    ),
    (("zrzut", "screenshot", "ekran", "screen capture", "capture"), "desktop.screenshot"),
]


def _fold(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", (text or "").lower())
    stripped = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return stripped.translate(_PL_MAP)


def _rule_candidates(prompt: str) -> list[str]:
    low = (prompt or "").lower()
    folded = _fold(prompt)
    matched: list[str] = []
    for keywords, need_id in _RULES:
        if any(k in low or k in folded for k in keywords) and _needs.get(need_id) is not None:
            matched.append(need_id)
    return matched


def compile_nl(
    prompt: str,
    *,
    compiler: SharedCompiler | None = None,
    compiler_pin: str = DEFAULT_COMPILER_PIN,
) -> dict[str, Any]:
    """Compile natural language into a wellmanifest.nl-plan/v1 compilation envelope.

    Guarantees ``compilation_executes=False`` and abstains on unknown or
    ambiguous input.
    """
    base: dict[str, Any] = {
        "schema": _contracts.NL_PLAN_ENVELOPE,
        "profile": _contracts.SEMANTIC_PROFILE_ID,
        "normative_source": _contracts.NORMATIVE_SOURCE,
        "compiler_pin": compiler_pin,
        "compilation_executes": False,
        "lexical_admission": False,
        "prompt": prompt,
    }
    text = (prompt or "").strip()
    if not text:
        return {
            **base,
            "status": "unsupported",
            "resolved": False,
            "need": None,
            "candidates": [],
            "arguments": {},
            "reason": "empty natural-language request",
        }

    candidates = _rule_candidates(text)
    if len(candidates) > 1:
        return {
            **base,
            "status": "clarify",
            "resolved": False,
            "need": None,
            "candidates": candidates,
            "arguments": {},
            "reason": f"ambiguous natural-language request matches multiple needs: {', '.join(candidates)}",
        }
    if len(candidates) == 1:
        need = _needs.get(candidates[0])
        assert need is not None
        return {
            **base,
            "status": "ok",
            "resolved": True,
            "need": need.id,
            "need_spec": need,
            "candidates": [need.id],
            "arguments": {},
            "requiredOutputs": list(need.required_outputs),
        }

    if compiler is not None:
        try:
            reply = compiler(prompt)
        except Exception:  # noqa: BLE001 - failed fallback must abstain cleanly
            reply = None
        if isinstance(reply, str):
            clean_id = reply.strip().strip('"')
            need = _needs.get(clean_id)
            if need is not None:
                return {
                    **base,
                    "status": "ok",
                    "resolved": True,
                    "need": need.id,
                    "need_spec": need,
                    "candidates": [need.id],
                    "arguments": {},
                    "requiredOutputs": list(need.required_outputs),
                }
        elif isinstance(reply, dict):
            req_status = str(reply.get("status") or "").lower()
            raw_candidates = [str(c) for c in (reply.get("candidates") or []) if _needs.get(str(c))]
            if req_status == "clarify" or len(raw_candidates) > 1:
                return {
                    **base,
                    "status": "clarify",
                    "resolved": False,
                    "need": None,
                    "candidates": raw_candidates,
                    "arguments": {},
                    "reason": str(reply.get("reason") or "ambiguous compiled intent"),
                }
            need_id = str(reply.get("need") or reply.get("need_id") or "").strip()
            need = _needs.get(need_id)
            if req_status in ("", "ok") and need is not None:
                args = reply.get("arguments")
                if args is not None and not isinstance(args, dict):
                    return {
                        **base,
                        "status": "unsupported",
                        "resolved": False,
                        "need": None,
                        "candidates": [],
                        "arguments": {},
                        "reason": "compiled arguments must be a JSON object",
                    }
                return {
                    **base,
                    "status": "ok",
                    "resolved": True,
                    "need": need.id,
                    "need_spec": need,
                    "candidates": [need.id],
                    "arguments": dict(args or {}),
                    "requiredOutputs": list(need.required_outputs),
                }

    return {
        **base,
        "status": "unsupported",
        "resolved": False,
        "need": None,
        "candidates": [],
        "arguments": {},
        "reason": f"could not classify intent: {prompt!r}",
    }
