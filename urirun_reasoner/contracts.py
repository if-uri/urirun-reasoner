# Author: Tom Sapletta · Part of the ifURI solution.
"""Contract registry and schema verification for registered URI operations."""
from __future__ import annotations

import fnmatch
import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

SEMANTIC_PROFILE_ID = "semantic-v1"
NL_PLAN_ENVELOPE = "wellmanifest.nl-plan/v1"
EXCHANGE_ENVELOPE = "wellmanifest.process-exchange/v1"
NORMATIVE_SOURCE = "wellmanifest/nl-dsl-llm:spec/SEMANTIC_NL_PLAN.md"
ALLOWED_EFFECTS = ("read", "write", "execute", "network")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_URI_RE = re.compile(r"^[a-z][a-z0-9+.-]*://[^\s?#]+$")


class ContractError(ValueError):
    """Raised when a URI step violates its registered contract or schema."""

    def __init__(self, message: str, *, code: str = "contract_violation"):
        super().__init__(message)
        self.code = code


def canonical_digest(payload: Any) -> str:
    """Return a deterministic lowercase SHA-256 hex digest for JSON-compatible data."""
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    return True


def validate_arguments(schema: dict[str, Any], arguments: dict[str, Any] | None) -> dict[str, Any]:
    """Validate step arguments against a bounded JSON-Schema-like object schema."""
    args = {} if arguments is None else arguments
    if not isinstance(args, dict):
        raise ContractError("step arguments must be a JSON object", code="invalid_arguments")

    props = schema.get("properties") or {}
    required = schema.get("required") or []
    for req_key in required:
        if req_key not in args or args[req_key] is None:
            raise ContractError(f"missing required argument: {req_key}", code="invalid_arguments")

    if schema.get("additionalProperties") is False:
        unknown = sorted(k for k in args if k not in props)
        if unknown:
            raise ContractError(f"unexpected argument(s): {', '.join(unknown)}", code="invalid_arguments")

    for key, value in args.items():
        spec = props.get(key)
        if not isinstance(spec, dict):
            continue
        expected_type = spec.get("type")
        if expected_type and not _matches_type(value, str(expected_type)):
            raise ContractError(f"argument {key!r} must have type {expected_type}", code="invalid_arguments")
        if "enum" in spec and value not in spec["enum"]:
            raise ContractError(f"argument {key!r} must be one of {spec['enum']!r}", code="invalid_arguments")
        if isinstance(value, str):
            if "minLength" in spec and len(value) < int(spec["minLength"]):
                raise ContractError(f"argument {key!r} shorter than minLength", code="invalid_arguments")
            if "maxLength" in spec and len(value) > int(spec["maxLength"]):
                raise ContractError(f"argument {key!r} exceeds maxLength", code="invalid_arguments")
            if "pattern" in spec and not re.search(str(spec["pattern"]), value):
                raise ContractError(f"argument {key!r} failed pattern validation", code="invalid_arguments")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in spec and value < spec["minimum"]:
                raise ContractError(f"argument {key!r} below minimum", code="invalid_arguments")
            if "maximum" in spec and value > spec["maximum"]:
                raise ContractError(f"argument {key!r} exceeds maximum", code="invalid_arguments")
    return dict(args)


@dataclass(frozen=True)
class ContractSpec:
    """Canonical operation contract bound to a URI pattern."""

    uri_pattern: str
    effects: tuple[str, ...]
    args_schema: dict[str, Any] = field(default_factory=lambda: {"type": "object", "additionalProperties": True})
    required_outputs: tuple[str, ...] = ()
    contract_digest: str = ""

    def __post_init__(self) -> None:
        if not self.effects or any(eff not in ALLOWED_EFFECTS for eff in self.effects):
            raise ContractError(f"invalid contract effects for {self.uri_pattern}: {self.effects!r}")
        if self.contract_digest:
            if not _SHA256_RE.match(self.contract_digest):
                raise ContractError(f"invalid contract digest: {self.contract_digest!r}")
        else:
            computed = canonical_digest({
                "uri_pattern": self.uri_pattern,
                "effects": list(self.effects),
                "args_schema": self.args_schema,
                "required_outputs": list(self.required_outputs),
            })
            object.__setattr__(self, "contract_digest", computed)


def _match_uri(pattern: str, uri: str) -> bool:
    if "://" not in pattern or "://" not in uri:
        return False
    p_scheme, p_rest = pattern.split("://", 1)
    u_scheme, u_rest = uri.split("://", 1)
    if p_scheme != u_scheme:
        return False
    p_tail = p_rest.replace("{node}", "*")
    return fnmatch.fnmatchcase(u_rest, p_tail)


