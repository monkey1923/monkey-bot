"""Rotation timing policy; callers must serialize actions and verify safe handoff."""
from dataclasses import dataclass
import math
import time


@dataclass(frozen=True)
class RotationDeadline:
    started_at: float
    duration_minutes: int = 15

    def __post_init__(self):
        if not math.isfinite(self.started_at):
            raise ValueError("Invalid start time")
        if type(self.duration_minutes) is not int or self.duration_minutes < 1:
            raise ValueError("Duration must be a positive integer")

    @classmethod
    def begin(cls, duration_minutes: int = 15):
        return cls(time.monotonic(), duration_minutes)

    def remaining(self, now: float) -> float:
        if not math.isfinite(now) or now < self.started_at:
            raise ValueError("Invalid monotonic timestamp")
        return max(0.0, self.started_at + self.duration_minutes * 60 - now)

    def decision(self, now: float, action_in_progress: bool,
                 next_action_seconds: float = 0) -> str:
        if not math.isfinite(next_action_seconds) or next_action_seconds < 0:
            raise ValueError("Invalid action duration")
        remaining = self.remaining(now)
        if action_in_progress:
            return "finish_or_safely_abort_action"
        if remaining == 0 or next_action_seconds >= remaining:
            return "rotate"
        return "continue"
