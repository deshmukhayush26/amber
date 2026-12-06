"""Crash hooks: named points in the runtime where a process death can be simulated.

Used by the evaluation harness (exceptions, so thousands of crashes run in one process) and by
the CLI demo (``--crash-at after_effect:1`` really kills the process with exit code 137).
"""
from __future__ import annotations

import os
import sys
from collections import Counter

from ..errors import SimulatedCrash

# turn_planned     - the model's turn is saved, no tool has run yet
# before_effect    - an approved action is about to touch the outside world
# after_effect     - the outside world changed, the ledger does not know yet (the dangerous window)
# after_commit     - the ledger is up to date
# before_checkpoint- tools ran, their results are not yet saved into the job history
POINTS = ("turn_planned", "before_effect", "after_effect", "after_commit", "before_checkpoint")


class CrashHooks:
    def __init__(self, crash_global: int | None = None, crash_point: tuple[str, int] | None = None,
                 hard: bool = False):
        self.crash_global = crash_global
        self.crash_point = crash_point
        self.hard = hard
        self.count = 0
        self.by_point: Counter[str] = Counter()

    def point(self, name: str) -> None:
        self.count += 1
        self.by_point[name] += 1
        hit = self.crash_global == self.count or (
            self.crash_point is not None and self.crash_point[0] == name
            and self.by_point[name] == self.crash_point[1])
        if hit:
            if self.hard:
                sys.stderr.write(f"\n*** SIMULATED CRASH at '{name}' (hook #{self.count}). Process killed. ***\n")
                sys.stderr.flush()
                os._exit(137)
            raise SimulatedCrash(name, self.count)


def parse_crash_spec(spec: str | None) -> CrashHooks:
    """``after_effect`` or ``after_effect:2`` (the 2nd time that point is reached)."""
    if not spec:
        return CrashHooks()
    name, _, nth = spec.partition(":")
    if name not in POINTS:
        raise ValueError(f"unknown crash point '{name}'. Choose from: {', '.join(POINTS)}")
    return CrashHooks(crash_point=(name, int(nth or 1)), hard=True)
