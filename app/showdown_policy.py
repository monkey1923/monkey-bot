"""Read-only, fail-closed Showdown quest eligibility policy.

This module classifies observed quest cards; it never accepts quests, opens boxes,
spends inventory, collects rewards, or dispatches marches.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


Status = Literal["eligible", "blocked", "needs_review"]


@dataclass(frozen=True)
class ShowdownQuest:
    quest_id: str
    label: str
    points: int | None
    kind: str
    required_amount: int | None = None
    observed_amount: int | None = None


@dataclass(frozen=True)
class QuestDecision:
    quest_id: str
    status: Status
    reasons: tuple[str, ...]


# Only these exact, user-confirmed quest families have numeric thresholds.
BOX_FAMILIES = {"gear_box", "gene_box", "cell_box", "totem_box"}
PROTECTED_BOX_TERMS = ("evolution", "legacy", "amber")
KNOWN_KINDS = {
    "diamonds", "predator_rallies", "snail_organs", *BOX_FAMILIES,
    "collection", "transportation",
}


def evaluate_showdown_quest(quest: ShowdownQuest) -> QuestDecision:
    """Classify one quest using only explicitly observed facts."""
    if not quest.quest_id.strip():
        raise ValueError("quest_id is required")

    label = quest.label.casefold()
    kind = quest.kind.casefold().strip()
    reasons: list[str] = []

    if not label or "?" in label or kind in {"unknown", "mystery", ""}:
        return QuestDecision(quest.quest_id, "blocked", ("unknown or mystery quest",))
    if quest.points is None or isinstance(quest.points, bool) or not isinstance(quest.points, int):
        return QuestDecision(quest.quest_id, "blocked", ("quest points are not reliably observed",))
    if quest.points < 120:
        return QuestDecision(quest.quest_id, "blocked", ("quest is below the 120-point minimum",))
    if any(term in label for term in PROTECTED_BOX_TERMS):
        return QuestDecision(quest.quest_id, "blocked", ("protected Evolution, Legacy, or Amber box quest",))
    if "box" in label and quest.points >= 240:
        return QuestDecision(quest.quest_id, "blocked", ("240-point box quest is excluded",))
    if kind not in KNOWN_KINDS:
        return QuestDecision(quest.quest_id, "needs_review", ("quest type is not in the confirmed policy",))

    if kind in BOX_FAMILIES:
        thresholds = {120: 20, 176: 80}
        required = thresholds.get(quest.points)
        if required is None:
            return QuestDecision(quest.quest_id, "needs_review", ("box quest point threshold is unconfirmed",))
        if quest.observed_amount is None:
            return QuestDecision(quest.quest_id, "blocked", ("matching box inventory count is not verified",))
        if isinstance(quest.observed_amount, bool) or not isinstance(quest.observed_amount, int) or quest.observed_amount < required:
            return QuestDecision(quest.quest_id, "blocked", (f"requires at least {required} matching boxes",))
        return QuestDecision(quest.quest_id, "eligible", (f"verified {quest.observed_amount} matching boxes; requires {required}",))

    if kind == "diamonds":
        required = quest.required_amount if quest.required_amount is not None else 25_000
        if required != 25_000 or quest.points != 132:
            return QuestDecision(quest.quest_id, "needs_review", ("diamond quest threshold is not the confirmed 25,000-for-132 example",))
        if quest.observed_amount is None or quest.observed_amount < required:
            return QuestDecision(quest.quest_id, "blocked", ("25,000 diamonds are not verified available",))
        return QuestDecision(quest.quest_id, "eligible", ("verified 25,000 diamonds for 132 points",))

    if kind == "predator_rallies":
        if quest.points != 140 or quest.required_amount not in (None, 4):
            return QuestDecision(quest.quest_id, "needs_review", ("Predator rally threshold is unconfirmed",))
        if quest.observed_amount is None or quest.observed_amount < 4:
            return QuestDecision(quest.quest_id, "blocked", ("four Predator rallies are not verified available",))
        return QuestDecision(quest.quest_id, "eligible", ("four Predator rallies available for 140 points",))

    if kind == "snail_organs":
        if quest.points != 120 or quest.required_amount not in (None, 360_000):
            return QuestDecision(quest.quest_id, "needs_review", ("Snail organ threshold is unconfirmed",))
        if quest.observed_amount is None or quest.observed_amount < 360_000:
            return QuestDecision(quest.quest_id, "blocked", ("360,000 Snail organs are not verified available",))
        return QuestDecision(quest.quest_id, "eligible", ("360,000 Snail organs available for 120 points",))

    if kind in {"collection", "transportation"}:
        if quest.required_amount is None or quest.observed_amount is None:
            return QuestDecision(quest.quest_id, "blocked", ("quest requirement or live availability is not verified",))
        if quest.observed_amount < quest.required_amount:
            return QuestDecision(quest.quest_id, "blocked", ("verified available amount does not meet the quest requirement",))
        return QuestDecision(quest.quest_id, "eligible", ("quest requirement appears satisfied; march/tile safety remains a separate gate",))

    return QuestDecision(quest.quest_id, "needs_review", ("no explicit eligibility rule for this quest",))
