import random

import pytest

from amber.agent.executor import Executor
from amber.world import World
from eval import run_chaos
from eval.harness import check_invariants, drive
from eval.scenarios import BY_NAME


def test_sampled_crash_runs_match_baseline():
    r = run_chaos.run_scenario("chase_baseline", stride=9, multi=5, rng=random.Random(3))
    assert r["baseline_problems"] == []
    assert r["single"]["passed"] == r["single"]["runs"] > 5
    assert r["multi"]["passed"] == r["multi"]["runs"]
    assert r["duplicate_emails"] == 0
    assert r["single"]["crashes_injected"] >= r["single"]["runs"]  # crashes really happened


def test_crash_after_email_sent_but_before_ledger_commit_does_not_resend():
    sc = BY_NAME["chase_baseline"]
    base = drive(sc)
    n_mail = len(base.outbound)
    base.close()
    # find a crash point in the dangerous window by trying them all and checking mail counts
    from amber.agent.hooks import CrashHooks
    probe = drive(sc)
    total = probe.hook_points
    probe.close()
    for k in range(1, total + 1):
        o = drive(sc, [k])
        assert len(o.outbound) == n_mail and check_invariants(o) == [], f"hook {k}"
        o.close()


def test_harness_detects_mail_duplication(monkeypatch):
    """Mutation test: if the mail sink stopped deduplicating, the chaos run must notice."""
    import uuid
    orig = World.send_mail
    monkeypatch.setattr(World, "send_mail", lambda self, key, *a, **k: orig(self, f"{key}:{uuid.uuid4()}", *a, **k))
    r = run_chaos.run_scenario("chase_baseline", stride=4, multi=0, rng=random.Random(1))
    assert r["single"]["passed"] < r["single"]["runs"]


def test_harness_detects_missing_recovery(monkeypatch):
    """Mutation test: with crash recovery disabled, some crash runs must diverge."""
    monkeypatch.setattr(Executor, "recover", lambda self: 0)
    r = run_chaos.run_scenario("chase_baseline", stride=4, multi=0, rng=random.Random(1))
    assert r["single"]["passed"] < r["single"]["runs"]
