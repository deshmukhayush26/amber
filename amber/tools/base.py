"""Tool specification, result envelope and argument validation."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Callable, Literal

from jsonschema import Draft7Validator

Effect = Literal["none", "reversible", "irreversible", "control"]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict
    effect: Effect
    fn: Callable[[dict, str | None], dict] | None = None
    specialist: bool = False  # output must pass specialist validation


class ToolRegistry:
    def __init__(self, specs: list[ToolSpec]):
        self._specs = {s.name: s for s in specs}

    def get(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def names(self) -> list[str]:
        return list(self._specs)

    def llm_specs(self) -> list[dict]:
        return [{"name": s.name, "description": s.description, "input_schema": s.input_schema}
                for s in self._specs.values()]


def ok(data: Any, sources: list[str] | None = None, confidence: float | None = None, **meta) -> dict:
    env = {"ok": True, "data": data, "sources": sorted(set(sources or [])), "meta": {"data_origin": "synthetic", **meta}}
    if confidence is not None:
        env["confidence"] = confidence
    return env


def fail(code: str, message: str, **extra) -> dict:
    return {"ok": False, "error": {"code": code, "message": message, **extra}, "sources": []}


def validate_args(spec: ToolSpec, args: Any) -> list[str]:
    if not isinstance(args, dict):
        return ["arguments must be a JSON object"]
    return [f"{'/'.join(map(str, e.path)) or 'arguments'}: {e.message}"
            for e in Draft7Validator(spec.input_schema).iter_errors(args)]


def semantic_key(tool: str, args: dict) -> str:
    """Identity of an action by content. Two identical irreversible actions in one job are duplicates."""
    return hashlib.sha256(f"{tool}:{json.dumps(args, sort_keys=True)}".encode()).hexdigest()[:24]