def _default_contracts() -> list[ContractSpec]:
    path_arg_schema = {
        "type": "object",
        "additionalProperties": True,
        "properties": {
            "path": {"type": "string", "minLength": 1},
            "title": {"type": "string", "minLength": 1},
            "content": {"type": "string"},
            "note": {"type": "string"},
        },
    }
    capture_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "format": {"type": "string", "enum": ["png", "jpg", "webp"]},
            "region": {"type": "string", "minLength": 1},
        },
    }
    return [
        ContractSpec("document://{node}/document/command/create", ("write",), path_arg_schema, ("artifact://*/documents/*",)),
        ContractSpec("odt://{node}/document/command/create", ("write",), path_arg_schema, ("artifact://*/documents/*",)),
        ContractSpec("sheet://{node}/workbook/command/write", ("write",), path_arg_schema, ("artifact://*/documents/*.xlsx",)),
        ContractSpec("sheet://{node}/rows/command/write", ("write",), path_arg_schema, ("artifact://*/documents/*.xlsx",)),
        ContractSpec("xlsx://{node}/workbook/command/write", ("write",), path_arg_schema, ("artifact://*/documents/*.xlsx",)),
        ContractSpec("invoice://{node}/invoice/command/render", ("write",), path_arg_schema, ("artifact://*/documents/*",)),
        ContractSpec("invoice://{node}/document/command/build", ("write",), path_arg_schema, ("artifact://*/documents/*",)),
        ContractSpec("fs://{node}/file/command/write", ("write",), path_arg_schema, ("fs://*/file/query/stat",)),
        ContractSpec("browser://{node}/page/command/navigate", ("execute", "network"), {"type": "object", "additionalProperties": True, "properties": {"url": {"type": "string", "minLength": 1}}}, ()),
        ContractSpec("cdp://{node}/page/command/navigate", ("execute", "network"), {"type": "object", "additionalProperties": True, "properties": {"url": {"type": "string", "minLength": 1}}}, ()),
        ContractSpec("screen://{node}/screen/query/capture", ("read",), capture_schema, ("artifact://*/screenshots/*",)),
        ContractSpec("kvm://{node}/screen/query/capture", ("read",), capture_schema, ("artifact://*/screenshots/*",)),
        ContractSpec("view://{node}/screenshot/query/capture", ("read",), capture_schema, ("artifact://*/screenshots/*",)),
        ContractSpec(
            "node://{node}/connector/command/install",
            ("write", "execute"),
            {"type": "object", "required": ["id"], "additionalProperties": False, "properties": {"id": {"type": "string", "pattern": "^[a-z][a-z0-9-]{0,39}$"}}},
            (),
        ),
        ContractSpec("node://{node}/registry/command/rebuild", ("execute",), {"type": "object", "additionalProperties": False, "properties": {}}, ()),
        ContractSpec("node://{node}/runtime/command/restart", ("execute",), {"type": "object", "additionalProperties": False, "properties": {}}, ()),
        ContractSpec("node://{node}/smoke/command/run", ("execute",), {"type": "object", "additionalProperties": False, "properties": {}}, ()),
        ContractSpec(
            "approval://{node}/action/command/review",
            ("read",),
            {"type": "object", "additionalProperties": False, "properties": {"reason": {"type": "string"}, "reviews": {"type": "string", "minLength": 1}}},
            (),
        ),
        ContractSpec("linkedin://{node}/post/command/publish", ("network", "execute"), {"type": "object", "additionalProperties": True}, ()),
        ContractSpec("fiverr://{node}/order/command/pay", ("network", "execute"), {"type": "object", "additionalProperties": True}, ()),
        ContractSpec("email://{node}/message/command/send", ("network", "execute"), {"type": "object", "additionalProperties": True}, ()),
    ]


class ContractRegistry:
    """Authoritative registry of canonical URI contracts and pinned digests."""

    def __init__(self, contracts: list[ContractSpec] | None = None):
        self._contracts: list[ContractSpec] = []
        for spec in contracts or []:
            self.register(spec)

    @classmethod
    def with_defaults(cls) -> ContractRegistry:
        return cls(_default_contracts())

    def register(self, spec: ContractSpec) -> ContractSpec:
        self._contracts = [c for c in self._contracts if c.uri_pattern != spec.uri_pattern]
        self._contracts.append(spec)
        return spec

    def resolve_uri(self, uri: str) -> ContractSpec | None:
        if not isinstance(uri, str) or not _URI_RE.match(uri):
            return None
        for spec in self._contracts:
            if _match_uri(spec.uri_pattern, uri):
                return spec
        return None

    def bind_step(self, step: dict[str, Any], *, need_outputs: tuple[str, ...] = ()) -> dict[str, Any]:
        """Bind a plan step dict to its registered contract digest, validated args, and effects."""
        uri = str(step.get("uri") or "")
        spec = self.resolve_uri(uri)
        if spec is None:
            raise ContractError(f"unregistered or malformed URI operation: {uri!r}", code="unregistered_uri")

        raw_args = step.get("arguments")
        if raw_args is None:
            if step.get("for") == "gate":
                raw_args = {k: step[k] for k in ("reason", "reviews") if k in step}
            elif "payload" in step:
                raw_args = step["payload"]
            else:
                raw_args = {}
        validated_args = validate_arguments(spec.args_schema, raw_args)

        existing_digest = step.get("contractDigest")
        if existing_digest is not None and existing_digest != spec.contract_digest:
            raise ContractError(
                f"stale contract digest for {uri}: expected {spec.contract_digest}, got {existing_digest}",
                code="contract_digest_mismatch",
            )

        outputs = list(dict.fromkeys([*spec.required_outputs, *need_outputs]))
        bound = dict(step)
        bound["contractDigest"] = spec.contract_digest
        bound["effects"] = list(spec.effects)
        bound["arguments"] = validated_args
        bound["requiredOutputs"] = outputs
        return bound

    def registry_digest(self) -> str:
        return canonical_digest({spec.uri_pattern: spec.contract_digest for spec in self._contracts})


DEFAULT_REGISTRY = ContractRegistry.with_defaults()
