"""Procurement tools: read tools, one reversible write, one irreversible write."""
from __future__ import annotations

from ..world import World
from .base import ToolSpec, fail, ok

DATE = {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"}


def make_procurement_tools(world: World) -> list[ToolSpec]:
    def list_submittals(a, _k):
        items = world.list_submittals(a.get("overdue_only", False), a.get("status"), a.get("vendor"), a.get("package"))
        return ok(
            {"today": world.today(), "sim_day": world.sim_day(), "count": len(items), "items": items},
            [f"world:submittals/{s['id']}" for s in items],
        )

    def get_submittal(a, _k):
        s = world.get_submittal(a["submittal_id"])
        return ok(s, [f"world:submittals/{s['id']}"]) if s else fail("not_found", f"No submittal {a['submittal_id']}")

    def list_schedule(a, _k):
        items = world.list_schedule(a.get("activity_id"))
        if a.get("activity_id") and not items:
            return fail("not_found", f"No activity {a['activity_id']}")
        return ok({"items": items}, [f"world:schedule/{i['id']}" for i in items])

    def get_vendor(a, _k):
        v = world.get_vendor(a["name"])
        return ok(v, [f"world:vendors/{v['id']}"]) if v else fail("not_found", f"No unique vendor matching '{a['name']}'")

    def read_inbox(a, _k):
        items = world.read_inbox(a.get("since_day", 0))
        return ok({"today": world.today(), "sim_day": world.sim_day(), "count": len(items), "items": items},
                  [f"world:mail/{m['id']}" for m in items])

    def update_submittal(a, _k):
        try:
            res = world.update_submittal(a["submittal_id"], a.get("promised_date"), a.get("status"), a.get("note"))
        except (KeyError, ValueError) as e:
            return fail("invalid_update", str(e))
        return ok({"updated": res["after"]}, [f"world:submittals/{a['submittal_id']}"], undo=res["before"])

    def send_email(a, idem_key):
        res = world.send_mail(idem_key or "", a["to"], a["subject"], a["body"], a.get("related_submittal"))
        return ok({"message_id": res["message_id"], "to": a["to"], "subject": a["subject"],
                   "delivered_before": res["duplicate"]}, [f"world:mail/{res['message_id']}"])

    return [
        ToolSpec("list_submittals",
                 "List submittals from the project submittal log. Each item has id, package, vendor, due_date, "
                 "status (not_received | submitted | approved), promised_date (vendor commitment, may be null), "
                 "last_chased_day, activity_id, overdue and days_overdue. Returns today's simulated date.",
                 {"type": "object", "properties": {
                     "overdue_only": {"type": "boolean"},
                     "status": {"type": "string", "enum": ["not_received", "submitted", "approved"]},
                     "vendor": {"type": "string"}, "package": {"type": "string"}},
                  "additionalProperties": False}, "none", list_submittals),
        ToolSpec("get_submittal", "Fetch one submittal by id (e.g. S-001).",
                 {"type": "object", "properties": {"submittal_id": {"type": "string"}},
                  "required": ["submittal_id"], "additionalProperties": False}, "none", get_submittal),
        ToolSpec("list_schedule",
                 "List schedule activities with need_date, lead_time_days, review_days and the latest_submittal_date "
                 "that still protects the need date.",
                 {"type": "object", "properties": {"activity_id": {"type": "string"}},
                  "additionalProperties": False}, "none", list_schedule),
        ToolSpec("get_vendor", "Look up a vendor (name, id, contact email) by name.",
                 {"type": "object", "properties": {"name": {"type": "string"}},
                  "required": ["name"], "additionalProperties": False}, "none", get_vendor),
        ToolSpec("read_inbox",
                 "Read inbound email received on or after a simulated day number. Each message lists the submittal "
                 "it relates to. Read the body yourself; do not guess dates.",
                 {"type": "object", "properties": {"since_day": {"type": "integer", "minimum": 0}},
                  "additionalProperties": False}, "none", read_inbox),
        ToolSpec("update_submittal",
                 "Update the submittal log: record a vendor-committed promised_date (YYYY-MM-DD), a status, or a note. "
                 "Reversible (the previous values are stored), so it runs without approval.",
                 {"type": "object", "properties": {"submittal_id": {"type": "string"}, "promised_date": DATE,
                                                   "status": {"type": "string", "enum": ["not_received", "submitted", "approved"]},
                                                   "note": {"type": "string"}},
                  "required": ["submittal_id"], "additionalProperties": False}, "reversible", update_submittal),
        ToolSpec("send_email",
                 "Send an email to a vendor. IRREVERSIBLE: the runtime holds it until a human approves, and returns "
                 "status 'pending_approval'. You will be notified of the decision. Identical emails are blocked.",
                 {"type": "object", "properties": {"to": {"type": "string"}, "subject": {"type": "string"},
                                                   "body": {"type": "string"}, "related_submittal": {"type": "string"}},
                  "required": ["to", "subject", "body"], "additionalProperties": False}, "irreversible", send_email),
    ]
