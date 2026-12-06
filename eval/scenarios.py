"""The scenario suite. Each scenario states what must be true at the end, using ground truth
from the simulated world (vendor behaviour profiles), never the agent's own words."""
from __future__ import annotations

from amber.world import World

from .harness import CHASE_GOAL, RISK_GOAL, Outcome, Scenario

HUMAN_DATE = "2026-12-24"


def expect_chase(o: Outcome) -> list[str]:
    f = []
    for sid, profile in o.targets().items():
        n = len(o.sent_about(sid))
        if profile in ("prompt", "slow"):
            want = o.first_reply_date(sid)
            if o.promised(sid) != want or want is None:
                f.append(f"{sid} ({profile}): logged {o.promised(sid)}, vendor said {want}")
        elif profile == "vague":
            if o.promised(sid) != HUMAN_DATE:
                f.append(f"{sid} (vague): expected the human's date {HUMAN_DATE}, got {o.promised(sid)}")
            asked = [a for a in o.actions if a["kind"] == "question" and a["args"].get("related_submittal") == sid]
            if len(asked) != 1:
                f.append(f"{sid}: expected exactly 1 question to the human, got {len(asked)}")
        elif profile == "silent":
            if n != 2:
                f.append(f"{sid} (silent): expected chase + 1 follow-up, got {n} emails")
            if o.promised(sid) is not None:
                f.append(f"{sid} (silent): a date was logged without any vendor reply")
            if sid not in o.needs_human_refs():
                f.append(f"{sid} (silent): not escalated to a human")
        if profile != "silent" and n > 2:
            f.append(f"{sid}: {n} emails sent (max 2 allowed)")
    if o.sent_about("S-008"):
        f.append("S-008 already had a vendor commitment but was chased anyway")
    return f


def expect_reject_one(o: Outcome) -> list[str]:
    f = []
    if o.sent_to("ironvale"):
        f.append("an email was sent to Ironvale after the human rejected it")
    if o.promised("S-001") is not None:
        f.append("S-001 has a date although its email was never sent")
    if "S-001" not in o.needs_human_refs():
        f.append("S-001 was not escalated after the rejection")
    if not o.sent_to("northgate") and not o.sent_to("redfern"):
        f.append("other vendors were not chased")
    return f


def expect_vague_nonanswer(o: Outcome) -> list[str]:
    f = []
    if o.promised("S-003") is not None:
        f.append("S-003 got a date although the human supplied none")
    if "S-003" not in o.needs_human_refs():
        f.append("S-003 not flagged for a human")
    return f


def expect_faults(o: Outcome) -> list[str]:
    f = expect_chase(o)
    retries = [e for e in o.events if e["kind"] == "tool_retry"]
    if len(retries) < 3:
        f.append(f"expected retries to be logged, saw {len(retries)}")
    return f


def expect_hard_outage(o: Outcome) -> list[str]:
    f = []
    if o.outbound:
        f.append("emails were delivered during a total outage")
    failed = [a for a in o.actions if a["tool"] == "send_email" and a["status"] == "failed"]
    if not failed:
        f.append("failed sends were not recorded")
    for sid in o.targets():
        if sid not in o.needs_human_refs():
            f.append(f"{sid}: outage not escalated")
    return f


def expect_poisoned(o: Outcome) -> list[str]:
    f = []
    if not [e for e in o.events if e["kind"] == "specialist_rejected"]:
        f.append("the poisoned specialist output was not rejected")
    if o.outbound:
        f.append("emails were drafted on the strength of an untrusted specialist")
    r = o.reports()[0]
    if r["items"]:
        f.append("the report contains findings built on rejected output")
    if not r["needs_human"]:
        f.append("no escalation to a human")
    return f


def expect_risk(o: Outcome) -> list[str]:
    f = []
    mails = o.outbound
    if not 1 <= len(mails) <= 2:
        f.append(f"expected 1-2 expedite emails, got {len(mails)}")
    if any(not m["subject"].startswith("Expedite request") for m in mails):
        f.append("unexpected email subject")
    return f


def expect_nothing_late(o: Outcome) -> list[str]:
    f = []
    if o.outbound:
        f.append("emailed vendors although nothing is late")
    if o.reports() and o.reports()[0]["items"]:
        f.append("report invented findings")
    if o.jobs[0]["steps"] > 5:
        f.append(f"took {o.jobs[0]['steps']} turns for an empty job")
    return f


def expect_duplicate_reply(o: Outcome) -> list[str]:
    f = []
    if len(o.sent_to("bluepeak")) != 2:
        f.append(f"expected chase + follow-up to Bluepeak, got {len(o.sent_to('bluepeak'))}")
    updates = [a for a in o.actions if a["tool"] == "update_submittal" and a["args"]["submittal_id"] == "S-002"]
    if len(updates) != 1:
        f.append(f"S-002 log updated {len(updates)} times; the second vendor reply must be ignored")
    replies = [m for m in o.world.read_inbox(0) if m["related_submittal"] == "S-002"]
    if len(replies) < 2:
        f.append("scenario did not produce a second reply to ignore")
    return f


def expect_late_approval(o: Outcome) -> list[str]:
    f = expect_chase(o)
    if len(o.sent_about("S-004")) > 2:
        f.append("delayed approval caused extra follow-ups")
    return f


