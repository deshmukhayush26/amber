import asyncio
import json

import pytest

from amber.config import load_settings
from amber.sim_data import build_world


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("AMBER_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    build_world(load_settings().world_db, 7)
    from amber import mcp_server
    mcp_server._agent = None
    yield mcp_server
    if mcp_server._agent:
        mcp_server._agent.close()
    mcp_server._agent = None


def call(server, name, args):
    out = asyncio.run(server.mcp.call_tool(name, args))
    content = out[0] if isinstance(out, tuple) else out
    return json.loads(content[0].text)


def test_tools_are_listed(server):
    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert {"amber_submit_job", "amber_job_status", "amber_pending", "amber_decide", "amber_advance_days",
            "amber_audit_log", "amber_specialist_schedule_risk", "amber_answer"} <= names


def test_job_round_trip_over_mcp(server, monkeypatch):
    monkeypatch.setenv("AMBER_MCP_ALLOW_DECIDE", "1")   # a human operates this client in this test
    view = call(server, "amber_submit_job", {"goal": "Chase every late submittal and tell me which ones will delay the project."})
    assert view["status"] == "WAITING" and view["pending"]
    for p in view["pending"]:
        call(server, "amber_decide", {"action_id": p["action_id"], "approve": True})
    for _ in range(12):
        call(server, "amber_advance_days", {"days": 1})
        for p in call(server, "amber_pending", {}) if isinstance(call(server, "amber_pending", {}), list) else []:
            if p["type"] == "approval":
                call(server, "amber_decide", {"action_id": p["action_id"], "approve": True})
            else:
                call(server, "amber_answer", {"action_id": p["action_id"], "answer": "Log 2026-12-24."})
    done = call(server, "amber_job_status", {"job_id": view["job_id"]})
    assert done["status"] == "COMPLETED" and done["report"]["items"]
    log = call(server, "amber_audit_log", {"job_id": view["job_id"], "limit": 5})
    assert len(log) == 5


def test_mcp_client_cannot_approve_by_default(server, monkeypatch):
    monkeypatch.delenv("AMBER_MCP_ALLOW_DECIDE", raising=False)
    view = call(server, "amber_submit_job", {"goal": "Chase every late submittal and tell me which ones will delay the project."})
    aid = view["pending"][0]["action_id"]
    out = call(server, "amber_decide", {"action_id": aid, "approve": True})
    assert out["status"] == "refused" and out["error"] == "human_approval_required"
    assert server.agent().world.outbound_mail() == []      # nothing was sent
