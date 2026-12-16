import pytest
from app.showdown_feasibility import Evidence, feasible
from app.showdown_settings import parse_settings
from app.showdown_routine_bridge import route_quest
from app.showdown_slice import VisitBudget, run_step

def test_feasibility():
    assert feasible("training", 100, 60, Evidence(True, 100, 60))
    assert not feasible("training", 100, 60, Evidence(True, 99, 60))
    assert not feasible("training", 100, 60, Evidence(True, 100, 61))
    assert not feasible("training", 100, 60, Evidence(True, 100, 60, 1))
    assert not feasible("training", 100, 60, Evidence(False, 100, 60))
    assert not feasible("heal_soldiers", 100, 60, Evidence(True, 100, 60))

def test_settings_independent():
    settings = parse_settings({"rewards_enabled": True, "target": 1600})
    assert settings.rewards_enabled and not settings.quests_enabled
    assert settings.target == 1600
    with pytest.raises(ValueError):
        parse_settings({"quests_enabled": "false"})
    with pytest.raises(ValueError):
        parse_settings({"target": 0})

def test_routing_requires_capability():
    assert route_quest("specialized_ant_shards", 100, set()) is None
    request = route_quest("training", 100, {"bounded_training_progress"})
    assert request.routine == "train_ants"
    assert request.remaining == 100

def test_rotation_budget():
    now = [0.0]
    budget = VisitBudget(clock=lambda: now[0])
    assert run_step(budget, lambda timeout_seconds: timeout_seconds, estimated_seconds=60) == 870
    now[0] = 850
    assert run_step(budget, lambda timeout_seconds: pytest.fail("must rotate"), estimated_seconds=60) == "rotate"
