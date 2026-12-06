"""Fresh-inventory gate for the read-only Showdown quest policy."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone

from .inventory_observation import InventoryObservation
from .showdown_policy import QuestDecision, ShowdownQuest, evaluate_showdown_quest


@dataclass(frozen=True)
class ShowdownPreflight:
    instance_id: str
    decision: QuestDecision
    blockers: tuple[str, ...]

    @property
    def ready(self) -> bool:
        return self.decision.status == "eligible" and not self.blockers


def plan_showdown_preflight(
    instance_id: str,
    quest: ShowdownQuest,
    observation: InventoryObservation,
    *,
    observed_amount: int | None,
    now: datetime | None = None,
    max_age_seconds: int = 30,
) -> ShowdownPreflight:
    """Combine policy with a fresh Bag observation; never queue or execute work.

    observed_amount must come from a verified, quest-specific live observation.
    It is deliberately not guessed from unrelated Bag items.
    """
    if not instance_id.strip():
        raise ValueError("instance_id is required")
    if isinstance(max_age_seconds, bool) or not isinstance(max_age_seconds, int) or max_age_seconds < 1:
        raise ValueError("max_age_seconds must be a positive integer")

    blockers: list[str] = []
    if observation.instance_id != instance_id:
        blockers.append("inventory observation belongs to a different nest")
    if observation.screen_id != "bag" and not observation.screen_id.startswith("bag."):
        blockers.append("current screen is not a verified Bag screen")
    if observation.snapshot.warnings:
        blockers.append("inventory snapshot has OCR/catalog warnings")

    try:
        captured = datetime.fromisoformat(observation.captured_at)
        current = now or datetime.now(timezone.utc)
        if captured.tzinfo is None or current.tzinfo is None:
            raise ValueError("timestamps must be timezone-aware")
        age = (current - captured).total_seconds()
        if age < 0 or age > max_age_seconds:
            blockers.append("inventory observation is stale or from the future")
    except (TypeError, ValueError):
        blockers.append("inventory observation timestamp is invalid")

    if observed_amount is not None and (
        isinstance(observed_amount, bool) or not isinstance(observed_amount, int) or observed_amount < 0
    ):
        blockers.append("quest-specific observed amount is invalid")

    if blockers:
        decision = QuestDecision(quest.quest_id, "blocked", tuple(blockers))
        return ShowdownPreflight(instance_id, decision, tuple(blockers))

    decision = evaluate_showdown_quest(replace(quest, observed_amount=observed_amount))
    return ShowdownPreflight(instance_id, decision, ())
