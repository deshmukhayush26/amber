"""Command-line interface: ``python -m amber <command>`` (or ``amber <command>`` once installed)."""
from __future__ import annotations

import argparse
import json
import sys

from .agent.hooks import parse_crash_spec
from .agent.runtime import Agent
from .config import load_dotenv, load_settings
from .sim_data import build_world
from .world import World


def _agent(args) -> Agent:
    settings = load_settings(args.data_dir)
    hooks = parse_crash_spec(getattr(args, "crash_at", None))
    return Agent(settings, planner_kind=getattr(args, "planner", None), hooks=hooks)


def _fmt_event(e: dict) -> str:
    p, k = e["payload"], e["kind"]
    day = f"[day {e['sim_day']:>2}]"
    if k == "agent_note":
        return f"{day} NOTE      {p['text']}"
    if k == "tool_call":
        status = "ok" if p["ok"] else f"FAILED ({p['error']['code']})"
        retry = f", {p['attempts']} attempts" if p["attempts"] > 1 else ""
        return f"{day} CALL      {p['tool']} {json.dumps(p['args'])[:90]} -> {status}{retry}, {p['sources']} sources"
    if k == "tool_retry":
        return f"{day} RETRY     {p['tool']} attempt {p['attempt']}: {p['error']}"
    if k == "approval_requested":
        return f"{day} APPROVAL? {p['action_id']} {p['tool']} to {p['args'].get('to', '')}: {p['args'].get('subject', '')}"
    if k in ("approval_granted", "approval_rejected"):
        return f"{day} DECISION  {p['action_id']} {k.split('_')[1].upper()} {p.get('note', '')}"
    if k == "action_executed":
        return f"{day} EXECUTED  {p['action_id']} {p['tool']}"
    if k == "duplicate_suppressed":
        return f"{day} BLOCKED   duplicate {p['tool']} (same as {p['original']})"
    if k == "specialist_rejected":
        return f"{day} REJECTED  {p['tool']} output: {'; '.join(p['problems'])}"
    if k == "question_asked":
        return f"{day} ASK HUMAN {p['action_id']}: {p['question']}"
    if k == "question_answered":
        return f"{day} ANSWER    {p['action_id']}: {p['answer']}"
    if k == "recovered_action":
        return f"{day} RECOVERED {p['action_id']} (was {p['was']}) after restart"
    if k == "waiting":
        return f"{day} WAITING   {p['reason']}"
    if k == "resumed":
        return f"{day} RESUMED   on {', '.join(p['notifications']) or 'timer'}"
    return f"{day} {k.upper():<9} {json.dumps(p)[:110]}"


def _print_report(r: dict) -> None:
    print(f"\n=== REPORT {r['job_id']} ({r['completed_on']}) | data: {r['data_origin']} ===")
    print(r["summary"], "\n")
    for it in r["items"]:
        print(f"* {it['id']}  confidence {it['confidence']:.2f}\n  {it['finding']}\n  sources: {', '.join(it['sources'])}")
    for it in r["unverified_items"]:
        print(f"* UNVERIFIED {it['id']}: {it['finding']}")
    if r["needs_human"]:
        print("\nNeeds a human:")
        for h in r["needs_human"]:
            print(f"  - {h['question']}  ({h['reason']})")
    print("\nActions:")
    for a in r["actions"]:
        print(f"  {a['action_id']} {a['tool']:<16} {a['status']:<10} {a['args'].get('subject') or a['args'].get('submittal_id', '')}")
    m = r["metrics"]
    print(f"\nMetrics: {m['planner_turns']} planner turns, {m['calls']} LLM calls, "
          f"{m['input_tokens']} in / {m['output_tokens']} out tokens")


def cmd_init(args):
    settings = load_settings(args.data_dir)
    build_world(settings.world_db, args.seed)
    settings.ledger_db.unlink(missing_ok=True)
    for suffix in ("-wal", "-shm"):
        (settings.ledger_db.parent / (settings.ledger_db.name + suffix)).unlink(missing_ok=True)
    print(f"Synthetic Project Alpha created (seed {args.seed}) in {settings.data_dir}. Simulated day 0.")


def cmd_submit(args):
    a = _agent(args)
    job_id = a.submit(args.goal)
    _show_job(a, job_id)


def _show_job(a: Agent, job_id: str) -> None:
    job = a.ledger.get_job(job_id)
    print(f"{job_id}: {job['status']}  (planner: {job['planner']}, turns: {job['steps']}, sim day {a.world.sim_day()})")
    if job["error"]:
        print("  error:", job["error"])
    pend = [p for p in a.pending() if p["job_id"] == job_id]
    if pend:
        print(f"  {len(pend)} item(s) waiting for you. Run `amber pending`.")
    if job["status"] == "COMPLETED":
        _print_report(job["report"])


