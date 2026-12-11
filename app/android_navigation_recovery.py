"""Recovery policy for verified navigation obstructions; no automatic taps."""
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class NavigationRecovery:
    loading_timeout: float = 90
    connection_timeout: float = 60
    max_restarts: int = 2

    def __post_init__(self):
        if any(not math.isfinite(v) or v <= 0 for v in (self.loading_timeout, self.connection_timeout)):
            raise ValueError("Timeouts must be positive and finite")
        if type(self.max_restarts) is not int or self.max_restarts < 0:
            raise ValueError("Invalid restart budget")

    def decision(self, obstruction: str, elapsed: float, restart_count: int,
                 action_outcome_unknown: bool = False) -> str:
        if not math.isfinite(elapsed) or elapsed < 0 or type(restart_count) is not int or restart_count < 0:
            raise ValueError("Invalid recovery state")
        if action_outcome_unknown:
            return "reconcile_action"
        if obstruction == "clear":
            return "verify_screen"
        if obstruction == "loading" and elapsed < self.loading_timeout:
            return "wait"
        if obstruction == "connection_error":
            return "wait_for_connection" if elapsed < self.connection_timeout else "network_review"
        if obstruction != "loading":
            return "operator_review"
        if restart_count >= self.max_restarts:
            return "recovery_exhausted"
        return "request_controlled_restart"
