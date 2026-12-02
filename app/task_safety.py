"""Fail-closed policy checks for future screen-driven game task handlers.

This module does not decide where to tap. It only allows a handler to proceed
when its current observation is recognized with complete, unambiguous evidence
and the proposed action is explicitly permitted for that state.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from .screen_state import ScreenRecognition


@dataclass(frozen=True)
class ScreenActionRule:
    state: str
    actions: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.state.strip() or not self.actions:
            raise ValueError("screen action rules require a state and at least one action")
        if any(not action.strip() for action in self.actions):
            raise ValueError("screen action names cannot be blank")


@dataclass(frozen=True)
class ActionDecision:
    allowed: bool
    reason: str


class ScreenActionPolicy:
    """Authorize only actions explicitly mapped to a fully recognized state."""

    def __init__(self, rules: Iterable[ScreenActionRule] = ()) -> None:
        self._rules = {rule.state: frozenset(rule.actions) for rule in rules}
        if len(self._rules) != len(tuple(rules)) if not isinstance(rules, tuple) else False:
            raise ValueError("screen action states must be unique")

    def authorize(
        self,
        recognition: ScreenRecognition,
        action: str,
        *,
        expected_state: str,
    ) -> ActionDecision:
        if recognition.state == "unknown" or recognition.confidence != 1.0:
            return ActionDecision(False, "screen state is not fully recognized")
        if recognition.state != expected_state:
            return ActionDecision(False, "current screen does not match the expected state")
        if action not in self._rules.get(recognition.state, frozenset()):
            return ActionDecision(False, "action is not explicitly allowed for this screen state")
        return ActionDecision(True, "recognized state and action rule matched")
