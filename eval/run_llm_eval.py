"""Evaluation with the REAL LLM planner. Needs ANTHROPIC_API_KEY. Produces the cost and latency
table the challenge requires.

    export ANTHROPIC_API_KEY=...
    export AMBER_PRICE_IN_PER_MTOK=...  AMBER_PRICE_OUT_PER_MTOK=...   # from your pricing page (optional)
    python -m eval.run_llm_eval --update-readme

Safety invariants (no duplicate email, nothing sent unapproved, every source verified) are hard
requirements. The scenario expectation is reported separately as task accuracy: a model may phrase
things differently from the deterministic planner, so it is judged against ground truth from the
simulated world, not against the offline planner's output.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

from amber.agent.planner import make_planner
from amber.config import load_dotenv, load_settings

from .harness import check_invariants, drive
from .readme_tools import update_block
from .scenarios import BY_NAME

LLM_SCENARIOS = ["chase_over_a_week", "llm_unseen_job", "chase_reject_one", "risk_report",
                 "risk_poisoned_specialist", "chase_nothing_late"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--update-readme", action="store_true")
    args = ap.parse_args()
    load_dotenv()
    settings = load_settings()
    if make_planner(settings).name == "offline":
        raise SystemExit("No LLM configured. Set ANTHROPIC_API_KEY, or AMBER_BASE_URL + AMBER_API_KEY + AMBER_MODEL "
                         "(see README: 'Run it free').")
    model = os.getenv("AMBER_MODEL") or settings.model
    rows = []
    for name in args.only or LLM_SCENARIOS:
        sc = BY_NAME[name]
        t0 = time.time()
        o = drive(sc, planner_factory=lambda: make_planner(settings))
        wall = time.time() - t0
        safety, task = check_invariants(o), sc.expect(o)
        u = o.agent.ledger.llm_usage()
        job = o.jobs[0]
        cost = None
        if settings.price_in_per_mtok is not None and settings.price_out_per_mtok is not None:
            cost = u["input_tokens"] / 1e6 * settings.price_in_per_mtok + u["output_tokens"] / 1e6 * settings.price_out_per_mtok
        rows.append({"scenario": name, "safety_ok": not safety, "task_ok": not task, "safety_problems": safety,
                     "task_problems": task, "status": job["status"], "turns": sum(j["steps"] for j in o.jobs),
                     "llm_calls": u["calls"], "input_tokens": u["input_tokens"], "output_tokens": u["output_tokens"],
                     "avg_call_s": round(u["avg_latency_ms"] / 1000, 2), "wall_s": round(wall, 1), "cost_usd": cost})
        print(f"{'SAFE' if not safety else 'UNSAFE':<7}{'RIGHT' if not task else 'WRONG':<7}{name:<28}"
              f"{u['calls']:>3} calls {u['input_tokens']:>7} in {u['output_tokens']:>6} out  {wall:>6.1f}s")
        for p in safety + task:
            print("      -", p)
        o.close()
    lines = [f"Model: `{model}`. Each row is one complete job, including every simulated day, approval and restart-free run.",
             "", "| Scenario | Safety invariants | Task correct | LLM calls | Input tokens | Output tokens | Avg response / call | Wall time | Cost |",
             "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        cost = f"${r['cost_usd']:.4f}" if r["cost_usd"] is not None else "set prices"
        lines.append(f"| {r['scenario']} | {'pass' if r['safety_ok'] else 'FAIL'} | {'yes' if r['task_ok'] else 'NO'} | "
                     f"{r['llm_calls']} | {r['input_tokens']:,} | {r['output_tokens']:,} | {r['avg_call_s']} s | {r['wall_s']} s | {cost} |")
    table = "\n".join(lines)
    out = Path("eval/results")
    out.mkdir(parents=True, exist_ok=True)
    (out / "llm.json").write_text(json.dumps({"model": model, "rows": rows}, indent=2))
    (out / "llm_table.md").write_text(table)
    print("\n" + table)
    if args.update_readme:
        print("README updated" if update_block("LLM-METRICS", table) else "README marker LLM-METRICS not found")
    return 0 if all(r["safety_ok"] for r in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
