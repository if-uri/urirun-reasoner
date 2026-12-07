# Author: Tom Sapletta · Part of the ifURI solution.
"""Contract binding, semantic-v1 NL compiler, and fail-closed executor verification tests."""
from __future__ import annotations

import json
import re

import pytest

from urirun_reasoner import (
    Context,
    ContractError,
    ContractRegistry,
    ContractSpec,
    NeedSpec,
    PlanExecutor,
    cli,
    compile_nl,
    execute_plan,
    intent,
    needs,
    planner,
    resolve_prompt,
    verify_plan,
    verify_step,
)

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def test_compile_nl_abstain_on_unknown_and_ambiguous_inputs():
    unknown = compile_nl("zrób coś zupełnie nieokreślonego")
    assert unknown["status"] == "unsupported"
    assert unknown["resolved"] is False
    assert unknown["need"] is None
    assert unknown["compilation_executes"] is False

    ambiguous = compile_nl("utwórz dokument oraz arkusz kalkulacyjny")
    assert ambiguous["status"] == "clarify"
    assert ambiguous["resolved"] is False
    assert ambiguous["need"] is None
    assert set(ambiguous["candidates"]) == {"office.document.create", "office.spreadsheet.create"}
    assert ambiguous["compilation_executes"] is False

    # Legacy classify also abstains on ambiguous input
    assert intent.classify("utwórz dokument oraz arkusz kalkulacyjny") is None


def test_compile_nl_diacritics_and_pinned_shared_compiler():
    # Folded ASCII matches Polish rule deterministically
    res = compile_nl("napisz artykul w biurze")
    assert res["status"] == "ok" and res["need"] == "office.document.create"
    assert res["profile"] == "semantic-v1"
    assert res["schema"] == "wellmanifest.nl-plan/v1"

    # Pinned injected compiler can map novel phrasing to a known need id only
    ctx = Context(node="laptop", node_served=["sheet://laptop/workbook/command/write"])
    plan = resolve_prompt(
        "prepare quarterly numbers",
        ctx,
        compiler=lambda _: {"status": "ok", "need_id": "office.spreadsheet.create", "arguments": {"title": "Q4"}},
    )
    assert plan["resolved"] is True
    assert plan["status"] == "ok"
    assert plan["need"] == "office.spreadsheet.create"
    assert plan["steps"][0]["arguments"] == {"title": "Q4"}

    # Injected compiler returning an unknown need abstains fail-closed
    bad_plan = resolve_prompt("something novel", ctx, compiler=lambda _: "invented.unknown.need")
    assert bad_plan["resolved"] is False
    assert bad_plan["status"] == "unsupported"


def test_resolved_plan_carries_contract_digests_args_outputs_and_effects():
    ctx = Context(
        node="lenovo",
        node_served=[],
        host_served=[],
        installable={"sheet"},
        can_manage=True,
    )
    plan = resolve_prompt("stwórz arkusz z danymi", ctx, arguments={"path": "/tmp/q4.xlsx"})
    assert plan["resolved"] is True
    assert plan["strategy"] == "install_then_run"
    assert plan["schema"] == "wellmanifest.nl-plan/v1"
    assert plan["profile"] == "semantic-v1"
    assert plan["compilation_executes"] is False
    assert _SHA256_RE.match(plan["planDigest"])
    assert set(plan["effects"]) >= {"write", "execute"}
    assert "artifact://*/documents/*.xlsx" in plan["requiredOutputs"]
    for step in plan["steps"]:
        uri = step["uri"]
        assert _SHA256_RE.match(step["contractDigest"])
        assert plan["contractDigests"][uri] == step["contractDigest"]
        assert step["effects"]
        assert isinstance(step["arguments"], dict)
        assert step["requiredOutputs"]

    # Preserves can_manage=False and allow_gui=False boundary
    blocked = resolve_prompt(
        "stwórz arkusz z danymi",
        Context(node="lenovo", can_manage=False, allow_gui=False),
    )
    assert blocked["resolved"] is False and blocked["status"] == "blocked"
    assert "install" in blocked["tried"] and "gui" in blocked["tried"]


def test_planner_rejects_unregistered_uri_and_invalid_arguments():
    unregistered_need = NeedSpec(
        id="custom.unknown",
        goal="Run unknown op",
        preferred_capabilities=("screen.capture",),
    )
    empty_reg = ContractRegistry()
    blocked = planner.resolve(
        unregistered_need,
        Context(node="laptop", node_served=["screen://laptop/screen/query/capture"]),
        registry=empty_reg,
    )
    assert blocked["resolved"] is False
    assert blocked["code"] == "unregistered_uri"

    # Invalid argument against capture schema (additionalProperties=False)
    invalid_args_plan = resolve_prompt(
        "zrób zrzut ekranu",
        Context(node="laptop", node_served=["screen://laptop/screen/query/capture"]),
        arguments={"format": "bmp"},
    )
    assert invalid_args_plan["resolved"] is False
    assert invalid_args_plan["code"] == "invalid_arguments"


