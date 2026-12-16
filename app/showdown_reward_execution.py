"""Execute one reward decision through a concrete verified screen adapter."""
from .showdown_policy import Phase, choose_reward

def execute_reward(decision, *, adapter, store, key, state, alliance, enabled):
    if enabled is not True or decision.action not in {"claim", "record_claim"}:
        return "no_action"
    if adapter.verify_context(key, state, alliance) is not True:
        return "identity_unverified"
    if adapter.read_event_phase() is not Phase.REWARDS:
        return "event_not_ended"
    number = decision.number
    if not 1 <= number <= 36:
        return "invalid_phase"
    row = adapter.read_reward_phase(number)
    if row is None or row.number != number or row.verified is not True:
        return "phase_unverified"
    if row.claimed is True:
        store.record_reward(key, number, verified_claimed=True)
        return "recorded"
    if decision.action != "claim" or row.achieved is not True:
        return "review"
    action = choose_reward(number, row.candidates, phase=Phase.REWARDS,
                           enabled=True, unlocked=True, claimed=False)
    if action is None:
        return "reward_unverified"
    adapter.claim_reward(number, action)
    if adapter.verify_context(key, state, alliance) is not True:
        return "verify_claim"
    after = adapter.read_reward_phase(number)
    if after is not None and after.number == number and after.verified is True and after.claimed is True:
        store.record_reward(key, number, verified_claimed=True)
        return "recorded"
    return "verify_claim"
