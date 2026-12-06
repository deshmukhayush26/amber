"""The offline test planner must never draft email for a job that forbids contact."""
import pytest

from amber.agent.offline import OfflinePlanner
from amber.agent.workflows import chase_late_submittals, schedule_risk_report, select_workflow, unsupported
from eval.harness import CHASE_GOAL, RISK_GOAL
from eval.scenarios import UNSEEN_GOAL, WEEK_GOAL
from tests.helpers import fresh_agent


@pytest.mark.parametrize("goal", [
    UNSEEN_GOAL,
    "Summarise overdue submittals per vendor, but don't contact anyone.",
    "List late submittals. Do not email vendors.",
    "Read-only: which submittals are overdue?",
    "Which equipment is at risk? No emails please.",
])
def test_no_contact_goals_are_refused(goal):
    assert select_workflow(goal) is unsupported


@pytest.mark.parametrize("goal,wf", [(CHASE_GOAL, chase_late_submittals), (WEEK_GOAL, chase_late_submittals),
                                     (RISK_GOAL, schedule_risk_report)])
def test_normal_goals_still_match(goal, wf):
    assert select_workflow(goal) is wf


def test_no_contact_job_drafts_nothing(tmp_path):
    a = fresh_agent(tmp_path, OfflinePlanner())
    try:
        job = a.submit(UNSEEN_GOAL)
        assert a.pending() == []
        assert a.world.outbound_mail() == []
        assert a.ledger.get_job(job)["status"] == "COMPLETED"
    finally:
        a.close()
