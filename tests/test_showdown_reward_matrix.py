import pytest
from app.showdown_policy import Phase, RewardCandidate, UpgradeBox, choose_reward
from app.showdown_feasibility import material_plan

EXPECTED = (
    "training_speedup", "blue_upgrade_box", "snail_war_upgrade", "fungus", "superior_egg",
    "training_speedup", "blue_upgrade_box", "snail_war_upgrade", "water", "diamonds",
    "training_speedup", "blue_upgrade_box", "snail_war_upgrade", "fungus", "superior_egg",
    "training_speedup", "blue_upgrade_box", "purple_upgrade_box", "fungus", "diamonds",
    "training_speedup", "blue_upgrade_box", "purple_upgrade_box", "water", "superior_egg",
    "training_speedup", "blue_upgrade_box", "purple_upgrade_box", "water", "diamonds",
    "blue_upgrade_box", "purple_upgrade_box", "diamonds", "blue_upgrade_box", "purple_upgrade_box", "humus",
)

@pytest.mark.parametrize("level,item", enumerate(EXPECTED, 1))
def test_reward_phase(level, item):
    correct = RewardCandidate(item, .99, "correct")
    wrong = RewardCandidate("unrecognized", .99, "wrong")
    args = dict(phase=Phase.REWARDS, enabled=True, unlocked=True, claimed=False)
    for candidates in [(correct, wrong), (wrong, correct)]:
        assert choose_reward(level, candidates, **args) == "correct"
    assert choose_reward(level, [correct, correct], **args) is None
    assert choose_reward(level, [wrong], **args) is None
    assert choose_reward(level, [correct], **dict(args, phase=Phase.LATE_QUESTS)) is None

@pytest.mark.parametrize("material", ["gear", "gene", "cell", "totem"])
def test_material_acquisition(material):
    boxes = [UpgradeBox("purple", 3, 100)]
    assert material_plan(material, 201, boxes, inventory_verified=True) == (("purple", material, 3),)
    assert material_plan(material, 301, boxes, inventory_verified=True) is None
    assert material_plan(material, 201, boxes, inventory_verified=False) is None
    assert material_plan(material, 1, [], inventory_verified=True) is None
