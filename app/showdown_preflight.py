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


@dataclass(frozen=True)
class ShowdownCardPreflight:
    """Read-only per-card result retaining OCR recognition warnings."""

    instance_id: str
    card_index: int
    quest_id: str
    recognition_status: str
    recognition_warnings: tuple[str, ...]
    preflight: ShowdownPreflight | None

    @property
    def ready(self) -> bool:
        return (
            self.recognition_status == "recognized"
            and self.preflight is not None
            and self.preflight.ready
        )


def plan_showdown_cards(
    instance_id: str,
    ocr_text: str,
    observation: InventoryObservation,
    *,
    now: datetime | None = None,
    max_age_seconds: int = 30,
) -> tuple[ShowdownCardPreflight, ...]:
    """Parse OCR cards and preflight each one against the same nest's fresh Bag.

    Recognition failures are blocked before policy evaluation. The adapter is
    read-only: it does not accept quests, enqueue tasks, or execute actions.
    Card IDs are local OCR ordinals, not claimed game/server identifiers.
    """
    from .showdown_quest_reader import parse_showdown_quest_cards

    results: list[ShowdownCardPreflight] = []
    for index, card in enumerate(parse_showdown_quest_cards(ocr_text), start=1):
        if card.recognition_status != "recognized":
            results.append(ShowdownCardPreflight(
                instance_id=instance_id,
                card_index=index,
                quest_id=card.quest.quest_id,
                recognition_status=card.recognition_status,
                recognition_warnings=card.warnings,
                preflight=None,
            ))
            continue
        result = plan_showdown_preflight(
            instance_id,
            card.quest,
            observation,
            observed_amount=card.quest.observed_amount,
            now=now,
            max_age_seconds=max_age_seconds,
        )
        results.append(ShowdownCardPreflight(
            instance_id=instance_id,
            card_index=index,
            quest_id=card.quest.quest_id,
            recognition_status=card.recognition_status,
            recognition_warnings=card.warnings,
            preflight=result,
        ))
    return tuple(results)


@dataclass(frozen=True)
class ShowdownNestPlan:
    """Read-only planning result for one nest in a fleet batch."""

    instance_id: str
    cards: tuple[ShowdownCardPreflight, ...]
    error: str | None = None

    @property
    def ready_count(self) -> int:
        return sum(card.ready for card in self.cards)

    @property
    def review_count(self) -> int:
        # A nest-level processing error is one review item even when no cards
        # could be parsed; it must never disappear from fleet totals.
        if self.error is not None:
            return 1
        return sum(
            card.recognition_status != "recognized"
            or (card.preflight is not None and card.preflight.decision.status == "needs_review")
            for card in self.cards
        )

    @property
    def blocked_count(self) -> int:
        return sum(
            not card.ready
            and card.recognition_status == "recognized"
            and card.preflight is not None
            and card.preflight.decision.status == "blocked"
            for card in self.cards
        )


def plan_showdown_fleet(
    nest_inputs: dict[str, tuple[str, InventoryObservation]],
    *,
    now: datetime | None = None,
    max_age_seconds: int = 30,
) -> tuple[ShowdownNestPlan, ...]:
    """Build independent read-only Showdown plans for multiple nests.

    Each entry is (OCR text, that same nest's Bag observation). A malformed
    nest entry is reported without preventing other nests from being planned.
    No inventory observation or card data is shared between nests.
    """
    plans: list[ShowdownNestPlan] = []
    for instance_id in sorted(nest_inputs):
        try:
            ocr_text, observation = nest_inputs[instance_id]
            cards = plan_showdown_cards(
                instance_id,
                ocr_text,
                observation,
                now=now,
                max_age_seconds=max_age_seconds,
            )
            plans.append(ShowdownNestPlan(instance_id, cards))
        except (TypeError, ValueError, AttributeError) as exc:
            plans.append(ShowdownNestPlan(instance_id, (), error=str(exc)))
    return tuple(plans)
