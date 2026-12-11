"""Navigation decision policy; screen and overlay evidence must be independently verified."""
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class NavigationObservation:
    instance_id: str
    session_id: str
    screen_id: str | None
    obstruction: str
    observed_at: float


def navigation_readiness(observation: NavigationObservation | None,
                         instance_id: str, session_id: str,
                         expected_screens: frozenset[str], now: float,
                         max_age: float = 5.0) -> str:
    if not expected_screens or not instance_id.strip() or not session_id.strip():
        raise ValueError("Expected screens and session identity required")
    if not math.isfinite(now) or not math.isfinite(max_age) or max_age <= 0:
        raise ValueError("Invalid observation timing")
    if observation is None:
        return "screen_unverified"
    if (observation.instance_id, observation.session_id) != (instance_id, session_id):
        return "session_mismatch"
    age = now - observation.observed_at
    if not math.isfinite(age) or not 0 <= age <= max_age:
        return "screen_stale"
    if observation.obstruction == "loading":
        return "wait_for_loading"
    if observation.obstruction == "connection_error":
        return "connection_review"
    if observation.obstruction != "clear":
        return "overlay_review"
    if observation.screen_id not in expected_screens:
        return "unexpected_screen"
    return "navigation_ready"
