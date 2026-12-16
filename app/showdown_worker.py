"""Worker composition boundary. Requires a concrete timeout-aware adapter."""
from .showdown_workflow import Decision, Action
from .showdown_rewards import RewardDecision
from .showdown_execution import execute_decision
from .showdown_reward_execution import execute_reward
from .showdown_slice import run_step

def worker_step(controller, adapter, budget, *, key, state, alliance, read_settings):
    def step(timeout_seconds):
        # Adapter context must enforce the deadline for all subsequent calls.
        with adapter.bounded_session(timeout_seconds):
            if adapter.verify_context(key, state, alliance) is not True:
                return "identity_unverified"
            snapshot = adapter.read_showdown_snapshot()
            settings = read_settings()
            decision = controller.plan(key=key, state=state, alliance=alliance,
                                       settings=settings, **snapshot)
            if read_settings() != settings:
                return "settings_changed"
            if isinstance(decision, RewardDecision):
                if decision.action == "scan_phase":
                    adapter.scan_reward_phase(decision.number)
                    return "rescan"
                return execute_reward(decision, adapter=adapter, store=controller.store,
                                      key=key, state=state, alliance=alliance,
                                      enabled=settings.rewards_enabled)
            if isinstance(decision, Decision):
                if decision.action not in (Action.ACCEPT, Action.EXECUTE, Action.SUBMIT):
                    return decision.action.value
                if not settings.quests_enabled or not adapter.verify_quest_window():
                    return "quest_window_closed"
                return execute_decision(decision, adapter=adapter, store=controller.store,
                                        reservations=controller.reservations,
                                        key=key, state=state, alliance=alliance)
            return "review"
    return run_step(budget, step, estimated_seconds=60)
