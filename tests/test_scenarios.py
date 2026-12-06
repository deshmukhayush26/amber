import pytest

from eval.harness import check_invariants, drive
from eval.scenarios import SCENARIOS


@pytest.mark.parametrize("sc", SCENARIOS, ids=lambda s: s.name)
def test_scenario(sc):
    o = drive(sc)
    try:
        assert check_invariants(o) + sc.expect(o) == []
    finally:
        o.close()
