# Author: Tom Sapletta · Part of the ifURI solution.
"""Fail-closed plan and step executor verifying contracts, digests, and gates."""
from __future__ import annotations

from typing import Any, Callable, Iterable

from . import contracts as _contracts
from . import gates as _gates

StepHandler = Callable[[dict[str, Any]], dict[str, Any] | Any]


def compute_plan_digest(plan: dict[str, Any]) -> str:
    """Compute a deterministic digest binding strategy, need, postcondition, and bound steps."""
    canonical_steps = [
        {
            "uri": step.get("uri"),
            "contractDigest": step.get("contractDigest"),
            "effects": list(step.get("effects") or []),
            "arguments": step.get("arguments") if "arguments" in step else step.get("payload", {}),
            "requiredOutputs": list(step.get("requiredOutputs") or []),
            "gate": step.get("gate"),
            "reviews": step.get("reviews"),
        }
        for step in (plan.get("steps") or [])
    ]
    return _contracts.canonical_digest({
        "need": plan.get("need"),
        "strategy": plan.get("strategy"),
        "requiredOutputs": list(plan.get("requiredOutputs") or []),
        "steps": canonical_steps,
    })


def verify_step(
    step: dict[str, Any],
    *,
    registry: _contracts.ContractRegistry | None = None,
    allowed_effects: Iterable[str] | None = None,
    approved_uris: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Revalidate a single plan step against the live contract registry."""
    reg = registry or _contracts.DEFAULT_REGISTRY
    uri = str(step.get("uri") or "")
    spec = reg.resolve_uri(uri)
    if spec is None:
        return {"ok": False, "uri": uri, "code": "unregistered_uri", "reason": f"unregistered URI contract: {uri!r}"}

    digest = step.get("contractDigest")
    if not digest:
        return {"ok": False, "uri": uri, "code": "missing_contract_digest", "reason": f"missing contractDigest for {uri!r}"}
    if digest != spec.contract_digest:
        return {
            "ok": False,
            "uri": uri,
            "code": "stale_contract_digest",
            "reason": f"stale contractDigest for {uri!r}: expected {spec.contract_digest}, got {digest}",
        }

    raw_args = step.get("arguments")
    if raw_args is None:
        if step.get("for") == "gate":
            raw_args = {k: step[k] for k in ("reason", "reviews") if k in step}
        elif "payload" in step:
            raw_args = step["payload"]
        else:
            raw_args = {}
    try:
        validated_args = _contracts.validate_arguments(spec.args_schema, raw_args)
    except _contracts.ContractError as exc:
        return {"ok": False, "uri": uri, "code": exc.code, "reason": str(exc)}

    declared_effects = list(step.get("effects") or spec.effects)
    if set(declared_effects) != set(spec.effects):
        return {
            "ok": False,
            "uri": uri,
            "code": "effect_mismatch",
            "reason": f"step effects {declared_effects!r} do not match contract effects {list(spec.effects)!r}",
        }
    if allowed_effects is not None:
        permitted = set(allowed_effects)
        disallowed = [eff for eff in spec.effects if eff not in permitted]
        if disallowed:
            return {
                "ok": False,
                "uri": uri,
                "code": "effect_not_permitted",
                "reason": f"disallowed effect(s) {disallowed!r} for {uri!r}",
            }

    needs_gate = bool(_gates.gate_for(uri) or step.get("gate") == "required")
    if needs_gate:
        approved = set(approved_uris or ())
        if uri not in approved:
            return {
                "ok": False,
                "uri": uri,
                "code": "approval_required",
                "reason": _gates.gate_for(uri) or "human approval required before gated execution",
            }

    return {
        "ok": True,
        "uri": uri,
        "contractDigest": spec.contract_digest,
        "effects": list(spec.effects),
        "arguments": validated_args,
    }


def verify_plan(
    plan: dict[str, Any],
    *,
    registry: _contracts.ContractRegistry | None = None,
    allowed_effects: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Static verification of a complete resolved plan before execution begins."""
    if not plan.get("resolved"):
        status = str(plan.get("status") or "blocked")
        return {
            "ok": False,
            "code": status,
            "reason": str(plan.get("reason") or "plan did not resolve cleanly"),
        }

    steps = list(plan.get("steps") or [])
    if not steps:
        return {"ok": False, "code": "empty_plan", "reason": "resolved plan contains zero executable steps"}

    expected_plan_digest = plan.get("planDigest")
    if expected_plan_digest is not None and expected_plan_digest != compute_plan_digest(plan):
        return {"ok": False, "code": "plan_digest_mismatch", "reason": "plan digest does not match step bindings"}

    ungated = _gates.has_ungated_risk(steps)
    if ungated:
        return {
            "ok": False,
            "code": "ungated_risk",
            "reason": f"ungated risky operation(s): {', '.join(ungated)}",
        }

    reg = registry or _contracts.DEFAULT_REGISTRY
    for idx, step in enumerate(steps):
        # Runtime approvals are checked dynamically at gate boundaries; verify contracts/args/effects here.
        uri = str(step.get("uri") or "")
        check = verify_step(
            step,
            registry=reg,
            allowed_effects=allowed_effects,
            approved_uris={uri} if (_gates.gate_for(uri) or step.get("gate") == "required") else None,
        )
        if not check["ok"]:
            return {"ok": False, "stepIndex": idx, **check}

    return {
        "ok": True,
        "planDigest": expected_plan_digest or compute_plan_digest(plan),
        "stepCount": len(steps),
    }


class PlanExecutor:
    """Verify every URI step against current contracts before invoking ``handler``."""

    def __init__(
        self,
        *,
        registry: _contracts.ContractRegistry | None = None,
        allowed_effects: Iterable[str] | None = None,
    ):
        self.registry = registry or _contracts.DEFAULT_REGISTRY
        self.allowed_effects = tuple(allowed_effects) if allowed_effects is not None else None

    def execute(
        self,
        plan: dict[str, Any],
        handler: StepHandler,
        *,
        approvals: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        static_check = verify_plan(plan, registry=self.registry, allowed_effects=self.allowed_effects)
        base_receipt: dict[str, Any] = {
            "schema": _contracts.EXCHANGE_ENVELOPE,
            "kind": "result",
            "profile": _contracts.SEMANTIC_PROFILE_ID,
            "need": plan.get("need"),
            "planDigest": plan.get("planDigest"),
            "contractDigests": dict(plan.get("contractDigests") or {}),
            "effects": list(plan.get("effects") or []),
            "requiredOutputs": list(plan.get("requiredOutputs") or []),
        }
        if not static_check["ok"]:
            status = str(plan.get("status") or "failed")
            outcome = status if status in ("clarify", "unsupported", "blocked") else "failed"
            return {
                **base_receipt,
                "ok": False,
                "outcome": outcome,
                "code": static_check["code"],
                "reason": static_check["reason"],
                "stepResults": [],
                "outputs": [],
            }

        explicit_approvals = set(approvals or ())
        granted_runtime_approvals: set[str] = set()
        step_results: list[dict[str, Any]] = []
        outputs: list[Any] = []

        for idx, step in enumerate(plan.get("steps") or []):
            uri = str(step.get("uri") or "")
            if uri.startswith("approval://"):
                check = verify_step(step, registry=self.registry, allowed_effects=self.allowed_effects)
                if not check["ok"]:
                    return {
                        **base_receipt,
                        "ok": False,
                        "outcome": "failed",
                        "code": check["code"],
                        "reason": check["reason"],
                        "stepResults": step_results,
                        "outputs": outputs,
                    }
                target_uri = str(step.get("reviews") or step.get("arguments", {}).get("reviews") or "")
                if target_uri not in explicit_approvals:
                    step_results.append({"stepIndex": idx, "uri": uri, "status": "blocked", "reviews": target_uri})
                    return {
                        **base_receipt,
                        "ok": False,
                        "outcome": "blocked",
                        "code": "approval_required",
                        "reason": f"human approval required for {target_uri}",
                        "stepResults": step_results,
                        "outputs": outputs,
                    }
                granted_runtime_approvals.add(target_uri)
                step_results.append({"stepIndex": idx, "uri": uri, "status": "approved", "reviews": target_uri})
                continue

            check = verify_step(
                step,
                registry=self.registry,
                allowed_effects=self.allowed_effects,
                approved_uris=granted_runtime_approvals,
            )
            if not check["ok"]:
                outcome = "blocked" if check["code"] == "approval_required" else "failed"
                return {
                    **base_receipt,
                    "ok": False,
                    "outcome": outcome,
                    "code": check["code"],
                    "reason": check["reason"],
                    "stepResults": step_results,
                    "outputs": outputs,
                }

            try:
                raw_out = handler(dict(step))
            except Exception as exc:  # noqa: BLE001 - capture execution failures in receipt
                step_results.append({"stepIndex": idx, "uri": uri, "status": "failed", "error": str(exc)})
                return {
                    **base_receipt,
                    "ok": False,
                    "outcome": "failed",
                    "code": "step_execution_error",
                    "reason": str(exc),
                    "stepResults": step_results,
                    "outputs": outputs,
                }

            if isinstance(raw_out, dict) and raw_out.get("ok") is False:
                reason = str(raw_out.get("reason") or raw_out.get("error") or f"step failed: {uri}")
                step_results.append({"stepIndex": idx, "uri": uri, "status": "failed", "result": raw_out})
                return {
                    **base_receipt,
                    "ok": False,
                    "outcome": "failed",
                    "code": "step_execution_failed",
                    "reason": reason,
                    "stepResults": step_results,
                    "outputs": outputs,
                }

            step_results.append({
                "stepIndex": idx,
                "uri": uri,
                "status": "completed",
                "contractDigest": check["contractDigest"],
                "effects": check["effects"],
                "result": raw_out,
            })
            if raw_out is not None:
                outputs.append(raw_out)

        return {
            **base_receipt,
            "ok": True,
            "outcome": "completed",
            "stepResults": step_results,
            "outputs": outputs,
        }


def execute_plan(
    plan: dict[str, Any],
    handler: StepHandler,
    *,
    registry: _contracts.ContractRegistry | None = None,
    allowed_effects: Iterable[str] | None = None,
    approvals: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Verify every step against ``registry`` and run ``handler`` step-by-step."""
    return PlanExecutor(registry=registry, allowed_effects=allowed_effects).execute(
        plan,
        handler,
        approvals=approvals,
    )
