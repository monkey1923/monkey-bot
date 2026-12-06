"""Single-step, screen-verified Android actions.

Actions are data-driven and require an expected screen before and after input.
No game-specific coordinates or flows are bundled; those must come from
verified captures and a game profile.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .screen_observer import AndroidScreenObserver


ActionKind = Literal["tap", "swipe", "keyevent", "text"]


@dataclass(frozen=True)
class VerifiedAction:
    action_id: str
    expected_screen_before: str
    expected_screen_after: str
    kind: ActionKind
    x: int | None = None
    y: int | None = None
    x2: int | None = None
    y2: int | None = None
    duration_ms: int = 300
    key: str | int | None = None
    value: str | None = None

    def __post_init__(self) -> None:
        if not self.action_id.strip():
            raise ValueError("action_id is required")
        if not self.expected_screen_before.strip() or not self.expected_screen_after.strip():
            raise ValueError("expected screen IDs are required")
        if self.kind == "tap" and (self.x is None or self.y is None):
            raise ValueError("tap requires x and y")
        if self.kind == "swipe" and any(v is None for v in (self.x, self.y, self.x2, self.y2)):
            raise ValueError("swipe requires x, y, x2, and y2")
        if self.kind == "keyevent" and self.key is None:
            raise ValueError("keyevent requires key")
        if self.kind == "text" and self.value is None:
            raise ValueError("text action requires value")


@dataclass(frozen=True)
class ActionResult:
    action_id: str
    status: Literal["verified", "precondition_failed", "postcondition_failed"]
    observed_before: str | None
    observed_after: str | None
    detail: str


class VerifiedActionRunner:
    """Run at most one input and verify the resulting screen before continuing."""

    def __init__(self, observer: AndroidScreenObserver, session) -> None:
        self.observer = observer
        self.session = session

    @staticmethod
    def _screen_id(observation) -> str | None:
        return observation.match.screen_id if observation.match else None

    def run(self, instance_id: str, action: VerifiedAction) -> ActionResult:
        before = self.observer.observe(instance_id)
        before_id = self._screen_id(before)
        if before_id != action.expected_screen_before:
            return ActionResult(
                action.action_id, "precondition_failed", before_id, None,
                "Current screen did not match the required precondition; no input sent.",
            )

        if action.kind == "tap":
            self.session.tap(instance_id, action.x, action.y)
        elif action.kind == "swipe":
            self.session.swipe(instance_id, action.x, action.y, action.x2, action.y2,
                               action.duration_ms)
        elif action.kind == "keyevent":
            self.session.keyevent(instance_id, action.key)
        elif action.kind == "text":
            self.session.text(instance_id, action.value)
        else:  # defensive against untyped external configuration
            raise ValueError(f"Unsupported action kind: {action.kind}")

        after = self.observer.observe(instance_id)
        after_id = self._screen_id(after)
        if after_id != action.expected_screen_after:
            return ActionResult(
                action.action_id, "postcondition_failed", before_id, after_id,
                "Input was sent, but the expected resulting screen was not observed. "
                "Do not repeat automatically; inspect the guest first.",
            )
        return ActionResult(
            action.action_id, "verified", before_id, after_id,
            "Expected screen transition observed.",
        )