def cmd_status(args):
    a = _agent(args)
    jobs = [a.ledger.get_job(args.job)] if args.job else a.ledger.list_jobs()
    print(f"Simulated day {a.world.sim_day()} ({a.world.today()})")
    for j in jobs:
        print(f"  {j['job_id']}  {j['status']:<10} turns={j['steps']:<3} {j['goal'][:70]}")
    if not jobs:
        print("  no jobs yet")


def cmd_pending(args):
    a = _agent(args)
    items = a.pending()
    if not items:
        print("Nothing is waiting for you.")
    for p in items:
        if p["type"] == "approval":
            print(f"{p['action_id']} [{p['job_id']}] APPROVE? {p['tool']} to {p['args']['to']}\n"
                  f"    subject: {p['args']['subject']}\n    body: {p['args']['body'][:160].replace(chr(10), ' ')}...\n"
                  f"    read it in full: amber show {p['action_id']}")
        else:
            print(f"{p['action_id']} [{p['job_id']}] QUESTION: {p['args']['question']}\n"
                  f"    answer with: amber answer {p['action_id']} \"...\"")


def cmd_show(args):
    a = _agent(args)
    act = a.ledger.get_action(args.action_id)
    if act is None:
        sys.exit(f"error: no action {args.action_id}")
    print(f"{act['action_id']} [{act['job_id']}] {act['tool']}  status: {act['status']}  (created day {act['created_day']})")
    a_ = act["args"]
    if act["tool"] == "send_email":
        print(f"To:      {a_['to']}")
        print(f"Subject: {a_['subject']}")
        print(f"About:   {a_.get('related_submittal', '-')}")
        print()
        print(a_["body"])
    else:
        print(json.dumps(a_, indent=2))
    if act["status"] == "pending_approval":
        aid = act["action_id"]
        print()
        print(f'approve: amber approve {aid}    reject: amber approve {aid} --reject --note "why"')


def cmd_approve(args):
    a = _agent(args)
    ids = [p["action_id"] for p in a.pending() if p["type"] == "approval"] if args.all else [args.action_id]
    for aid in ids:
        act = a.approve(aid, approve=not args.reject, note=args.note or "")
        print(f"{aid}: {act['status']}")
    if not args.no_resume:
        for j in a.resume_ready():
            _show_job(a, j)


def cmd_answer(args):
    a = _agent(args)
    a.answer(args.action_id, args.text)
    print(f"{args.action_id}: answered")
    for j in a.resume_ready():
        _show_job(a, j)


def cmd_advance(args):
    a = _agent(args)
    a.advance(args.days)
    print(f"Simulated day is now {a.world.sim_day()} ({a.world.today()}).")
    for j in a.ledger.list_jobs():
        print(f"  {j['job_id']}: {j['status']}")


def cmd_resume(args):
    a = _agent(args)
    touched = a.resume_ready()
    print("Resumed:", ", ".join(touched) if touched else "nothing to do")
    for j in touched:
        _show_job(a, j)


def cmd_log(args):
    a = _agent(args)
    for e in a.ledger.events(args.job):
        print(_fmt_event(e))


def cmd_report(args):
    a = _agent(args)
    job = a.ledger.get_job(args.job)
    if not job["report"]:
        sys.exit(f"{args.job} has no report yet (status {job['status']}).")
    print(json.dumps(job["report"], indent=2) if args.json else "", end="")
    if not args.json:
        _print_report(job["report"])


def cmd_mail(args):
    w = World(load_settings(args.data_dir).world_db)
    for m in w.outbound_mail():
        print(f"day {m['day']:>2}  OUT  to {m['to']}: {m['subject']}")
    for m in w.read_inbox(0):
        print(f"day {m['day']:>2}  IN   from {m['from']}: {m['body']}")


