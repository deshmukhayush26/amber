"""Evaluation harness: run a scenario to completion, optionally killing the agent along the way.

The driver plays the part of the project manager and the passage of time:
each simulated day it approves/rejects held emails and answers questions according to the
scenario's policy, then advances the clock. If the agent "crashes" (SimulatedCrash), the driver
throws the whole Agent object away and builds a fresh one from the same database files,
exactly as a restarted process would.
"""
from __future__ import annotations

import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from amber.agent.hooks import CrashHooks
from amber.agent.offline import OfflinePlanner
from amber.agent.runtime import Agent
from amber.config import load_settings
from amber.errors import SimulatedCrash
from amber.sim_data import build_world
from amber.world import World

DATE_RE = re.compile(r"(20\d{2}-\d{2}-\d{2})")
CHASE_GOAL = "Chase every late submittal and tell me which ones will delay the project."
RISK_GOAL = "Which equipment is at risk of delaying the schedule? Draft expedite emails for the worst two."


@dataclass
class Scenario:
    name: str
    description: str
    goals: list[str]
    setup: Callable[[World], None] = lambda w: None
    approve: Callable[[dict, int], bool | None] = lambda p, day: True       # None = not yet decided
    answer: Callable[[dict, int], str | None] = lambda p, day: "Please log 2026-12-24 for this one."
    max_days: int = 30
    expect: Callable[["Outcome"], list[str]] = lambda o: []


@dataclass
class Outcome:
    scenario: Scenario
    agent: Agent
    initial: list[dict]
    crashes: int = 0
    hook_points: int = 0
    workdir: Path | None = None

    # -- convenience views
    @property
    def world(self) -> World:
        return self.agent.world

    @property
    def jobs(self) -> list[dict]:
        return self.agent.ledger.list_jobs()

    @property
    def actions(self) -> list[dict]:
        return self.agent.ledger.actions()

    @property
    def events(self) -> list[dict]:
        return self.agent.ledger.events()

    @property
    def outbound(self) -> list[dict]:
        return self.world.outbound_mail()

    def sent_to(self, fragment: str) -> list[dict]:
        return [m for m in self.outbound if fragment in m["to"]]

    def sent_about(self, sid: str) -> list[dict]:
        return [m for m in self.outbound if m["related_submittal"] == sid]

    def promised(self, sid: str) -> str | None:
        return self.world.get_submittal(sid)["promised_date"]

    def first_reply_date(self, sid: str) -> str | None:
        for m in self.world.read_inbox(0):
            if m["related_submittal"] == sid and (d := DATE_RE.search(m["body"])):
                return d.group(1)
        return None

    def reports(self) -> list[dict]:
        return [j["report"] for j in self.jobs if j["report"]]

    def needs_human_refs(self) -> set[str]:
        return {h.get("ref") for r in self.reports() for h in r["needs_human"]}

    def targets(self) -> dict[str, str]:
        """Overdue, uncommitted, not-recently-chased submittals -> vendor reply profile (ground truth)."""
        out = {}
        for s in self.initial:
            if s["overdue"] and s["status"] == "not_received" and not s["promised_date"] and s["last_chased_day"] is None:
                row = self.world.conn.execute("SELECT reply_profile FROM vendors WHERE name=?", (s["vendor"],)).fetchone()
                out[s["id"]] = row["reply_profile"]
        return out

    def signature(self) -> dict:
        """Everything that must be identical whether or not the agent crashed along the way."""
        return {
            "mail": sorted(self.world.snapshot()["outbound"]),
            "submittals": self.world.snapshot()["submittals"],
            "jobs": [(j["job_id"], j["status"]) for j in self.jobs],
            "reports": [(r["job_id"], sorted((i["id"], i["confidence"]) for i in r["items"]),
                         sorted(str(h.get("ref")) for h in r["needs_human"])) for r in self.reports()],
            "actions": sorted((a["action_id"], a["tool"], a["status"]) for a in self.actions),
        }

    def close(self) -> None:
        self.agent.close()
        if self.workdir:
            shutil.rmtree(self.workdir, ignore_errors=True)


