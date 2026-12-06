"""Exception types shared across the package."""
from __future__ import annotations


class TransientToolError(Exception):
    """A tool failed in a way that is worth retrying (outage, timeout)."""


class ReplayDivergence(Exception):
    """The offline planner's deterministic replay no longer matches the recorded history."""


class SimulatedCrash(BaseException):
    """Raised by crash hooks to simulate the process dying.

    Derives from BaseException so no ``except Exception`` block can swallow it.
    """

    def __init__(self, point: str, index: int):
        super().__init__(f"simulated crash at hook '{point}' (global hook #{index})")
        self.point = point
        self.index = index
