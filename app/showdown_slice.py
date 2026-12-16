"""Cooperative time budget for a single nest visit; no background workers."""
from dataclasses import dataclass, field
from time import monotonic
from typing import Callable

@dataclass
class VisitBudget:
    clock: Callable[[], float] = monotonic
    started: float = field(init=False)
    def __post_init__(self):
        self.started = self.clock()

    def remaining_seconds(self):
        return max(0.0, 900.0 - (self.clock() - self.started))

    def can_start(self, estimated_seconds, *, reserve_seconds=30):
        if type(estimated_seconds) not in (int, float) or type(reserve_seconds) not in (int, float):
            return False
        return (estimated_seconds >= 0 and reserve_seconds >= 0
                and self.remaining_seconds() > 0
                and estimated_seconds + reserve_seconds <= self.remaining_seconds())

def run_step(budget, operation, *, estimated_seconds):
    """Adapter must honor the supplied timeout and persist uncertain actions."""
    if not budget.can_start(estimated_seconds):
        return "rotate"
    return operation(timeout_seconds=max(0.0, budget.remaining_seconds() - 30))
