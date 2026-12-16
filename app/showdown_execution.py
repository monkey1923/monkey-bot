"""Execution boundary; concrete Vision/gameplay adapter still required."""
from typing import Protocol
from .showdown_workflow import Action

class GameplayAdapter(Protocol):
    def verify_context(self, key, state, alliance): ...
    def verify_available_quest(self, quest_id): ...
    def accept_quest(self, quest_id): ...
    def verify_active_quest(self, quest_id): ...
    def execute_active_quest(self, quest_id): ...
    def completed_quest_points(self, quest_id): ...
    def submit_quest(self, quest_id): ...
    def read_personal_points(self): ...

def execute_decision(decision, *, adapter, store, reservations, key, state, alliance):
    """One bounded action per call; uncertain outcomes require reconciliation."""
    if decision.action not in (Action.ACCEPT, Action.EXECUTE, Action.SUBMIT):
        return "no_action"
    if adapter.verify_context(key, state, alliance) is not True:
        return "identity_unverified"
    quest = decision.quest_id
    if decision.action is Action.ACCEPT:
        if adapter.verify_available_quest(quest) is not True:
            return "board_changed"
        token = reservations.reserve(state=state, alliance=alliance, event=key.event,
                                     quest=quest, nest=key.nest, board_verified=True)
        if not token:
            return "reserved"
        # Preserve reservation on any uncertain result, including exceptions.
        if adapter.verify_available_quest(quest) is not True:
            return "reconcile_reservation"
        adapter.accept_quest(quest)
        return "accepted" if adapter.verify_active_quest(quest) is True else "reconcile_reservation"
    if adapter.verify_active_quest(quest) is not True:
        return "active_quest_unverified"
    if decision.action is Action.EXECUTE:
        adapter.execute_active_quest(quest)
        return "rescan"
    points = adapter.read_personal_points()
    expected = adapter.completed_quest_points(quest)
    if type(points) is not int or points < 0 or type(expected) is not int or expected < 120:
        return "completion_unverified"
    if store.load(key)["pending"] is not None:
        return "submission_pending"
    store.checkpoint_submission(key, quest, points, expected)
    adapter.submit_quest(quest)
    return "verify_submission"
