"""The LLM planner path, exercised with a fake Anthropic client (no network, no key)."""
import json

from amber.agent.planner import SYSTEM_PROMPT, LLMPlanner
from tests.helpers import FakeAnthropic, fresh_agent, text, use


def test_llm_planner_drives_a_job_end_to_end(tmp_path):
    client = FakeAnthropic([
        [text("Let me look at the late submittals."), use("t1", "list_submittals", overdue_only=True)],
        [use("t2", "submit_report", report={
            "summary": "Checked.", "needs_human": [],
            "items": [{"id": "S-001", "finding": "S-001 is overdue.", "confidence": 0.9,
                       "sources": ["world:submittals/S-001"]}]})],
    ])
    a = fresh_agent(tmp_path, LLMPlanner("test-model", client=client))
    job = a.submit("Which submittals are late?")
    j = a.ledger.get_job(job)
    assert j["status"] == "COMPLETED" and j["report"]["items"][0]["id"] == "S-001"
    # what the model was sent
    first = client.requests[0]
    assert first["system"] == SYSTEM_PROMPT and first["model"] == "test-model"
    assert {t["name"] for t in first["tools"]} >= {"send_email", "submit_report", "wait_for_events", "ask_human"}
    assert all("input_schema" in t for t in first["tools"])
    # the tool result was fed back in Anthropic's format
    second_msgs = client.requests[1]["messages"]
    tr = second_msgs[-1]["content"][0]
    assert tr["type"] == "tool_result" and tr["tool_use_id"] == "t1" and json.loads(tr["content"])["ok"]
    # usage was recorded for the cost report
    u = a.ledger.llm_usage(job)
    assert u["calls"] == 2 and u["input_tokens"] == 240 and u["output_tokens"] == 80


def test_model_that_forgets_tools_is_nudged_then_failed(tmp_path):
    client = FakeAnthropic([[text("I am done.")]] * 6)
    a = fresh_agent(tmp_path, LLMPlanner("m", client=client))
    job = a.submit("anything")
    assert a.ledger.get_job(job)["status"] == "FAILED"
    assert len(client.requests) == 4  # initial turn + 3 nudges


def test_api_error_fails_the_job_but_keeps_the_audit_trail(tmp_path):
    class Boom:
        class messages:
            @staticmethod
            def create(**kw):
                raise ConnectionError("network down")
    a = fresh_agent(tmp_path, LLMPlanner("m", client=Boom))
    job = a.submit("anything")
    j = a.ledger.get_job(job)
    assert j["status"] == "FAILED" and "network down" in j["error"]
    assert any(e["kind"] == "job_failed" for e in a.ledger.events(job))
