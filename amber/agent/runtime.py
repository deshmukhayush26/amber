"""The Amber runtime: runs jobs, pauses them, resumes them, and never repeats itself.

Durability model
----------------
After every model turn and every batch of tool results the full conversation is checkpointed
to the ledger. On restart the runtime looks at the tail of the history:
  * a tool call without a result  -> run it again (writes are idempotent, so this is safe)
  * a wait_for_events call        -> resume only if something has changed
  * a finished turn               -> ask the planner for the next one
"""
from __future__ import annotations

import json

from ..config import Settings, load_settings
from ..ledger import TERMINAL, Ledger
from ..tools import CONTROL_TOOLS, build_registry
from ..tools.base import fail, ok
from ..world import World
from .executor import Executor
from .hooks import CrashHooks
from .planner import Planner, make_planner
from .report import check_report, finalize_report


def tool_uses(content) -> list[dict]:
    if not isinstance(content, list):
        return []
    return [{"id": b["id"], "name": b["name"], "input": b["input"]} for b in content if b["type"] == "tool_use"]


def unresolved_calls(messages: list[dict]) -> list[dict] | None:
    """Tool calls in the last assistant message that have no result yet, or None."""
    last = messages[-1]
    if last["role"] != "assistant":
        return None
    calls = tool_uses(last["content"])
    return calls or None