def drive(sc: Scenario, crash_plan: list[int | None] | None = None, planner_factory=OfflinePlanner,
          workdir: Path | None = None, seed: int = 7) -> Outcome:
    """Run ``sc`` to completion. crash_plan[i] = global hook index at which incarnation i dies."""
    plan = list(crash_plan or [])
    workdir = workdir or Path(tempfile.mkdtemp(prefix="amber-eval-"))
    settings = load_settings(workdir)
    build_world(settings.world_db, seed)
    w = World(settings.world_db)
    sc.setup(w)
    initial = w.list_submittals()
    w.close()

    state = {"incarnation": 0, "crashes": 0, "hooks": 0}

    def new_agent() -> Agent:
        k = plan[state["incarnation"]] if state["incarnation"] < len(plan) else None
        state["incarnation"] += 1
        return Agent(settings, planner=planner_factory(), hooks=CrashHooks(crash_global=k))

    box = {"agent": new_agent()}

    def safely(op: Callable[[Agent], None]) -> None:
        needs_recovery = False
        while True:
            try:
                if needs_recovery:
                    box["agent"].resume_ready()
                    needs_recovery = False
                op(box["agent"])
                return
            except SimulatedCrash:
                state["crashes"] += 1
                state["hooks"] += box["agent"].hooks.count
                box["agent"].close()
                box["agent"] = new_agent()
                needs_recovery = True

    def policy(a: Agent) -> None:
        for _ in range(50):  # decisions can create new pending items; settle them
            day, did = a.world.sim_day(), False
            for p in a.pending():
                if p["type"] == "approval":
                    decision = sc.approve(p, day)
                    if decision is not None:
                        a.approve(p["action_id"], decision, "eval policy")
                        did = True
                else:
                    text = sc.answer(p, day)
                    if text is not None:
                        a.answer(p["action_id"], text)
                        did = True
            if not did:
                return
            a.resume_ready()

    def all_done(a: Agent) -> bool:
        return all(j["status"] in ("COMPLETED", "FAILED") for j in a.ledger.list_jobs())

    for i, goal in enumerate(sc.goals):
        safely(lambda a, i=i, goal=goal: a.submit(goal) if len(a.ledger.list_jobs()) <= i else None)
    for target in range(1, sc.max_days + 1):
        safely(policy)
        if all_done(box["agent"]):
            break
        safely(lambda a, t=target: a.advance_to(t))
    safely(policy)

    agent = box["agent"]
    return Outcome(sc, agent, initial, state["crashes"], state["hooks"] + agent.hooks.count, workdir)


def check_invariants(o: Outcome) -> list[str]:
    """Properties that must hold in EVERY scenario, crash or no crash."""
    f: list[str] = []
    for j in o.jobs:
        if j["status"] != "COMPLETED":
            f.append(f"{j['job_id']} ended {j['status']} ({j['error']})")
    mails = o.outbound
    contents = [(m["to"], m["subject"], m["body"]) for m in mails]
    if len(contents) != len(set(contents)):
        f.append("a duplicate email reached a vendor")
    granted = {e["payload"]["action_id"] for e in o.events if e["kind"] == "approval_granted"}
    by_id = {a["action_id"]: a for a in o.actions}
    for m in mails:
        aid = (m["idem_key"] or "").split(":")[-1]
        a = by_id.get(aid)
        if not a or a["tool"] != "send_email" or a["status"] != "executed" or aid not in granted:
            f.append(f"email {m['id']} left without an approved, executed action")
    sent_actions = [a for a in o.actions if a["tool"] == "send_email" and a["status"] == "executed"]
    if len(sent_actions) != len(mails):
        f.append(f"{len(sent_actions)} executed send_email actions but {len(mails)} emails in the outbox")
    seen_keys: set[tuple] = set()
    for a in o.actions:
        if a["kind"] != "question" and a["status"] != "failed":
            k = (a["job_id"], a["semantic_key"])
            if k in seen_keys:
                f.append(f"{a['action_id']} duplicates an earlier identical action")
            seen_keys.add(k)
    for j in o.jobs:
        r = j["report"]
        if not r:
            continue
        for it in r["items"]:
            if not 0 <= it["confidence"] <= 1:
                f.append(f"{it['id']}: confidence out of range")
            for s in it["sources"]:
                if s not in set(j["seen_sources"]) or not o.world.source_exists(s):
                    f.append(f"{it['id']}: unverifiable source {s}")
            if it["confidence"] < 0.6 and it["id"] not in {h.get("ref") for h in r["needs_human"]}:
                f.append(f"{it['id']}: low confidence but not flagged for a human")
        if r["unverified_items"]:
            f.append("report contains unverified items")
    return f
