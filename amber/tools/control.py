"""Control tools. They steer the job itself and are executed by the runtime, not a function."""
from __future__ import annotations

from .base import ToolSpec

CONTROL_TOOLS = {"wait_for_events", "ask_human", "submit_report"}

REPORT_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string", "minLength": 1},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "finding": {"type": "string", "minLength": 1},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    "sources": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                },
                "required": ["id", "finding", "confidence", "sources"],
                "additionalProperties": False,
            },
        },
        "needs_human": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"question": {"type": "string"}, "reason": {"type": "string"}, "ref": {"type": "string"}},
                "required": ["question", "reason"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["summary", "items", "needs_human"],
    "additionalProperties": False,
}


def make_control_tools() -> list[ToolSpec]:
    return [
        ToolSpec("wait_for_events",
                 "Pause the job until something changes: a vendor reply, a human approval or answer, or a timer. "
                 "Call this ALONE when you are blocked. Set wake_after_days to also wake on a timer "
                 "(for example to follow up if nobody replies). Returns the new notifications.",
                 {"type": "object", "properties": {"reason": {"type": "string"},
                                                   "wake_after_days": {"type": "integer", "minimum": 1, "maximum": 30}},
                  "required": ["reason"], "additionalProperties": False}, "control"),
        ToolSpec("ask_human",
                 "Ask the human a question when you are unsure, a source is ambiguous, or a decision is not yours to make. "
                 "Call this ALONE. The answer arrives later through wait_for_events.",
                 {"type": "object", "properties": {"question": {"type": "string"},
                                                   "related_submittal": {"type": "string"}},
                  "required": ["question"], "additionalProperties": False}, "control"),
        ToolSpec("submit_report",
                 "Finish the job. Call this ALONE. Every item needs a confidence in [0,1] and sources copied exactly from "
                 "the `sources` arrays that tools returned in this job. Sources you did not receive are rejected. "
                 "List anything you are unsure about in needs_human.",
                 {"type": "object", "properties": {"report": REPORT_SCHEMA}, "required": ["report"],
                  "additionalProperties": False}, "control"),
    ]
