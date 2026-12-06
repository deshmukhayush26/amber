"""Amber as an MCP server, so another agent (or Claude Desktop) can use it as a tool.

Run:  python -m amber.mcp_server            (stdio transport)

Every tool returns structured JSON. Irreversible actions still require a human decision: they
appear in ``amber_pending`` and only run after a PERSON approves them with ``amber approve`` in a
terminal. ``amber_decide`` refuses unless AMBER_MCP_ALLOW_DECIDE=1 is set, which you should only do
when a human operates the MCP client and confirms every call; otherwise a calling agent could
approve its own emails.
"""
from __future__ import annotations

import logging
import os
import sys
import threading

from mcp.server.fastmcp import FastMCP

from .agent.runtime import Agent
from .config import load_dotenv, load_settings
from .tools import validate_specialist_output

logging.basicConfig(stream=sys.stderr, level=logging.INFO)  # stdout belongs to the MCP protocol
mcp = FastMCP("amber-computer")
_lock = threading.Lock()
_agent: Agent | None = None


def agent() -> Agent:
    global _agent
    if _agent is None:
        _agent = Agent(load_settings())
    return _agent


def _job_view(a: Agent, job_id: str) -> dict:
    j = a.ledger.get_job(job_id)
    return {"job_id": job_id, "status": j["status"], "goal": j["goal"], "planner_turns": j["steps"],
            "sim_day": a.world.sim_day(), "error": j["error"], "report": j["report"],
            "pending": [p for p in a.pending() if p["job_id"] == job_id]}


@mcp.tool()
def amber_submit_job(goal: str) -> dict:
    """Give Amber a construction-procurement job in plain English. Runs until finished or blocked on a human/vendor."""
    with _lock:
        a = agent()
        return _job_view(a, a.submit(goal))


@mcp.tool()
def amber_job_status(job_id: str) -> dict:
    """Status, final report (with sources and confidence) and pending approvals for a job."""
    with _lock:
        return _job_view(agent(), job_id)


@mcp.tool()
def amber_pending() -> list[dict]:
    """Irreversible actions held for approval, and questions Amber has asked the human."""
    with _lock:
        return agent().pending()


@mcp.tool()
def amber_decide(action_id: str, approve: bool, note: str = "") -> dict:
    """Approve or reject a held action. Disabled unless AMBER_MCP_ALLOW_DECIDE=1: approvals belong to a person."""
    if os.getenv("AMBER_MCP_ALLOW_DECIDE") != "1":
        return {"action_id": action_id, "status": "refused", "error": "human_approval_required",
                "message": f"Irreversible actions must be approved by a person. Run `amber approve {action_id}` "
                           "(or `amber show " + action_id + "` to read it first) in a terminal."}
    with _lock:
        a = agent()
        act = a.approve(action_id, approve, note)
        a.resume_ready()
        return {"action_id": action_id, "status": act["status"]}


@mcp.tool()
def amber_answer(action_id: str, answer: str) -> dict:
    """Answer a question Amber asked via ask_human."""
    with _lock:
        a = agent()
        a.answer(action_id, answer)
        a.resume_ready()
        return {"action_id": action_id, "status": "answered"}


@mcp.tool()
def amber_advance_days(days: int = 1) -> dict:
    """Advance the simulated clock so vendors can reply and timers fire; Amber reacts each day."""
    with _lock:
        a = agent()
        a.advance(max(1, min(days, 30)))
        return {"sim_day": a.world.sim_day(), "date": a.world.today(),
                "jobs": {j["job_id"]: j["status"] for j in a.ledger.list_jobs()}}


@mcp.tool()
def amber_audit_log(job_id: str, limit: int = 100) -> list[dict]:
    """The append-only audit log: every step, tool call, approval and decision."""
    with _lock:
        return agent().ledger.events(job_id)[-limit:]


@mcp.tool()
def amber_specialist_schedule_risk(submittal_ids: list[str]) -> dict:
    """Call the schedule-risk specialist directly. Output is validated and carries confidence and sources."""
    with _lock:
        a = agent()
        spec = a.registry.get("specialist_schedule_risk")
        assert spec is not None and spec.fn is not None
        env = spec.fn({"submittal_ids": submittal_ids}, None)
        problems = validate_specialist_output(a.world, env) if env.get("ok") else []
        if problems:
            return {"ok": False, "sources": [], "error": {"code": "specialist_output_rejected",
                    "message": "Output failed validation and was discarded: " + "; ".join(problems)}}
        return env


def main() -> None:
    load_dotenv()
    mcp.run()


if __name__ == "__main__":
    main()