def cmd_cost(args):
    a = _agent(args)
    s = a.settings
    u = a.ledger.llm_usage()
    used = [r[0] for r in a.ledger.conn.execute("SELECT DISTINCT model FROM llm_calls ORDER BY model")]
    model = ", ".join(used) if used else "none (offline test planner; no LLM was called)"
    print(f"Model: {model}\nLLM calls: {u['calls']}  input tokens: {u['input_tokens']}  output tokens: {u['output_tokens']}")
    print(f"Latency per call: avg {u['avg_latency_ms']} ms, max {u['max_latency_ms']} ms")
    if s.price_in_per_mtok is not None and s.price_out_per_mtok is not None:
        cost = u["input_tokens"] / 1e6 * s.price_in_per_mtok + u["output_tokens"] / 1e6 * s.price_out_per_mtok
        print(f"Estimated cost: ${cost:.4f} (using AMBER_PRICE_IN/OUT_PER_MTOK)")
    else:
        print("Set AMBER_PRICE_IN_PER_MTOK and AMBER_PRICE_OUT_PER_MTOK to see dollar cost.")
    for j in a.ledger.list_jobs():
        ju = a.ledger.llm_usage(j["job_id"])
        print(f"  {j['job_id']}: {ju['calls']} calls, {ju['input_tokens']} in, {ju['output_tokens']} out, avg {ju['avg_latency_ms']} ms")


def cmd_models(args):
    import os

    from .agent.compat import list_models

    base, key = os.getenv("AMBER_BASE_URL"), os.getenv("AMBER_API_KEY")
    if not (base and key):
        sys.exit("Set AMBER_BASE_URL and AMBER_API_KEY first (see README: 'Run it free').")
    for m in list_models(base, key):
        print(m)


def cmd_fault(args):
    w = World(load_settings(args.data_dir).world_db)
    w.set_fault(args.tool, args.times)
    print(f"Next {args.times} call(s) to {args.tool} will fail with a simulated outage.")


def cmd_poison(args):
    w = World(load_settings(args.data_dir).world_db)
    w.set_meta(f"flag:poisoned:{args.specialist}", "1")
    print(f"Specialist '{args.specialist}' will now return an output citing a record that does not exist.")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="amber", description="Amber Computer: durable, auditable procurement agent")
    p.add_argument("--data-dir", default=None, help="where world.db and ledger.db live (default ./data)")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_):
        sp = sub.add_parser(name, help=help_)
        sp.set_defaults(fn=fn)
        return sp

    sp = add("init", cmd_init, "create a fresh synthetic project and empty ledger")
    sp.add_argument("--seed", type=int, default=7)
    sp = add("submit", cmd_submit, "give Amber a job")
    sp.add_argument("goal")
    sp.add_argument("--planner", choices=["llm", "offline"])
    sp.add_argument("--crash-at", help="kill the process at a hook, e.g. after_effect:1")
    sp = add("status", cmd_status, "list jobs")
    sp.add_argument("job", nargs="?")
    add("pending", cmd_pending, "show approvals and questions waiting for you")
    sp = add("show", cmd_show, "show one action in full (e.g. the complete email before you approve it)")
    sp.add_argument("action_id")
    sp = add("approve", cmd_approve, "approve (or --reject) a held action")
    sp.add_argument("action_id", nargs="?")
    sp.add_argument("--all", action="store_true")
    sp.add_argument("--reject", action="store_true")
    sp.add_argument("--note")
    sp.add_argument("--no-resume", action="store_true")
    sp.add_argument("--crash-at", help="kill the process at a hook, e.g. after_effect:1")
    sp = add("answer", cmd_answer, "answer a question Amber asked")
    sp.add_argument("action_id")
    sp.add_argument("text")
    sp = add("advance", cmd_advance, "move the simulated clock forward N days")
    sp.add_argument("days", type=int, nargs="?", default=1)
    sp.add_argument("--crash-at")
    sp = add("resume", cmd_resume, "recover from a crash and continue any job that can progress")
    sp.add_argument("--crash-at")
    sp = add("log", cmd_log, "show the audit log")
    sp.add_argument("job", nargs="?")
    sp = add("report", cmd_report, "show a finished job's report")
    sp.add_argument("job")
    sp.add_argument("--json", action="store_true")
    add("mail", cmd_mail, "show the simulated mailbox")
    add("cost", cmd_cost, "tokens, latency and cost of LLM calls")
    add("models", cmd_models, "list model names offered by your OpenAI-compatible endpoint")
    sp = add("fault", cmd_fault, "inject transient failures into a tool")
    sp.add_argument("tool")
    sp.add_argument("times", type=int)
    sp = add("poison", cmd_poison, "make a specialist return untrustworthy output")
    sp.add_argument("specialist", choices=["schedule_risk"])
    return p


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    args = build_parser().parse_args(argv)
    if args.cmd == "approve" and not args.all and not args.action_id:
        sys.exit("give an action id, or use --all")
    try:
        args.fn(args)
    except (FileNotFoundError, KeyError, ValueError) as e:
        sys.exit(f"error: {e}")
    return 0
