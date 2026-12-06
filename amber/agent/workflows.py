"""Deterministic job workflows for the OFFLINE test planner.

PURPOSE: these let us test the *runtime* (approvals, exactly-once effects, crash recovery,
source verification) reproducibly and for free. They are NOT the product's intelligence:
the LLM planner handles arbitrary jobs. A workflow is a generator: it ``yield``s a tool call
and receives the recorded result back, so it can be replayed against the ledger history after
a restart (the same idea as durable-execution engines).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")


@dataclass
class Call:
    name: str
    input: dict
    why: str = ""
    extra: dict = field(default_factory=dict)


# Both offline workflows draft emails, so a goal that forbids contact must never reach them.
NO_CONTACT_RE = re.compile(
    r"\b(do\s*n[o']?t|never|without)\s+(contact|email|e-mail|message|send|reach out|chase)"
    r"|\bno\s+(emails?|contact|outreach)\b|\bread[\s-]?only\b")


def select_workflow(goal: str):
    g = goal.lower()
    if NO_CONTACT_RE.search(g):
        return unsupported
    if ("late" in g or "overdue" in g or "chase" in g) and "submittal" in g:
        return chase_late_submittals
    if "risk" in g or "expedite" in g:
        return schedule_risk_report
    return unsupported


def _item(sid, finding, conf, sources):
    return {"id": sid, "finding": finding, "confidence": round(conf, 2), "sources": sorted(set(sources))}


def unsupported(job):
    return {"summary": "The offline test planner only knows two job templates (chase late submittals; schedule risk "
                       "report), and both send email, so it will not take a job that forbids contact or needs anything "
                       "else. Configure an LLM (ANTHROPIC_API_KEY, or the free Gemini setup in the README) for "
                       "arbitrary jobs.",
            "items": [], "needs_human": [{"question": "Re-run this job with the LLM planner?",
                                          "reason": "no offline template matches the goal"}]}
    yield  # pragma: no cover  (makes this a generator)


# --------------------------------------------------------------------------- chase
def _send(st, s, subject_suffix=""):
    v = yield Call("get_vendor", {"name": s["vendor"]}, f"Find the contact for {s['vendor']}.")
    if not v["ok"]:
        st["status"] = "escalated"
        st["why"] = f"vendor lookup failed: {v['error']['message']}"
        return
    st["vendor_email"] = v["data"]["email"]
    body = (f"Hello {s['vendor']},\n\nOur submittal log shows {s['id']} ({s['package']}: {s['title']}) was due "
            f"{s['due_date']} and has not been received.\nCould you confirm the date you will submit it?\n\n"
            "Thank you,\nAmber Computer on behalf of the project team")
    r = yield Call("send_email", {"to": v["data"]["email"], "subject": f"Submittal {s['id']} overdue{subject_suffix}",
                                  "body": body, "related_submittal": s["id"]},
                   f"{s['id']} is overdue with no commitment; ask the vendor for a date (needs human approval).")
    if r["ok"]:
        st["email"] = "pending" if r["data"].get("status") == "pending_approval" else "sent"
        st["action_id"] = r["data"]["action_id"]
    else:
        st["status"] = "escalated"
        st["why"] = f"could not send email: {r['error']['message']}"


def chase_late_submittals(job):
    start = job["created_day"]
    listing = yield Call("list_submittals", {"overdue_only": True, "status": "not_received"},
                         "Find submittals that are past due and still not received.")
    if not listing["ok"]:
        return {"summary": "Could not read the submittal log.", "items": [],
                "needs_human": [{"question": "The submittal log is unavailable. Retry later?",
                                 "reason": listing["error"]["message"]}]}
    items = {s["id"]: s for s in listing["data"]["items"]}
    today = listing["data"]["sim_day"]
    states: dict[str, dict] = {}
    for sid, s in items.items():
        st = {"status": "awaiting_reply", "email": None, "sent_day": None, "followups": 0, "promised": None,
              "mail_ref": None, "why": ""}
        states[sid] = st
        if s["promised_date"]:
            st.update(status="resolved", promised=s["promised_date"], why="vendor had already committed")
        elif s["last_chased_day"] is not None and today - s["last_chased_day"] < 2:
            st.update(email="sent", sent_day=s["last_chased_day"], why="chased recently, waiting")
        else:
            yield from _send(st, s)

    needs_human: list[dict] = []
    processed: set[str] = set()
    questions: dict[str, str] = {}
    for _ in range(10):
        waiting = [i for i, st in states.items() if st["status"] in ("awaiting_reply", "awaiting_human")]
        if not waiting:
            break
        wake = yield Call("wait_for_events", {"reason": f"Waiting on approvals or vendor replies for {', '.join(waiting)}",
                                              "wake_after_days": 3}, "Blocked on humans and vendors; pause until something changes.")
        now = wake["data"]["sim_day"]
        by_action = {st.get("action_id"): sid for sid, st in states.items() if st.get("action_id")}
        for n in wake["data"]["notifications"]:
            k, p = n["kind"], n["payload"]
            if k == "action_executed" and p["action_id"] in by_action:
                st = states[by_action[p["action_id"]]]
                st["email"], st["sent_day"] = "sent", p["day"]
            elif k in ("action_rejected", "action_failed") and p["action_id"] in by_action:
                sid = by_action[p["action_id"]]
                states[sid].update(email="rejected", status="escalated", why="the email was not sent")
                needs_human.append({"question": f"The chase email for {sid} was not sent. How should we follow up?",
                                    "reason": "email rejected by a human or failed", "ref": sid})
            elif k == "human_answer" and p["action_id"] in questions:
                sid = questions[p["action_id"]]
                d = DATE_RE.search(p["answer"])
                if d:
                    u = yield Call("update_submittal", {"submittal_id": sid, "promised_date": d.group(1),
                                                        "note": "Date provided by the project manager."},
                                   f"The human gave a date for {sid}; record it.")
                    if u["ok"]:
                        states[sid].update(status="resolved", promised=d.group(1), why="date supplied by a human")
                        continue
                states[sid].update(status="escalated", why="human answer did not contain a usable date")
        inbox = yield Call("read_inbox", {"since_day": start}, "Check whether any vendor has replied.")
        for m in inbox["data"]["items"]:
            sid = m["related_submittal"]
            st = states.get(sid)
            if m["id"] in processed or st is None or st["status"] != "awaiting_reply":
                continue
            processed.add(m["id"])
            d = DATE_RE.search(m["body"])
            if d:
                u = yield Call("update_submittal", {"submittal_id": sid, "promised_date": d.group(1),
                                                    "note": f"Vendor committed by email {m['id']}."},
                               f"{m['id']} gives a clear date for {sid}; record it.")
                if u["ok"]:
                    st.update(status="resolved", promised=d.group(1), mail_ref=f"world:mail/{m['id']}",
                              why=f"vendor replied in {m['id']}")
            else:
                q = yield Call("ask_human", {"question": f"{items[sid]['vendor']} replied about {sid} without a date "
                                                         f"({m['id']}). What date should I log, or how should we proceed?",
                                             "related_submittal": sid},
                               f"{m['id']} is vague; I will not guess a date.")
                st.update(status="awaiting_human", mail_ref=f"world:mail/{m['id']}", why="vendor reply had no date")
                if q["ok"]:
                    questions[q["data"]["action_id"]] = sid
        for sid, st in states.items():
            if st["status"] == "awaiting_reply" and st["email"] == "sent" and now - st["sent_day"] >= 3:
                if st["followups"] == 0:
                    st["followups"] = 1
                    yield from _send(st, items[sid], " (follow-up)")
                else:
                    st.update(status="unresponsive", why="no reply after the chase and one follow-up")
                    needs_human.append({"question": f"{items[sid]['vendor']} has not answered about {sid}. Escalate by phone?",
                                        "reason": "no reply after two emails", "ref": sid})

    risk = yield Call("specialist_schedule_risk", {"submittal_ids": sorted(items)},
                      "Rank schedule risk for every late submittal.")
    risk_by = {}
    if risk["ok"]:
        risk_by = {r["submittal_id"]: r for r in risk["data"]["results"]}
    else:
        needs_human.append({"question": "The schedule-risk specialist's output could not be trusted. Please review manually.",
                            "reason": risk["error"]["message"]})
    report_items = []
    for sid, s in sorted(items.items()):
        st, r = states[sid], risk_by.get(sid)
        src = [f"world:submittals/{sid}"] + ([st["mail_ref"]] if st["mail_ref"] else [])
        text = f"{s['package']} ({s['vendor']}), {s['days_overdue']} days overdue: "
        text += {"resolved": f"vendor committed to {st['promised']} ({st['why']}); logged.",
                 "unresponsive": "no reply after a chase and a follow-up.",
                 "awaiting_human": "vendor reply had no date; waiting for a human answer.",
                 "escalated": f"escalated ({st['why']}).",
                 "awaiting_reply": "still waiting for a reply."}[st["status"]]
        conf = 0.95 if st["status"] == "resolved" else 0.85
        if r:
            text += (f" Schedule float {r['float_days']} days: activity {r['activity_id']} "
                     f"{'WILL SLIP' if r['at_risk'] else 'is protected'}.")
            conf, src = min(conf, r["confidence"]), src + r["sources"]
        else:
            conf = 0.0
            text += " Schedule impact unknown (risk specialist unavailable)."
        report_items.append(_item(sid, text, conf, src))
    resolved = sum(1 for st in states.values() if st["status"] == "resolved")
    return {"summary": f"{len(items)} overdue submittals reviewed; {resolved} now have a vendor-committed date; "
                       f"human decisions still needed: {len(needs_human)}.",
            "items": report_items, "needs_human": needs_human}


# ------------------------------------------------------------------- risk report
def schedule_risk_report(job):
    listing = yield Call("list_submittals", {}, "Load the submittal log.")
    if not listing["ok"]:
        return {"summary": "Could not read the submittal log.", "items": [],
                "needs_human": [{"question": "Log unavailable; retry?", "reason": listing["error"]["message"]}]}
    subs = {s["id"]: s for s in listing["data"]["items"] if s["status"] != "approved"}
    risk = yield Call("specialist_schedule_risk", {"submittal_ids": sorted(subs)}, "Rank schedule risk for open submittals.")
    if not risk["ok"]:
        return {"summary": "Schedule risk could not be assessed.", "items": [],
                "needs_human": [{"question": "The risk specialist's output failed validation. Review manually?",
                                 "reason": risk["error"]["message"]}]}
    results = risk["data"]["results"]
    at_risk = [r for r in results if r["at_risk"]]
    expedite: dict[str, dict] = {}
    for r in at_risk[:2]:
        s = subs[r["submittal_id"]]
        lt = yield Call("specialist_lead_time", {"package": s["package"]}, f"Check typical lead time for {s['package']}.")
        v = yield Call("get_vendor", {"name": s["vendor"]}, f"Find contact for {s['vendor']}.")
        if not (lt["ok"] and v["ok"]):
            continue
        body = (f"Hello {s['vendor']},\n\nThe schedule shows {s['package']} ({s['id']}) at risk by "
                f"{r['delay_days']} days. Typical lead time is {lt['data']['p50_days']} to {lt['data']['p80_days']} days. "
                "Please tell us what you can do to expedite.\n\nThank you,\nAmber Computer")
        e = yield Call("send_email", {"to": v["data"]["email"], "subject": f"Expedite request: {s['package']}",
                                      "body": body, "related_submittal": s["id"]},
                       f"{s['id']} threatens {r['activity_id']}; ask the vendor to expedite (needs approval).")
        expedite[s["id"]] = {"lt": lt, "email": e}
    decided: dict[str, str] = {}
    for _ in range(5):
        pend = {sid: x["email"]["data"]["action_id"] for sid, x in expedite.items()
                if x["email"]["ok"] and sid not in decided}
        if not pend:
            break
        wake = yield Call("wait_for_events", {"reason": "Waiting for approval of expedite emails."},
                          "Blocked on human approval.")
        for n in wake["data"]["notifications"]:
            for sid, aid in pend.items():
                if n["payload"].get("action_id") == aid and n["kind"] in ("action_executed", "action_rejected", "action_failed"):
                    decided[sid] = n["kind"]
    items = []
    for r in results:
        sid = r["submittal_id"]
        text = (f"{r['activity']}: float {r['float_days']} days "
                f"({'at risk by ' + str(r['delay_days']) + ' days' if r['at_risk'] else 'protected'}).")
        src, conf = list(r["sources"]), r["confidence"]
        if sid in expedite:
            lt = expedite[sid]["lt"]["data"]
            text += f" Typical lead time {lt['p50_days']}-{lt['p80_days']} days; expedite email {decided.get(sid, 'pending')}."
            src += lt["sources"]
        items.append(_item(sid, text, conf, src))
    return {"summary": f"{len(at_risk)} of {len(results)} open submittals threaten the schedule; "
                       f"{len(expedite)} expedite emails drafted for approval.",
            "items": items, "needs_human": []}
