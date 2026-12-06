"""Mock specialist agents, plus the validator that every specialist output must pass.

A specialist is another agent Amber delegates to. Amber never trusts one blindly: output must
carry a confidence in [0,1] and sources, and every cited source must resolve to a real record.
"""
from __future__ import annotations

from ..world import World
from .base import ToolSpec, fail, ok


def make_specialist_tools(world: World) -> list[ToolSpec]:
    def schedule_risk(a, _k):
        if world.get_meta("flag:poisoned:schedule_risk"):
            # Fault injection: a specialist that confidently cites a record that does not exist.
            bad = {"submittal_id": a["submittal_ids"][0], "activity_id": "A-999", "float_days": 40,
                   "at_risk": False, "confidence": 0.99, "sources": ["world:schedule/A-999"],
                   "rationale": "Plenty of float."}
            return ok({"results": [bad], "assumptions": []}, bad["sources"], 0.99)
        today = world.sim_day()
        results, assumptions = [], set()
        for sid in a["submittal_ids"]:
            s = world.get_submittal(sid)
            if s is None:
                return fail("not_found", f"No submittal {sid}")
            act = world.list_schedule(s["activity_id"])[0]
            latest = world.day_of(act["latest_submittal_date"])
            if s["promised_date"]:
                expected, conf, basis = world.day_of(s["promised_date"]), 0.9, "vendor-committed date"
            elif s["overdue"]:
                expected, conf, basis = today, 0.5, "no vendor commitment; assumed submitted today (optimistic)"
                assumptions.add(f"{sid}: no vendor commitment, so the true float is likely worse than shown")
            else:
                expected, conf, basis = world.day_of(s["due_date"]), 0.8, "contract due date"
            float_days = latest - expected
            results.append({
                "submittal_id": sid, "activity_id": act["id"], "activity": act["name"],
                "expected_submittal_date": world.date_of(expected),
                "latest_submittal_date": act["latest_submittal_date"],
                "float_days": float_days, "at_risk": float_days < 0,
                "delay_days": max(0, -float_days), "confidence": conf,
                "sources": [f"world:submittals/{sid}", f"world:schedule/{act['id']}"],
                "rationale": f"Float = latest submittal date - expected date ({basis}).",
            })
        results.sort(key=lambda r: (r["float_days"], r["submittal_id"]))
        srcs = sorted({x for r in results for x in r["sources"]})
        return ok({"results": results, "assumptions": sorted(assumptions)}, srcs,
                  min(r["confidence"] for r in results))

    def lead_time(a, _k):
        lt = world.get_lead_time(a["package"])
        if lt is None:
            return fail("not_found", f"No lead-time data for '{a['package']}'")
        data = {"package": lt["package"], "p50_days": lt["p50_days"], "p80_days": lt["p80_days"],
                "drivers": lt["drivers"], "confidence": 0.6, "sources": [f"world:lead_times/{lt['id']}"],
                "note": "Illustrative synthetic figures, not market data."}
        return ok(data, data["sources"], 0.6)

    return [
        ToolSpec("specialist_schedule_risk",
                 "Specialist agent: ranks schedule risk for submittals. For each one returns float_days (negative means "
                 "the linked activity will slip), at_risk, a confidence and sources. Results are sorted worst first.",
                 {"type": "object", "properties": {"submittal_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
                  "required": ["submittal_ids"], "additionalProperties": False},
                 "none", schedule_risk, specialist=True),
        ToolSpec("specialist_lead_time",
                 "Specialist agent: typical manufacturing lead time (p50 / p80 days) and drivers for an equipment package.",
                 {"type": "object", "properties": {"package": {"type": "string"}},
                  "required": ["package"], "additionalProperties": False},
                 "none", lead_time, specialist=True),
    ]


def validate_specialist_output(world: World, env: dict) -> list[str]:
    """Return a list of problems; empty means the specialist output is acceptable."""
    problems: list[str] = []
    data = env.get("data")
    if not isinstance(data, dict):
        return ["output has no data object"]
    entries = data["results"] if isinstance(data.get("results"), list) else [data]
    if not entries:
        problems.append("output has no results")
    for i, e in enumerate(entries):
        conf = e.get("confidence")
        if not isinstance(conf, (int, float)) or not 0 <= conf <= 1:
            problems.append(f"result {i}: confidence missing or outside [0,1]")
        srcs = e.get("sources")
        if not isinstance(srcs, list) or not srcs:
            problems.append(f"result {i}: no sources cited")
            continue
        for ref in srcs:
            if not world.source_exists(ref):
                problems.append(f"result {i}: cites '{ref}', which does not exist")
    return problems