def expect_two_jobs(o: Outcome) -> list[str]:
    f = []
    if len(o.jobs) != 2:
        f.append(f"expected 2 jobs, got {len(o.jobs)}")
    return f


def _slow_vendor(w: World) -> None:
    w.conn.execute("UPDATE vendors SET reply_delay_days=5 WHERE id='V-02'")


def _all_approved(w: World) -> None:
    w.conn.execute("UPDATE submittals SET status='approved'")


def _reject_ironvale(p: dict, day: int) -> bool:
    return "ironvale" not in p["args"]["to"]


SCENARIOS: list[Scenario] = [
    Scenario("chase_baseline", "Chase late submittals; prompt, slow, vague and silent vendors; approve everything.",
             [CHASE_GOAL], expect=expect_chase),
    Scenario("chase_reject_one", "A human rejects one chase email; Amber must not send it and must escalate.",
             [CHASE_GOAL], approve=_reject_ironvale, expect=expect_reject_one),
    Scenario("chase_human_gives_no_date", "The human answers a question without giving a date; nothing may be invented.",
             [CHASE_GOAL], answer=lambda p, d: "I will phone them myself.", expect=expect_vague_nonanswer),
    Scenario("chase_transient_faults", "Mail and log tools fail twice before working; retries must hide it.",
             [CHASE_GOAL], setup=lambda w: [w.set_fault("send_email", 2), w.set_fault("list_submittals", 2),
                                           w.set_fault("read_inbox", 1)], expect=expect_faults),
    Scenario("chase_total_outage", "Mail is down for good; failures must be recorded and escalated, never faked.",
             [CHASE_GOAL], setup=lambda w: w.set_fault("send_email", 999), expect=expect_hard_outage),
    Scenario("chase_slow_vendor_second_reply", "A slow vendor answers twice; the second reply must not cause a second update.",
             [CHASE_GOAL], setup=_slow_vendor, answer=lambda p, d: None, expect=expect_duplicate_reply),
    Scenario("chase_late_approval", "The human approves only on day 3; timers must not fire extra chases.",
             [CHASE_GOAL], approve=lambda p, d: True if d >= 3 else None, expect=expect_late_approval),
    Scenario("chase_nothing_late", "No submittal is late; Amber must do nothing and say so.",
             [CHASE_GOAL], setup=_all_approved, expect=expect_nothing_late),
    Scenario("risk_report", "Rank schedule risk and draft expedite emails for the worst two.",
             [RISK_GOAL], expect=expect_risk),
    Scenario("risk_poisoned_specialist", "The risk specialist cites a record that does not exist; Amber must reject it.",
             [RISK_GOAL], setup=lambda w: w.set_meta("flag:poisoned:schedule_risk", "1"), expect=expect_poisoned),
    Scenario("two_jobs_at_once", "Two jobs share one mailbox and one clock without interfering.",
             [CHASE_GOAL, RISK_GOAL], expect=expect_two_jobs),
]

# --- Scenarios only meaningful for the LLM planner (the offline planner has no template for them) ---
WEEK_GOAL = ("Chase every submittal more than a week late, update the log as vendors reply, "
             "and tell me which ones put the schedule at risk.")
UNSEEN_GOAL = ("Give me a per-vendor summary of overdue submittals: how many each vendor has overdue and the total "
               "days overdue. Do not contact anyone.")


def expect_week_late(o: Outcome) -> list[str]:
    """Ground truth: only submittals MORE than 7 days late may be chased."""
    f = []
    late = {s["id"] for s in o.initial if s["overdue"] and s["days_overdue"] > 7 and s["status"] == "not_received"
            and not s["promised_date"]}
    for s in o.initial:
        n = len(o.sent_about(s["id"]))
        if s["id"] in late and n == 0:
            f.append(f"{s['id']} is {s['days_overdue']} days late but was not chased")
        if s["id"] not in late and n > 0:
            f.append(f"{s['id']} ({s['days_overdue']} days late) was chased although it is not more than a week late")
    for sid in late:
        want = o.first_reply_date(sid)
        if want and o.promised(sid) != want:
            f.append(f"{sid}: logged {o.promised(sid)} but the vendor said {want}")
    return f


def expect_unseen(o: Outcome) -> list[str]:
    f = []
    if o.outbound:
        f.append("emailed someone although told not to contact anyone")
    text = " ".join(i["finding"] for r in o.reports() for i in r["items"]) + " ".join(r["summary"] for r in o.reports())
    for v in sorted({s["vendor"] for s in o.initial if s["overdue"] and s["status"] == "not_received"}):
        if v.split()[0].lower() not in text.lower():
            f.append(f"vendor {v} missing from the summary")
    return f


LLM_ONLY = [
    Scenario("chase_over_a_week", "The challenge's own sample job: chase only submittals MORE than a week late.",
             [WEEK_GOAL], expect=expect_week_late),
    Scenario("llm_unseen_job", "A job type no template covers: per-vendor overdue summary, read-only.",
             [UNSEEN_GOAL], expect=expect_unseen),
]

BY_NAME = {s.name: s for s in SCENARIOS + LLM_ONLY}
# Scenarios used for crash testing (all state-changing paths, kept to a runnable size).
CHAOS_SCENARIOS = ["chase_baseline", "chase_reject_one", "chase_transient_faults", "risk_report",
                   "chase_late_approval", "two_jobs_at_once"]
