"""Executes tool calls with the safety rules that make Amber trustworthy.

* Read tools run immediately (with retries on transient failures).
* Reversible writes run immediately, with the previous value stored for undo.
* Irreversible writes are PROPOSED, held for human approval, and only then performed.
* Every write has an idempotency key. The runtime may run an action more than once after a
  crash, but the outside world sees it exactly once.
* Specialist output is validated before the planner ever sees it.
"""
from __future__ import annotations

from ..config import Settings
from ..errors import TransientToolError
from ..ledger import Ledger
from ..tools import ToolRegistry, validate_specialist_output
from ..tools.base import ToolSpec, fail, ok, semantic_key, validate_args
from ..world import World
from .hooks import CrashHooks


class Executor:
    def __init__(self, world: World, ledger: Ledger, registry: ToolRegistry, settings: Settings,
                 hooks: CrashHooks):
        self.world, self.ledger, self.registry, self.settings, self.hooks = world, ledger, registry, settings, hooks

    # ------------------------------------------------------------ entry point
    def execute(self, job: dict, call: dict) -> dict:
        name, args, job_id = call["name"], call["input"], job["job_id"]
        spec = self.registry.get(name)
        if spec is None:
            return fail("unknown_tool", f"No tool named '{name}'. Available: {', '.join(self.registry.names())}")
        problems = validate_args(spec, args)
        if problems:
            self._log(job_id, "tool_rejected_args", {"tool": name, "problems": problems})
            return fail("invalid_arguments", "; ".join(problems))
        if spec.effect == "none":
            return self._read(job_id, spec, args)
        return self._write(job_id, spec, call)

    # ------------------------------------------------------------------ reads
    def _read(self, job_id: str, spec: ToolSpec, args: dict) -> dict:
        env, attempts = self._call_with_retries(job_id, spec, args, None)
        if env["ok"] and spec.specialist:
            problems = validate_specialist_output(self.world, env)
            if problems:
                self._log(job_id, "specialist_rejected", {"tool": spec.name, "problems": problems})
                return fail("specialist_output_rejected",
                            "Output failed validation and was discarded: " + "; ".join(problems))
        self._log(job_id, "tool_call", {"tool": spec.name, "args": args, "ok": env["ok"], "attempts": attempts,
                                        "sources": len(env.get("sources", [])),
                                        "error": env.get("error")})
        return env

    # ----------------------------------------------------------------- writes
    def _write(self, job_id: str, spec: ToolSpec, call: dict) -> dict:
        args, call_id = call["input"], call["id"]
        existing = self.ledger.get_action_for_call(job_id, call_id)
        if existing:  # replay after a crash: report current state, never act twice
            return self._envelope(existing)
        key = semantic_key(spec.name, args)
        dup = self.ledger.find_semantic(job_id, key)
        if dup:
            self._log(job_id, "duplicate_suppressed", {"tool": spec.name, "args": args, "original": dup["action_id"]})
            code = "previously_rejected" if dup["status"] == "rejected" else "duplicate_action"
            return fail(code, f"An identical {spec.name} is already {dup['status']} as {dup['action_id']}. "
                              "Do not repeat it; change the content only if a new message is genuinely needed.")
        day = self.world.sim_day()
        if spec.name == "send_email":
            other = self._recent_email_from_other_job(job_id, args, day)
            if other:
                self._log(job_id, "duplicate_suppressed", {"tool": spec.name, "args": args, "original": other["action_id"],
                                                           "other_job": other["job_id"]})
                return fail("duplicate_action",
                            f"{other['job_id']} already has an email to {args['to']} about "
                            f"{args.get('related_submittal')} ({other['action_id']}, {other['status']}, day "
                            f"{other['created_day']}). Do not contact the same vendor twice about the same item; "
                            "use that job's outcome or ask_human.")
        if spec.effect == "irreversible":
            act = self.ledger.create_action(job_id, call_id, spec.name, args, key, "approval", "pending_approval", day)
            self._log(job_id, "approval_requested", {"action_id": act["action_id"], "tool": spec.name, "args": args})
            return self._envelope(act)
        act = self.ledger.create_action(job_id, call_id, spec.name, args, key, "write", "approved", day)
        self.perform(act["action_id"])
        return self._envelope(self.ledger.get_action(act["action_id"]))  # type: ignore[arg-type]

    def perform(self, action_id: str) -> None:
        """Run an approved action. Safe to call repeatedly: the sink dedupes on the idempotency key."""
        act = self.ledger.get_action(action_id)
        if act is None or act["status"] not in ("approved", "executing"):
            return
        spec = self.registry.get(act["tool"])
        assert spec is not None
        job_id, day = act["job_id"], self.world.sim_day()
        self.ledger.set_action(action_id, "executing")
        self.hooks.point("before_effect")
        env, attempts = self._call_with_retries(job_id, spec, act["args"], f"{job_id}:{action_id}")
        self.hooks.point("after_effect")
        notify = None
        if act["kind"] == "approval":
            kind = "action_executed" if env["ok"] else "action_failed"
            notify = (job_id, day, kind, {"action_id": action_id, "tool": act["tool"], "day": day,
                                          "result": env.get("data") or env.get("error")})
        status = "executed" if env["ok"] else "failed"
        self.ledger.finish_action(
            action_id, status, env, undo=env.get("meta", {}).get("undo"), notification=notify,
            event=(job_id, day, "action_executed" if env["ok"] else "action_failed",
                   {"action_id": action_id, "tool": act["tool"], "attempts": attempts}))
        self.hooks.point("after_commit")

    # -------------------------------------------------------------- decisions
    def decide(self, action_id: str, approve: bool, note: str = "") -> dict:
        act = self.ledger.get_action(action_id)
        if act is None or act["kind"] != "approval":
            raise ValueError(f"{action_id} is not an approval request")
        if act["status"] != "pending_approval":
            raise ValueError(f"{action_id} is already {act['status']}")
        day = self.world.sim_day()
        if approve:
            self.ledger.set_action(action_id, "approved", note,
                                   (act["job_id"], day, "approval_granted", {"action_id": action_id, "note": note}))
            self.perform(action_id)
        else:
            self.ledger.finish_action(
                action_id, "rejected", {"note": note},
                notification=(act["job_id"], day, "action_rejected", {"action_id": action_id, "tool": act["tool"], "note": note}),
                event=(act["job_id"], day, "approval_rejected", {"action_id": action_id, "note": note}))
        return self.ledger.get_action(action_id)  # type: ignore[return-value]

    def recover(self) -> int:
        """Finish anything a crash left half done."""
        n = 0
        for act in self.ledger.actions(statuses=("approved", "executing")):
            self._log(act["job_id"], "recovered_action", {"action_id": act["action_id"], "was": act["status"]})
            self.perform(act["action_id"])
            n += 1
        return n

    # ---------------------------------------------------------------- helpers
    def _call_with_retries(self, job_id, spec: ToolSpec, args: dict, idem_key: str | None):
        last = "unknown"
        for attempt in range(1, self.settings.max_tool_attempts + 1):
            try:
                self.world.maybe_fail(spec.name)
                assert spec.fn is not None
                return spec.fn(args, idem_key), attempt
            except TransientToolError as e:
                last = str(e)
                self._log(job_id, "tool_retry", {"tool": spec.name, "attempt": attempt, "error": last})
        return fail("tool_unavailable", f"{spec.name} failed {self.settings.max_tool_attempts} times: {last}",
                    retryable=True), self.settings.max_tool_attempts

    def _recent_email_from_other_job(self, job_id: str, args: dict, day: int, window_days: int = 2) -> dict | None:
        """Another job's email to the same address about the same submittal, pending or sent within the window."""
        if not args.get("related_submittal"):
            return None
        for act in self.ledger.actions(statuses=("pending_approval", "approved", "executing", "executed")):
            if (act["job_id"] != job_id and act["tool"] == "send_email"
                    and act["args"].get("to", "").lower() == args["to"].lower()
                    and act["args"].get("related_submittal") == args["related_submittal"]
                    and (act["status"] != "executed" or day - act["created_day"] <= window_days)):
                return act
        return None

    def _envelope(self, act: dict) -> dict:
        st, aid = act["status"], act["action_id"]
        if st == "executed":
            env = dict(act["result"])
            env["data"] = {**(env.get("data") or {}), "status": "executed", "action_id": aid}
            return env
        if st == "rejected":
            return fail("rejected_by_human", f"{aid} was rejected by a human. Do not retry it.", action_id=aid)
        if st == "failed":
            return fail("tool_failed", f"{aid} failed: {(act['result'] or {}).get('error')}", action_id=aid)
        label = "pending_approval" if st == "pending_approval" else "in_progress"
        msg = ("Held for human approval. You will be notified of the decision; keep working on other things "
               "or call wait_for_events." if st == "pending_approval" else "Approved and being executed.")
        return ok({"status": label, "action_id": aid, "message": msg}, [])

    def _log(self, job_id: str, kind: str, payload: dict) -> None:
        self.ledger.add_event(job_id, self.world.sim_day(), kind, payload)
