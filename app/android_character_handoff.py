"""Pure handoff policy; callers must persist action state and verify observations."""
from dataclasses import dataclass
from .android_character_guard import CharacterIdentity, CharacterObservation, character_readiness


@dataclass(frozen=True)
class CharacterHandoff:
    instance_id: str
    session_id: str
    target: CharacterIdentity

    def decision(self, observation: CharacterObservation | None, now: float,
                 pending_action: str = "none") -> str:
        if pending_action not in {"none", "running", "outcome_unknown", "verified_complete", "verified_not_applied"}:
            raise ValueError("Unknown action state")
        if pending_action == "running":
            return "wait_for_action_boundary"
        if pending_action == "outcome_unknown":
            return "reconcile_previous_action"
        readiness = character_readiness(self.instance_id, self.session_id,
                                        self.target, observation, now)
        if readiness != "character_verified":
            return readiness
        return "handoff_verified"
