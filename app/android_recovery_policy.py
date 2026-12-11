"""Host-local recovery budget; callers must serialize recovery per instance."""
from dataclasses import dataclass
import time


@dataclass
class RecoveryBudget:
    attempts: int = 0
    last_attempt: float | None = None


class AndroidRecoveryPolicy:
    def __init__(self, max_attempts: int = 3, cooldown_seconds: float = 60,
                 clock=time.monotonic):
        if max_attempts < 1 or cooldown_seconds <= 0:
            raise ValueError("Recovery limits must be positive")
        self.max_attempts = max_attempts
        self.cooldown_seconds = cooldown_seconds
        self.clock = clock
        self._budgets: dict[str, RecoveryBudget] = {}

    def reserve_attempt(self, instance_id: str, health_state: str) -> str:
        if not instance_id.strip():
            raise ValueError("Instance identifier required")
        if health_state != "game_stopped":
            return "not_eligible"
        budget = self._budgets.setdefault(instance_id, RecoveryBudget())
        now = self.clock()
        if budget.attempts >= self.max_attempts:
            return "retry_limit"
        if budget.last_attempt is not None and now - budget.last_attempt < self.cooldown_seconds:
            return "cooldown"
        budget.attempts += 1
        budget.last_attempt = now
        return "allowed"

    def reset_after_verified_recovery(self, instance_id: str) -> None:
        """Call only after sustained, independently verified healthy operation."""
        self._budgets.pop(instance_id, None)