def test_executor_verifies_every_step_and_rejects_stale_or_unregistered_calls():
    ctx = Context(node="laptop", node_served=["sheet://laptop/workbook/command/write"])
    plan = resolve_prompt("stwórz arkusz z danymi", ctx, arguments={"title": "Budget"})
    assert verify_plan(plan)["ok"] is True

    calls: list[str] = []
    receipt = execute_plan(plan, lambda step: calls.append(step["uri"]) or {"written": True})
    assert receipt["ok"] is True
    assert receipt["outcome"] == "completed"
    assert calls == ["sheet://laptop/workbook/command/write"]

    # Stale contract digest is rejected before calling handler
    stale_plan = json.loads(json.dumps(plan))
    stale_plan["steps"][0]["contractDigest"] = "0" * 64
    stale_calls: list[str] = []
    stale_receipt = PlanExecutor().execute(stale_plan, lambda s: stale_calls.append(s["uri"]))
    assert stale_receipt["ok"] is False
    assert stale_calls == []

    # Step-level check against an upgraded registry also catches stale digest
    newer_reg = ContractRegistry.with_defaults()
    newer_reg.register(
        ContractSpec(
            "sheet://{node}/workbook/command/write",
            ("write", "execute"),
            {"type": "object", "additionalProperties": True},
            ("artifact://*/documents/*.xlsx",),
        )
    )
    step_check = verify_step(plan["steps"][0], registry=newer_reg)
    assert step_check["ok"] is False and step_check["code"] == "stale_contract_digest"
    upgraded_calls: list[str] = []
    upgraded_receipt = execute_plan(plan, lambda s: upgraded_calls.append(s["uri"]), registry=newer_reg)
    assert upgraded_receipt["ok"] is False and upgraded_receipt["code"] == "stale_contract_digest"
    assert upgraded_calls == []

    # Unregistered URI step rejected with zero handler invocations
    unknown_step_check = verify_step({"uri": "rogue://host/op/command/run", "contractDigest": "a" * 64})
    assert unknown_step_check["ok"] is False and unknown_step_check["code"] == "unregistered_uri"

    # Disallowed effect blocked cleanly before execution
    ro_calls: list[str] = []
    ro_receipt = execute_plan(
        plan,
        lambda s: ro_calls.append(s["uri"]),
        allowed_effects={"read"},
    )
    assert ro_receipt["ok"] is False and ro_receipt["code"] == "effect_not_permitted"
    assert ro_calls == []


def test_executor_enforces_approval_gates_and_cli_verify(capsys):
    reg = ContractRegistry.with_defaults()
    draft_step = reg.bind_step({"uri": "fs://host/file/command/write", "arguments": {"path": "/tmp/post.md"}})
    gate_step = reg.bind_step({
        "uri": "approval://human/action/command/review",
        "for": "gate",
        "reason": "public publication requires human approval",
        "reviews": "linkedin://user/post/command/publish",
    })
    pub_step = reg.bind_step({"uri": "linkedin://user/post/command/publish", "gate": "required"})
    gated_plan = {
        "schema": "wellmanifest.nl-plan/v1",
        "profile": "semantic-v1",
        "status": "ok",
        "resolved": True,
        "need": "social.publish",
        "steps": [draft_step, gate_step, pub_step],
        "effects": ["write", "read", "network", "execute"],
        "requiredOutputs": [],
        "contractDigests": {s["uri"]: s["contractDigest"] for s in (draft_step, gate_step, pub_step)},
    }

    # Without approval: draft runs, then halts cleanly at approval://human/... before publish!
    calls_no_approval: list[str] = []
    blocked = execute_plan(gated_plan, lambda s: calls_no_approval.append(s["uri"]) or {"ok": True}, registry=reg)
    assert blocked["ok"] is False
    assert blocked["outcome"] == "blocked"
    assert blocked["code"] == "approval_required"
    assert calls_no_approval == ["fs://host/file/command/write"]

    # With explicit human approval for the publish URI: completes cleanly
    calls_approved: list[str] = []
    completed = execute_plan(
        gated_plan,
        lambda s: calls_approved.append(s["uri"]) or {"ok": True},
        registry=reg,
        approvals={"linkedin://user/post/command/publish"},
    )
    assert completed["ok"] is True and completed["outcome"] == "completed"
    assert calls_approved == ["fs://host/file/command/write", "linkedin://user/post/command/publish"]

    # Ungated risky plan is rejected outright by verify_plan
    bare_risky = {
        "resolved": True,
        "status": "ok",
        "steps": [reg.bind_step({"uri": "linkedin://user/post/command/publish"})],
    }
    bare_check = verify_plan(bare_risky, registry=reg)
    assert bare_check["ok"] is False and bare_check["code"] == "ungated_risk"

    # CLI --verify outputs valid verified plan JSON
    rc = cli.main(["stwórz arkusz z danymi", "--node", "laptop", "--node-served", "sheet://laptop/workbook/command/write", "--verify"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["resolved"] is True and out["verification"]["ok"] is True