class Agent:
    def __init__(self, settings: Settings | None = None, planner: Planner | None = None,
                 hooks: CrashHooks | None = None, planner_kind: str | None = None):
        self.settings = settings or load_settings()
        self.world = World(self.settings.world_db)
        self.ledger = Ledger(self.settings.ledger_db)
        self.registry = build_registry(self.world)
        self.hooks = hooks or CrashHooks()
        self.executor = Executor(self.world, self.ledger, self.registry, self.settings, self.hooks)
        self._planner_arg, self._planner_kind = planner, planner_kind
        self._planners: dict[str, Planner] = {}

    # A job always keeps the planner it started with: replaying history with a different planner
    # would be meaningless. New jobs use the default (LLM when a key is set, otherwise offline).
    @property
    def planner(self) -> Planner:
        if self._planner_arg is None:
            self._planner_arg = make_planner(self.settings, self._planner_kind)
        return self._planner_arg

    def _planner_for(self, job: dict) -> Planner:
        name = job["planner"]
        if self._planner_arg is not None and self._planner_arg.name == name:
            return self._planner_arg
        if name not in self._planners:
            self._planners[name] = make_planner(self.settings, name)
        return self._planners[name]

    def close(self) -> None:
        for c in (self.world, self.ledger):
            try:
                c.close()
            except Exception:
                pass

    # ============================================================ public API
    def submit(self, goal: str) -> str:
        day = self.world.sim_day()
        first = f"JOB: {goal}\nToday is {self.world.today()} (simulated day {day})."
        job_id = self.ledger.create_job(goal, day, self.planner.name, first)
        self.run(job_id)
        return job_id

    def run(self, job_id: str) -> dict:
        self.executor.recover()
        while True:
            job = self.ledger.get_job(job_id)
            if job["status"] in TERMINAL or job["status"] == "PAUSED":
                return job
            if self._step(job) in ("wait", "done", "paused", "failed"):
                return self.ledger.get_job(job_id)

    def resume_ready(self) -> list[str]:
        """Recover half-finished actions, announce new mail, and continue every job that can progress."""
        self.executor.recover()
        self.sync()
        touched = []
        for job in self.ledger.list_jobs(("RUNNING", "WAITING")):
            if job["status"] == "WAITING" and self._wake_payload(job) is None:
                continue
            self.run(job["job_id"])
            touched.append(job["job_id"])
        return touched

    def approve(self, action_id: str, approve: bool = True, note: str = "") -> dict:
        return self.executor.decide(action_id, approve, note)

    def answer(self, action_id: str, text: str) -> None:
        act = self.ledger.get_action(action_id)
        if act is None or act["kind"] != "question" or act["status"] != "pending_human":
            raise ValueError(f"{action_id} is not an open question")
        day = self.world.sim_day()
        self.ledger.finish_action(
            action_id, "answered", {"answer": text},
            notification=(act["job_id"], day, "human_answer",
                          {"action_id": action_id, "question": act["args"]["question"], "answer": text}),
            event=(act["job_id"], day, "question_answered", {"action_id": action_id, "answer": text}))

    def sync(self) -> int:
        return self.ledger.apply_inbound_mail(self.world.inbound_after(self.ledger.mail_cursor()), self.world.sim_day())

    def advance(self, days: int = 1) -> None:
        """Move the simulated clock forward one day at a time; the agent reacts after each day."""
        for _ in range(days):
            self.world.tick()
            self.resume_ready()

    def advance_to(self, day: int) -> None:
        """Idempotent version of advance(): safe to repeat after a crash."""
        while self.world.sim_day() < day:
            self.advance(1)

    def pending(self) -> list[dict]:
        rows = self.ledger.actions(statuses=("pending_approval", "pending_human"))
        return [{"action_id": a["action_id"], "job_id": a["job_id"], "type": "approval" if a["kind"] == "approval" else "question",
                 "tool": a["tool"], "args": a["args"], "created_day": a["created_day"]} for a in rows]

    # ============================================================== the loop
    def _step(self, job: dict) -> str:
        job_id, messages = job["job_id"], job["messages"]
        calls = unresolved_calls(messages)
        if calls is None:
            if job["steps"] >= self.settings.max_steps:
                self.ledger.update_job(job_id, {"status": "PAUSED"}, events=[(self.world.sim_day(), "budget_exhausted", {"steps": job["steps"]})])
                return "paused"
            try:
                turn = self._planner_for(job).next_turn(job, messages, self.registry.llm_specs())
            except Exception as e:  # planner/API failure: fail the job loudly, keep the audit trail
                self.ledger.update_job(job_id, {"status": "FAILED", "error": f"{type(e).__name__}: {e}"},
                                       events=[(self.world.sim_day(), "job_failed", {"error": f"{type(e).__name__}: {e}"})])
                return "failed"
            events = [(self.world.sim_day(), "agent_note", {"text": b["text"]}) for b in turn.content if b["type"] == "text"]
            if turn.usage:
                self.ledger.record_llm_call(job_id, turn.usage["model"], turn.usage["input_tokens"],
                                            turn.usage["output_tokens"], turn.usage["latency_ms"])
            self.ledger.update_job(job_id, {"messages": messages + [{"role": "assistant", "content": turn.content}],
                                            "steps": job["steps"] + 1}, events=events)
            self.hooks.point("turn_planned")
            calls = tool_uses(turn.content)
            if not calls:
                return self._nudge(job_id)
        return self._execute(job_id, calls)

    def _nudge(self, job_id: str) -> str:
        job = self.ledger.get_job(job_id)
        if job["nudges"] >= 3:
            self.ledger.update_job(job_id, {"status": "FAILED", "error": "planner kept answering without using tools"},
                                   events=[(self.world.sim_day(), "job_failed", {"error": "no tool use"})])
            return "failed"
        msg = {"role": "user", "content": "Use the tools to continue. Call wait_for_events if you are blocked, "
                                          "or submit_report if the job is finished."}
        self.ledger.update_job(job_id, {"messages": job["messages"] + [msg], "nudges": job["nudges"] + 1})
        return "continue"

    def _execute(self, job_id: str, calls: list[dict]) -> str:
        job = self.ledger.get_job(job_id)
        control = [c for c in calls if c["name"] in CONTROL_TOOLS]
        if control:
            if len(calls) > 1:
                results = {c["id"]: fail("control_tool_must_be_alone",
                                         f"{control[0]['name']} must be called on its own, with no other tool in the same turn.")
                           for c in calls}
                return self._append(job, calls, results)
            c = calls[0]
            if c["name"] == "wait_for_events":
                return self._wait(job, c)
            if c["name"] == "submit_report":
                return self._report(job, c)
            return self._ask(job, c)
        results = {c["id"]: self.executor.execute(job, c) for c in calls}
        self.hooks.point("before_checkpoint")
        return self._append(job, calls, results)

    def _append(self, job: dict, calls: list[dict], results: dict, *, mark_seen=(), extra: dict | None = None) -> str:
        blocks = [{"type": "tool_result", "tool_use_id": c["id"], "content": json.dumps(results[c["id"]], sort_keys=True),
                   **({"is_error": True} if not results[c["id"]]["ok"] else {})} for c in calls]
        seen = set(job["seen_sources"])
        for env in results.values():
            seen.update(env.get("sources", []))
        updates = {"messages": job["messages"] + [{"role": "user", "content": blocks}],
                   "seen_sources": sorted(seen), "status": "RUNNING", **(extra or {})}
        self.ledger.update_job(job["job_id"], updates, mark_seen=mark_seen)
        return "continue"

    # ---------------------------------------------------------------- waiting
    def _wake_payload(self, job: dict) -> dict | None:
        notes = self.ledger.unseen(job["job_id"])
        day = self.world.sim_day()
        timer = job["wake_day"] is not None and day >= job["wake_day"]
        if not notes and not timer:
            return None
        return {"sim_day": day, "date": self.world.today(), "timer_elapsed": timer,
                "notifications": [{"kind": n["kind"], "day": n["day"], "payload": n["payload"]} for n in notes],
                "_nids": [n["nid"] for n in notes]}

    def _wait(self, job: dict, call: dict) -> str:
        wake = self._wake_payload(job)
        if wake is None:
            updates: dict = {"status": "WAITING"}
            after = call["input"].get("wake_after_days")
            if job["wake_day"] is None and after:
                updates["wake_day"] = self.world.sim_day() + after
            self.ledger.update_job(job["job_id"], updates,
                                   events=[(self.world.sim_day(), "waiting", {"reason": call["input"].get("reason", "")})])
            return "wait"
        nids = wake.pop("_nids")
        self.ledger.add_event(job["job_id"], self.world.sim_day(), "resumed",
                              {"notifications": [n["kind"] for n in wake["notifications"]], "timer": wake["timer_elapsed"]})
        return self._append(job, [call], {call["id"]: ok(wake)}, mark_seen=nids, extra={"wake_day": None})

    def _ask(self, job: dict, call: dict) -> str:
        act = self.ledger.create_action(job["job_id"], call["id"], "ask_human", call["input"], call["id"],
                                        "question", "pending_human", self.world.sim_day())
        self.ledger.add_event(job["job_id"], self.world.sim_day(), "question_asked",
                              {"action_id": act["action_id"], "question": call["input"]["question"]})
        env = ok({"status": "pending_human", "action_id": act["action_id"],
                  "message": "A human has been asked. The answer will arrive through wait_for_events."})
        return self._append(job, [call], {call["id"]: env})

    # ----------------------------------------------------------------- report
    def _report(self, job: dict, call: dict) -> str:
        report = call["input"].get("report")
        seen = set(job["seen_sources"])
        schema_problems, citation_problems = check_report(report, seen)
        problems = schema_problems + citation_problems
        day = self.world.sim_day()
        if problems and job["report_attempts"] == 0:
            env = fail("report_rejected", "Fix these and call submit_report again: " + "; ".join(problems))
            self.ledger.add_event(job["job_id"], day, "report_rejected", {"problems": problems})
            return self._append(job, [call], {call["id"]: env}, extra={"report_attempts": 1})
        if schema_problems:
            self.ledger.update_job(job["job_id"], {"status": "FAILED", "error": "report failed schema validation twice"},
                                   events=[(day, "job_failed", {"problems": schema_problems})])
            return "failed"
        final = finalize_report(job, report, problems, seen, self.ledger.actions(job["job_id"]),
                                self.settings.min_confidence, self.ledger.llm_usage(job["job_id"]), self.world.today())
        blocks = [{"type": "tool_result", "tool_use_id": call["id"], "content": json.dumps(ok({"accepted": True}))}]
        self.ledger.update_job(job["job_id"], {"status": "COMPLETED", "report": final,
                                               "messages": job["messages"] + [{"role": "user", "content": blocks}]},
                               events=[(day, "job_completed", {"items": len(final["items"]), "needs_human": len(final["needs_human"])})])
        return "done"
