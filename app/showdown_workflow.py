"""Pure workflow planner. Runtime adapters must verify identity and persist state.
No game actions are performed by this module.
"""
from dataclasses import dataclass
from enum import Enum
from .showdown_policy import DEFAULT_TARGET, Phase, choose_quest

class Action(Enum):
    STOP = "stop"
    REVIEW = "review"
    ACCEPT = "accept"
    EXECUTE = "execute"
    SUBMIT = "submit"
    VERIFY_POINTS = "verify_points"

@dataclass(frozen=True)
class ActiveQuest:
    quest_id: str
    kind: str
    points: int
    completed: bool
    verified: bool

@dataclass(frozen=True)
class PendingSubmission:
    quest_id: str
    previous_points: int
    expected_points: int

@dataclass(frozen=True)
class Decision:
    action: Action
    quest_id: str = ""
    reason: str = ""

def next_action(*, identity_verified, phase, enabled, personal_points, attempts,
                active=None, pending=None, quests=(), reserved_ids=(),
                target=DEFAULT_TARGET):
    if not enabled or phase not in (Phase.QUESTS, Phase.LATE_QUESTS):
        return Decision(Action.STOP, reason="Quest automation inactive")
    if identity_verified is not True or personal_points is None or personal_points < 0:
        return Decision(Action.REVIEW, reason="Nest identity or points unverified")
    if pending is not None:
        if personal_points < pending.previous_points + pending.expected_points:
            return Decision(Action.VERIFY_POINTS, pending.quest_id,
                            "Submission not yet verified; do not resubmit")
        if active is not None:
            return Decision(Action.REVIEW, reason="Refresh quest after verified submission")
        return Decision(Action.REVIEW, reason="Persist verified submission and clear pending state")
    if active is not None:
        from .showdown_policy import APPROVED, MIN_QUEST_POINTS
        if (active.verified is not True or not active.quest_id or
                active.kind not in APPROVED or active.points < MIN_QUEST_POINTS):
            return Decision(Action.REVIEW, reason="Active quest requires review")
        if active.completed is True:
            return Decision(Action.SUBMIT, active.quest_id)
        if personal_points >= target:
            return Decision(Action.STOP, reason="Target reached")
        return Decision(Action.EXECUTE, active.quest_id)
    if personal_points >= target or attempts <= 0:
        return Decision(Action.STOP, reason="Target reached or attempts exhausted")
    quest = choose_quest(quests, personal_points=personal_points, attempts=attempts,
                         target=target, reserved_ids=reserved_ids)
    if quest is None:
        return Decision(Action.REVIEW, reason="No verified feasible quest")
    return Decision(Action.ACCEPT, quest.quest_id,
                    "Reserve on alliance board and revalidate before acceptance")
