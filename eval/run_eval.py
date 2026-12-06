"""Functional evaluation: every scenario, deterministic planner, no API key needed.

    python -m eval.run_eval
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from .harness import check_invariants, drive
from .readme_tools import update_block
from .scenarios import SCENARIOS


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--update-readme", action="store_true")
    args = ap.parse_args()
    rows, failures = [], 0
    for sc in SCENARIOS:
        t0 = time.time()
        o = drive(sc)
        problems = check_invariants(o) + sc.expect(o)
        o.close()
        ok = not problems
        failures += 0 if ok else 1
        rows.append({"scenario": sc.name, "passed": ok, "problems": problems, "seconds": round(time.time() - t0, 2)})
        print(f"{'PASS' if ok else 'FAIL'}  {sc.name:<34} {rows[-1]['seconds']:>5}s  {sc.description}")
        for p in problems:
            print(f"        - {p}")
    passed = sum(r["passed"] for r in rows)
    print(f"\n{passed}/{len(rows)} scenarios passed")
    out = Path("eval/results")
    out.mkdir(parents=True, exist_ok=True)
    (out / "functional.json").write_text(json.dumps({"passed": passed, "total": len(rows), "rows": rows}, indent=2))
    if args.update_readme:
        t = ["| Scenario | What it proves | Result | Run time |", "|---|---|---|---|"]
        for sc, r in zip(SCENARIOS, rows):
            t.append(f"| `{sc.name}` | {sc.description} | {'pass' if r['passed'] else 'FAIL'} | {r['seconds']} s |")
        t.append(f"\n**{passed}/{len(rows)} scenarios pass.** Run time is the whole job (many simulated days) with the "
                 "offline planner, i.e. the runtime's own overhead without any model latency.")
        update_block("FUNCTIONAL", "\n".join(t))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
