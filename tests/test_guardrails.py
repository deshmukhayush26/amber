"""Guardrails that must hold for ANY planner, including a misbehaving LLM."""
import json

from tests.helpers import ScriptedPlanner, fresh_agent

EMAIL = {"to": "submittals@ironvale.example.test", "subject": "Hello", "body": "Please send.", "related_submittal": "S-001"}


def results(agent, job_id):
    out = []
    for m in agent.ledger.get_job(job_id)["messages"]:
        if m["role"] == "user" and isinstance(m["content"], list):
            out += [json.loads(b["content"]) for b in m["content"] if b.get("type") == "tool_result"]
    return out


def test_irreversible_action_is_held_until_approved(tmp_path):
    p = ScriptedPlanner([[("send_email", EMAIL)], [("wait_for_events", {"reason": "approval"})]])
    a = fresh_agent(tmp_path, p)
    job = a.submit("test")
    assert a.world.outbound_mail() == []                 # nothing left the building
    assert a.ledger.get_job(job)["status"] == "WAITING"
    assert results(a, job)[0]["data"]["status"] == "pending_approval"
    act = a.pending()[0]["action_id"]
    a.approve(act, True)
    assert len(a.world.outbound_mail()) == 1


def test_rejected_action_never_runs(tmp_path):
    p = ScriptedPlanner([[("send_email", EMAIL)], [("wait_for_events", {"reason": "x"})]])
    a = fresh_agent(tmp_path, p)
    a.submit("test")
    a.approve(a.pending()[0]["action_id"], False, "no")
    a.resume_ready()
    assert a.world.outbound_mail() == []


def test_identical_second_email_is_blocked(tmp_path):
    p = ScriptedPlanner([[("send_email", EMAIL)], [("send_email", EMAIL)], [("wait_for_events", {"reason": "x"})]])
    a = fresh_agent(tmp_path, p)
    job = a.submit("test")
    r = results(a, job)
    assert r[0]["ok"] and not r[1]["ok"] and r[1]["error"]["code"] == "duplicate_action"
    assert len(a.pending()) == 1


def test_invalid_arguments_and_unknown_tools_are_rejected(tmp_path):
    p = ScriptedPlanner([[("send_email", {"to": "x"})], [("delete_everything", {})], [("wait_for_events", {"reason": "x"})]])
    a = fresh_agent(tmp_path, p)
    r = results(a, a.submit("test"))
    assert r[0]["error"]["code"] == "invalid_arguments"
    assert r[1]["error"]["code"] == "unknown_tool"
    assert a.pending() == []


def test_control_tool_must_be_called_alone(tmp_path):
    p = ScriptedPlanner([[("list_submittals", {}), ("wait_for_events", {"reason": "x"})], [("wait_for_events", {"reason": "x"})]])
    a = fresh_agent(tmp_path, p)
    r = results(a, a.submit("test"))
    assert all(x["error"]["code"] == "control_tool_must_be_alone" for x in r[:2])


def test_fabricated_source_is_rejected_then_quarantined(tmp_path):
    good = {"id": "S-001", "finding": "Overdue.", "confidence": 0.9, "sources": ["world:submittals/S-001"]}
    fake = {"id": "S-777", "finding": "Invented vendor delay.", "confidence": 0.99, "sources": ["world:submittals/S-777"]}
    report = {"summary": "x", "items": [good, fake], "needs_human": []}
    p = ScriptedPlanner([[("list_submittals", {})], [("submit_report", {"report": report})],
                         [("submit_report", {"report": report})]])
    a = fresh_agent(tmp_path, p)
    job = a.submit("test")
    j = a.ledger.get_job(job)
    assert j["status"] == "COMPLETED"
    assert results(a, job)[1]["error"]["code"] == "report_rejected"          # first attempt bounced
    r = j["report"]
    assert [i["id"] for i in r["items"]] == ["S-001"]                          # only the verified claim survives
    assert [i["id"] for i in r["unverified_items"]] == ["S-777"]
    assert any(h["ref"] == "S-777" for h in r["needs_human"])


def test_low_confidence_items_are_escalated_automatically(tmp_path):
    item = {"id": "S-001", "finding": "Maybe late.", "confidence": 0.3, "sources": ["world:submittals/S-001"]}
    p = ScriptedPlanner([[("list_submittals", {})], [("submit_report", {"report": {"summary": "x", "items": [item], "needs_human": []}})]])
    a = fresh_agent(tmp_path, p)
    r = a.ledger.get_job(a.submit("test"))["report"]
    assert r["needs_human"] and r["needs_human"][0]["ref"] == "S-001"


def test_poisoned_specialist_output_is_discarded(tmp_path):
    p = ScriptedPlanner([[("specialist_schedule_risk", {"submittal_ids": ["S-001"]})], [("wait_for_events", {"reason": "x"})]])
    a = fresh_agent(tmp_path, p)
    a.world.set_meta("flag:poisoned:schedule_risk", "1")
    job = a.submit("test")
    r = results(a, job)[0]
    assert not r["ok"] and r["error"]["code"] == "specialist_output_rejected"
    assert "A-999" in r["error"]["message"]


def test_step_budget_pauses_runaway_jobs(tmp_path):
    p = ScriptedPlanner([[("list_submittals", {})]] * 500)
    a = fresh_agent(tmp_path, p)
    job = a.submit("test")
    assert a.ledger.get_job(job)["status"] == "PAUSED"
    assert a.ledger.get_job(job)["steps"] == a.settings.max_steps


def test_second_job_cannot_email_same_vendor_about_same_item(tmp_path):
    p1 = ScriptedPlanner([[("send_email", EMAIL)], [("wait_for_events", {"reason": "approval"})]])
    a = fresh_agent(tmp_path, p1)
    a.submit("first job")
    other = dict(EMAIL, subject="Different wording", body="Please send it now.")
    p2 = ScriptedPlanner([[("send_email", other)], [("wait_for_events", {"reason": "x"})]])
    a._planner_arg = p2
    job2 = a.submit("second job")
    r = results(a, job2)[0]
    assert not r["ok"] and r["error"]["code"] == "duplicate_action" and "J-0001" in r["error"]["message"]
    assert len(a.pending()) == 1                          # only the first job's email waits for approval
