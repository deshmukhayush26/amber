"""Offline test planner: replays a deterministic workflow against the ledger history."""
from __future__ import annotations

import json

from ..errors import ReplayDivergence
from .planner import Turn
from .workflows import Call, select_workflow


def history_pairs(messages: list[dict]) -> list[tuple[str, dict, dict]]:
    """(tool name, input, result envelope) for every completed tool call, in order."""
    results: dict[str, dict] = {}
    for m in messages:
        if m["role"] == "user" and isinstance(m["content"], list):
            for b in m["content"]:
                if b.get("type") == "tool_result":
                    results[b["tool_use_id"]] = json.loads(b["content"])
    pairs = []
    for m in messages:
        if m["role"] == "assistant":
            for b in m["content"]:
                if b["type"] == "tool_use" and b["id"] in results:
                    pairs.append((b["name"], b["input"], results[b["id"]]))
    return pairs


class OfflinePlanner:
    name = "offline"

    def next_turn(self, job: dict, messages: list[dict], tools: list[dict]) -> Turn:
        history = history_pairs(messages)
        gen = select_workflow(job["goal"])(job)
        i = 0
        try:
            step = next(gen)
            while True:
                if i < len(history):
                    name, inp, env = history[i]
                    if (step.name, step.input) != (name, inp):
                        raise ReplayDivergence(f"step {i}: workflow wants {step.name}, history has {name}")
                    i += 1
                    step = gen.send(env)
                else:
                    return Turn(self._turn(step.why, step.name, step.input, i))
        except StopIteration as done:
            if i != len(history):
                raise ReplayDivergence("workflow finished but history has extra calls")
            return Turn(self._turn("All work is complete; submitting the verified report.",
                                   "submit_report", {"report": done.value}, i))

    @staticmethod
    def _turn(why: str, name: str, inp: dict, n: int) -> list[dict]:
        blocks = [{"type": "text", "text": why}] if why else []
        blocks.append({"type": "tool_use", "id": f"call-{n + 1}", "name": name, "input": inp})
        return blocks
