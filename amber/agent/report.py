"""Final-report validation and enrichment: this is where "never make things up" is enforced."""
from __future__ import annotations

from jsonschema import Draft7Validator

from ..tools.control import REPORT_SCHEMA


def check_report(report, seen_sources: set[str]) -> tuple[list[str], list[str]]:
    """Return (schema problems, citation problems).

    A citation problem is any source the agent cites that no tool returned in this job."""
    if not isinstance(report, dict):
        return ["report must be an object"], []
    schema = [f"{'/'.join(map(str, e.path)) or 'report'}: {e.message}"
              for e in Draft7Validator(REPORT_SCHEMA).iter_errors(report)]
    if schema:
        return schema, []
    citations = []
    for item in report["items"]:
        bad = [s for s in item["sources"] if s not in seen_sources]
        if bad:
            citations.append(f"item {item['id']}: cites {bad}, which no tool returned in this job")
    return [], citations


def finalize_report(job: dict, report: dict, problems: list[str], seen_sources: set[str],
                    actions: list[dict], min_confidence: float, usage: dict, today: str) -> dict:
    """Quarantine unverifiable items, flag low confidence, and attach ground truth from the ledger."""
    verified, quarantined = [], []
    for item in report.get("items", []):
        if all(s in seen_sources for s in item.get("sources", [])) and item.get("sources"):
            verified.append(item)
        else:
            quarantined.append({**item, "reason": "cited sources that no tool returned in this job"})
    needs_human = list(report.get("needs_human", []))
    flagged = {h.get("ref") for h in needs_human}
    for item in verified:
        if item["confidence"] < min_confidence and item["id"] not in flagged:
            needs_human.append({"question": f"Please confirm: {item['finding']}",
                                "reason": f"confidence {item['confidence']:.2f} is below the {min_confidence:.2f} threshold",
                                "ref": item["id"]})
    for item in quarantined:
        needs_human.append({"question": f"Unverified claim about {item['id']}: {item['finding']}",
                            "reason": item["reason"], "ref": item["id"]})
    return {
        "job_id": job["job_id"],
        "goal": job["goal"],
        "completed_on": today,
        "data_origin": "synthetic",
        "summary": report.get("summary", ""),
        "items": verified,
        "unverified_items": quarantined,
        "needs_human": needs_human,
        "actions": [{"action_id": a["action_id"], "tool": a["tool"], "status": a["status"],
                     "args": a["args"]} for a in actions if a["kind"] != "question"],
        "open_questions": [{"action_id": a["action_id"], "question": a["args"].get("question"),
                            "status": a["status"]} for a in actions if a["kind"] == "question"],
        "validation_problems": problems,
        "metrics": {"planner_turns": job["steps"], **usage},
    }
