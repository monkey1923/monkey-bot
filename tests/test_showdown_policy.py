from app.showdown_policy import (
    Quest, UpgradeBox, RewardCandidate, Phase, REWARD_ITEMS,
    choose_quest, plan_boxes, choose_reward, event_phase,
)

def test_quest_filters():
    quests = [Quest("low", "training", 119, True, True, 1),
              Quest("random", "random", 240, True, True, 1),
              Quest("gather", "collect_leaf", 240, True, True, 1),
              Quest("merchant", "merchant_exchange", 240, True, True, 1),
              Quest("heal", "heal_soldiers", 240, True, True, 1),
              Quest("diamonds", "consume_diamonds", 240, True, True, 1),
              Quest("unknown", "gear", 240, True, False, 1),
              Quest("train", "training", 120, True, True, 1)]
    assert choose_quest(quests, personal_points=0, attempts=1).quest_id == "train"
    assert choose_quest(quests, personal_points=2400, attempts=1) is None
    assert choose_quest(quests, personal_points=0, attempts=0) is None
    assert choose_quest(quests, personal_points=1600, attempts=1, target=1600) is None
    assert choose_quest(quests, personal_points=0, attempts=1, reserved_ids={"train"}) is None

def test_box_plan():
    boxes = [UpgradeBox("blue", 3, 100), UpgradeBox("purple", 2, 500)]
    assert plan_boxes("gene", 700, 100, boxes) == (
        ("blue", "gene", 3), ("purple", "gene", 1))
    assert plan_boxes("gear", 2000, 0, boxes) is None
    assert plan_boxes("cell", 100, 100, []) == ()
    assert plan_boxes("totem", 100, 0, [UpgradeBox("blue", 1, 0)]) is None

def test_event_phases():
    assert event_phase(107, event_ended=False, rewards_available=False) is Phase.QUESTS
    assert event_phase(108, event_ended=False, rewards_available=False) is Phase.LATE_QUESTS
    assert event_phase(167, event_ended=True, rewards_available=True) is Phase.WAIT
    assert event_phase(168, event_ended=False, rewards_available=True) is Phase.WAIT
    assert event_phase(168, event_ended=True, rewards_available=True) is Phase.REWARDS

def test_reward_selection_is_not_position_based():
    assert len(REWARD_ITEMS) == 36
    assert REWARD_ITEMS[-1] == "humus"
    options = [RewardCandidate("diamonds", 1, "left"),
               RewardCandidate("blue_upgrade_box", 1, "right")]
    flags = dict(phase=Phase.REWARDS, enabled=True, unlocked=True, claimed=False)
    assert choose_reward(2, options, **flags) == "right"
    assert choose_reward(2, list(reversed(options)), **flags) == "right"
    assert choose_reward(2, options, **{**flags, "claimed": True}) is None
    assert choose_reward(2, options, **{**flags, "phase": Phase.QUESTS}) is None
    assert choose_reward(2, options + options, **flags) is None
    assert choose_reward(2, options[:1], **flags) is None
