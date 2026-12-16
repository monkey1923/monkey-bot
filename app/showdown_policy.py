"""Pure Showdown policy. No device actions or inferred inventory quantities."""
from dataclasses import dataclass
from enum import Enum

DEFAULT_TARGET = 2400
TARGET_HOURS = 108
EVENT_HOURS = 168
MIN_QUEST_POINTS = 120

REWARD_ITEMS = (
    "training_speedup", "blue_upgrade_box", "snail_war_upgrade", "fungus", "superior_egg",
    "training_speedup", "blue_upgrade_box", "snail_war_upgrade", "water", "diamonds",
    "training_speedup", "blue_upgrade_box", "snail_war_upgrade", "fungus", "superior_egg",
    "training_speedup", "blue_upgrade_box", "purple_upgrade_box", "fungus", "diamonds",
    "training_speedup", "blue_upgrade_box", "purple_upgrade_box", "water", "superior_egg",
    "training_speedup", "blue_upgrade_box", "purple_upgrade_box", "water", "diamonds",
    "blue_upgrade_box", "purple_upgrade_box", "diamonds", "blue_upgrade_box",
    "purple_upgrade_box", "humus",
)
BOX_COLORS = frozenset({"blue", "purple", "yellow", "orange"})
BOX_MATERIALS = frozenset({"gear", "gene", "cell", "totem"})
BOX_NAME = "Optional Upgrade Box"
BOX_TAB = "Treasure"
APPROVED = frozenset({"training", "specialized_ant_shards", "transport_food",
    "transport_leaf", "transport_water", "transport_fungus", *BOX_MATERIALS})

class Phase(Enum):
    QUESTS = "quests"
    LATE_QUESTS = "late_quests"
    REWARDS = "rewards"
    WAIT = "wait"

def event_phase(elapsed_hours: float, *, event_ended: bool, rewards_available: bool) -> Phase:
    if event_ended:
        return Phase.REWARDS if elapsed_hours >= EVENT_HOURS and rewards_available else Phase.WAIT
    if 0 <= elapsed_hours < TARGET_HOURS:
        return Phase.QUESTS
    if TARGET_HOURS <= elapsed_hours < EVENT_HOURS:
        return Phase.LATE_QUESTS
    return Phase.WAIT

@dataclass(frozen=True)
class Quest:
    quest_id: str
    kind: str
    points: int
    available: bool
    feasible: bool
    confidence: float

def choose_quest(quests, *, personal_points: int, attempts: int, target: int = DEFAULT_TARGET,
                 reserved_ids=(), minimum_confidence: float = 0.85):
    """Only accept positively identified, verified feasible, unreserved quests."""
    if target <= 0 or personal_points < 0 or personal_points >= target or attempts <= 0:
        return None
    eligible = [q for q in quests if q.quest_id and q.quest_id not in reserved_ids
                and q.kind in APPROVED and q.points >= MIN_QUEST_POINTS
                and q.available is True and q.feasible is True
                and minimum_confidence <= q.confidence <= 1]
    return max(eligible, key=lambda q: q.points, default=None)

@dataclass(frozen=True)
class UpgradeBox:
    color: str
    quantity: int
    yield_per_box: int

def plan_boxes(material: str, required_units: int, owned_units: int, boxes):
    """Plan a single quest using live verified yields; None means insufficient/invalid."""
    if material not in BOX_MATERIALS or min(required_units, owned_units) < 0:
        return None
    remaining = max(0, required_units - owned_units)
    plan = []
    seen = set()
    for box in boxes:
        if (box.color not in BOX_COLORS or box.color in seen
                or box.quantity < 0 or box.yield_per_box <= 0):
            return None
        seen.add(box.color)
        count = min(box.quantity, (remaining + box.yield_per_box - 1) // box.yield_per_box)
        if count:
            plan.append((box.color, material, count))
            remaining = max(0, remaining - count * box.yield_per_box)
    return tuple(plan) if remaining == 0 else None

@dataclass(frozen=True)
class RewardCandidate:
    item: str
    confidence: float
    action_id: str

def choose_reward(level: int, candidates, *, phase: Phase, enabled: bool,
                  unlocked: bool, claimed: bool, minimum_confidence: float = 0.85):
    """Return a unique observed action ID, never a fixed reward slot."""
    if (phase is not Phase.REWARDS or not enabled or not unlocked or claimed
            or not 1 <= level <= len(REWARD_ITEMS)):
        return None
    matches = [c for c in candidates if c.item == REWARD_ITEMS[level - 1]
               and minimum_confidence <= c.confidence <= 1 and c.action_id]
    return matches[0].action_id if len(matches) == 1 else None
