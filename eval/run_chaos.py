"""Crash-recovery evaluation.

For each scenario we first run once with no crash and record the final state (the baseline) and
how many crash hook points the run passes through (N). Then:

  1. EXHAUSTIVE SINGLE CRASH: for every k in 1..N, run again and kill the agent at hook point k,
     restart it from the same database files, and let it finish.
  2. RANDOM MULTI CRASH: seeded random runs that kill the agent 2-4 times.

A run passes only if (a) every invariant holds (no duplicate email, no email without an approved
action, every source verified, ...), (b) the scenario's own expectations hold, and (c) the final
world, report and ledger state is IDENTICAL to the no-crash baseline.

    python -m eval.run_chaos                 # full run
    python -m eval.run_chaos --stride 5      # every 5th hook point (quick)
"""
from __future__ import annotations

import argparse
import json
import random
import time
from pathlib import Path

from .harness import check_invariants, drive
from .readme_tools import update_block
from .scenarios import BY_NAME, CHAOS_SCENARIOS


def judge(sc, o, baseline_sig) -> list[str]:
    problems = check_invariants(o) + sc.expect(o)
    if o.signature() != baseline_sig:
        problems.append("final state differs from the no-crash baseline")
    return problems


def run_scenario(name: str, stride: int, multi: int, rng: random.Random) -> dict:
    sc = BY_NAME[name]
    base = drive(sc)
    base_problems = check_invariants(base) + sc.expect(base)
    sig, n = base.signature(), base.hook_points
    base.close()
    res = {"scenario": name, "hook_points": n, "baseline_problems": base_problems,
           "single": {"runs": 0, "passed": 0, "crashes_injected": 0}, "multi": {"runs": 0, "passed": 0, "crashes_injected": 0},
           "duplicate_emails": 0, "failures": []}
    for k in range(1, n + 1, stride):
        o = drive(sc, [k])
        problems = judge(sc, o, sig)
        res["single"]["runs"] += 1
        res["single"]["crashes_injected"] += o.crashes
        res["single"]["passed"] += not problems
        res["duplicate_emails"] += sum("duplicate email" in p for p in problems)
        if problems:
            res["failures"].append({"plan": [k], "problems": problems})
        o.close()
    for _ in range(multi):
        plan = [rng.randint(1, max(2, n // 2)) for _ in range(rng.randint(2, 4))]
        o = drive(sc, plan)
        problems = judge(sc, o, sig)
        res["multi"]["runs"] += 1
        res["multi"]["crashes_injected"] += o.crashes
        res["multi"]["passed"] += not problems
        res["duplicate_emails"] += sum("duplicate email" in p for p in problems)
        if problems:
            res["failures"].append({"plan": plan, "problems": problems})
        o.close()
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stride", type=int, default=1, help="test every Nth hook point (1 = all)")
    ap.add_argument("--multi", type=int, default=25, help="random multi-crash runs per scenario")
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--only", nargs="*", help="scenario names (default: the chaos set)")
    ap.add_argument("--update-readme", action="store_true")
    args = ap.parse_args()
    rng = random.Random(args.seed)
    results, t0 = [], time.time()
    print(f"{'scenario':<28}{'hooks':>6}{'single-crash':>16}{'multi-crash':>14}{'dup emails':>12}{'crashes':>9}")
    for name in args.only or CHAOS_SCENARIOS:
        r = run_scenario(name, args.stride, args.multi, rng)
        results.append(r)
        s, m = r["single"], r["multi"]
        print(f"{name:<28}{r['hook_points']:>6}{s['passed']:>9}/{s['runs']:<6}{m['passed']:>8}/{m['runs']:<5}"
              f"{r['duplicate_emails']:>12}{s['crashes_injected'] + m['crashes_injected']:>9}")
        if r["baseline_problems"]:
            print("   BASELINE PROBLEMS:", r["baseline_problems"])
    runs = sum(r["single"]["runs"] + r["multi"]["runs"] for r in results)
    passed = sum(r["single"]["passed"] + r["multi"]["passed"] for r in results)
    crashes = sum(r["single"]["crashes_injected"] + r["multi"]["crashes_injected"] for r in results)
    dups = sum(r["duplicate_emails"] for r in results)
    print(f"\nTOTAL: {passed}/{runs} crash runs recovered to the exact no-crash state; "
          f"{crashes} crashes injected; {dups} duplicate emails; {time.time() - t0:.0f}s")
    for r in results:
        for f in r["failures"][:3]:
            print(f"FAILURE {r['scenario']} plan={f['plan']}: {f['problems']}")
    out = Path("eval/results")
    out.mkdir(parents=True, exist_ok=True)
    (out / "chaos.json").write_text(json.dumps(
        {"total_runs": runs, "passed": passed, "crashes_injected": crashes, "duplicate_emails": dups,
         "seed": args.seed, "stride": args.stride, "results": results}, indent=2))
    if args.update_readme:
        t = ["| Scenario | Crash points in one run | Single-crash runs recovered | Multi-crash runs recovered | Duplicate emails |",
             "|---|---|---|---|---|"]
        for r in results:
            s_, m_ = r["single"], r["multi"]
            t.append(f"| `{r['scenario']}` | {r['hook_points']} | {s_['passed']}/{s_['runs']} | {m_['passed']}/{m_['runs']} | {r['duplicate_emails']} |")
        t.append(f"\n**Total: {passed}/{runs} crash runs ended in exactly the same state as the run that never crashed "
                 f"({crashes} process deaths injected, {dups} duplicate emails).** Seed {args.seed}, stride {args.stride}.")
        update_block("CHAOS", "\n".join(t))
    return 0 if passed == runs and not any(r["baseline_problems"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
