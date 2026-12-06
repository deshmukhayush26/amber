from __future__ import annotations

from types import SimpleNamespace

from amber.agent.planner import Turn
from amber.agent.runtime import Agent
from amber.config import load_settings
from amber.sim_data import build_world


def fresh_agent(tmp_path, planner, seed=7) -> Agent:
    settings = load_settings(tmp_path)
    build_world(settings.world_db, seed)
    return Agent(settings, planner=planner)


class ScriptedPlanner:
    """Plays a fixed list of turns; each turn is a list of (tool, input). Used to test guardrails."""
    name = "scripted"

    def __init__(self, turns):
        self.turns, self.i = turns, 0

    def next_turn(self, job, messages, tools):
        if self.i >= len(self.turns):
            raise RuntimeError("script exhausted")
        calls = self.turns[self.i]
        self.i += 1
        return Turn([{"type": "tool_use", "id": f"s{self.i}-{n}", "name": name, "input": inp}
                     for n, (name, inp) in enumerate(calls)])


class FakeAnthropic:
    """Mimics anthropic.Anthropic().messages.create for LLMPlanner tests."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.requests.append(kw)
        blocks = self.responses.pop(0)
        content = [SimpleNamespace(**b) for b in blocks]
        return SimpleNamespace(content=content, usage=SimpleNamespace(input_tokens=120, output_tokens=40),
                               stop_reason="tool_use")


def text(t):
    return {"type": "text", "text": t}


def use(id_, name, **inp):
    return {"type": "tool_use", "id": id_, "name": name, "input": inp}
