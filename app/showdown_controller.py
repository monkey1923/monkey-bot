"""Read-only controller boundary for a future verified gameplay adapter."""
from dataclasses import dataclass
from .showdown_policy import DEFAULT_TARGET, event_phase, Phase
from .showdown_workflow import next_action, PendingSubmission
from .showdown_rewards import next_reward

@dataclass(frozen=True)
class Settings:
    quests_enabled: bool = False
    rewards_enabled: bool = False
    target: int = DEFAULT_TARGET

    def __post_init__(self):
        if type(self.target) is not int or self.target <= 0:
            raise ValueError("Positive integer target required")

class ShowdownController:
    def __init__(self, store, reservations):
        self.store = store
        self.reservations = reservations

    def plan(self, *, key, state, alliance, settings, identity_verified,
             elapsed_hours, event_ended, rewards_available, personal_points,
             attempts, alliance_points, active=None, quests=(), visible_phases=(), active_slot_verified=False):
        # Identity verification must include owner, nest, state, alliance and event.
        phase = event_phase(elapsed_hours, event_ended=event_ended,
                            rewards_available=rewards_available)
        saved = self.store.load(key) if identity_verified is True else {}
        if phase is Phase.REWARDS:
            return next_reward(phase=phase, enabled=settings.rewards_enabled,
                               identity_verified=identity_verified,
                               alliance_points=alliance_points,
                               visible_phases=visible_phases,
                               recorded_claims=saved.get("claimed_phases", ()))
        if (identity_verified is True and type(personal_points) is int
                and personal_points >= 0 and phase in (Phase.QUESTS, Phase.LATE_QUESTS)):
            self.store.observe_points(key, personal_points)
        pending = saved.get("pending")
        if (identity_verified is True and pending and active is None and active_slot_verified is True
                and type(personal_points) is int
                and phase in (Phase.QUESTS, Phase.LATE_QUESTS)):
            if self.store.confirm_submission(key, personal_points, True,
                                             state=state, alliance=alliance):
                pending = None
        reserved = self.reservations.reserved_ids(state=state, alliance=alliance,
                                                   event=key.event) if identity_verified is True else ()
        # Never replace a fresh screen reading with cached points.
        return next_action(identity_verified=identity_verified, phase=phase,
                           enabled=settings.quests_enabled, personal_points=personal_points,
                           attempts=attempts, active=active,
                           pending=PendingSubmission(*pending) if pending else None,
                           quests=quests if active_slot_verified is True else (), reserved_ids=reserved, target=settings.target)
