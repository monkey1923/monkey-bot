"""Visible Ant Legion inventory labels and conservative use rules.

The catalog is based on user-provided Bag screenshots. Counts are never stored:
they are read from the live game UI at runtime.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class InventoryCategory(str, Enum):
    RESOURCE_SPEED = "resource_speed"
    WAR = "war"
    TREASURE = "treasure"
    MISC = "misc"
    RECENTLY_OBTAINED = "recently_obtained"
    UNKNOWN = "unknown"


class InventoryAction(str, Enum):
    USE_FOR_DEFICIT = "use_for_deficit"
    USE_ONLY_WHEN_ENABLED = "use_only_when_enabled"
    NEVER_AUTOUSE = "never_auto_use"
    REVIEW = "review"


@dataclass(frozen=True)
class InventoryItemRule:
    label: str
    category: InventoryCategory
    action: InventoryAction
    resource: str | None = None
    amount: int | None = None
    note: str = ""


_RULES = (
    InventoryItemRule("Food x1,000", InventoryCategory.RESOURCE_SPEED, InventoryAction.USE_FOR_DEFICIT, "food", 1000),
    InventoryItemRule("Food x10,000", InventoryCategory.RESOURCE_SPEED, InventoryAction.USE_FOR_DEFICIT, "food", 10000),
    InventoryItemRule("Food x150,000", InventoryCategory.RESOURCE_SPEED, InventoryAction.USE_FOR_DEFICIT, "food", 150000),
    InventoryItemRule("Leaves x1,000", InventoryCategory.RESOURCE_SPEED, InventoryAction.USE_FOR_DEFICIT, "leaves", 1000),
    InventoryItemRule("Building Speed +30%", InventoryCategory.RESOURCE_SPEED, InventoryAction.USE_ONLY_WHEN_ENABLED, note="Only while a planned build is actively counting down."),
    InventoryItemRule("Research Speed +10%", InventoryCategory.RESOURCE_SPEED, InventoryAction.USE_ONLY_WHEN_ENABLED, note="Only while a planned research task is actively counting down."),
    InventoryItemRule("Research Speed +30%", InventoryCategory.RESOURCE_SPEED, InventoryAction.USE_ONLY_WHEN_ENABLED, note="Only while a planned research task is actively counting down."),
    InventoryItemRule("Training Speed +10%", InventoryCategory.RESOURCE_SPEED, InventoryAction.USE_ONLY_WHEN_ENABLED, note="Only while a planned troop-training task is actively counting down."),
    InventoryItemRule("Army ATK +20%", InventoryCategory.WAR, InventoryAction.USE_ONLY_WHEN_ENABLED, note="Requires an explicitly enabled combat task."),
    InventoryItemRule("Army DEF +20%", InventoryCategory.WAR, InventoryAction.USE_ONLY_WHEN_ENABLED, note="Requires an explicitly enabled combat task."),
    InventoryItemRule("Army Capacity +25%", InventoryCategory.WAR, InventoryAction.USE_ONLY_WHEN_ENABLED, note="Requires an explicitly enabled rally task."),
    InventoryItemRule("2-hour Shield", InventoryCategory.WAR, InventoryAction.USE_ONLY_WHEN_ENABLED, note="Only when shield policy explicitly requests it."),
    InventoryItemRule("8-hour Shield", InventoryCategory.WAR, InventoryAction.USE_ONLY_WHEN_ENABLED, note="Only when shield policy explicitly requests it."),
    InventoryItemRule("Diamond Box", InventoryCategory.TREASURE, InventoryAction.NEVER_AUTOUSE, note="Never open automatically; preserve user-controlled rewards."),
    InventoryItemRule("Premium Advance Choice Box", InventoryCategory.TREASURE, InventoryAction.NEVER_AUTOUSE),
    InventoryItemRule("Optional Army Gene Box", InventoryCategory.TREASURE, InventoryAction.NEVER_AUTOUSE),
    InventoryItemRule("Advance Choice Box", InventoryCategory.TREASURE, InventoryAction.NEVER_AUTOUSE),
    InventoryItemRule("Optional Upgrade Box", InventoryCategory.TREASURE, InventoryAction.NEVER_AUTOUSE),
    InventoryItemRule("Optional Evolving Box", InventoryCategory.TREASURE, InventoryAction.NEVER_AUTOUSE),
    InventoryItemRule("Divine Specialized Ant II [Optional]", InventoryCategory.TREASURE, InventoryAction.NEVER_AUTOUSE),
    InventoryItemRule("Pinball", InventoryCategory.TREASURE, InventoryAction.REVIEW),
    InventoryItemRule("Pickaxe", InventoryCategory.MISC, InventoryAction.REVIEW),
    InventoryItemRule("Flag Capture Medal", InventoryCategory.MISC, InventoryAction.REVIEW),
    InventoryItemRule("Command EXP x100", InventoryCategory.MISC, InventoryAction.USE_ONLY_WHEN_ENABLED),
    InventoryItemRule("Command EXP x500", InventoryCategory.MISC, InventoryAction.USE_ONLY_WHEN_ENABLED),
    InventoryItemRule("Command EXP x5,000", InventoryCategory.MISC, InventoryAction.USE_ONLY_WHEN_ENABLED),
    InventoryItemRule("Command EXP x10,000", InventoryCategory.MISC, InventoryAction.USE_ONLY_WHEN_ENABLED),
    InventoryItemRule("Command EXP x100,000", InventoryCategory.MISC, InventoryAction.USE_ONLY_WHEN_ENABLED),
    InventoryItemRule("Dragonfly Egg", InventoryCategory.MISC, InventoryAction.USE_ONLY_WHEN_ENABLED),
    InventoryItemRule("Legacy Advancer", InventoryCategory.RECENTLY_OBTAINED, InventoryAction.REVIEW, note="Recycle/use behavior requires an explicit rule."),
    InventoryItemRule("Gear Advancer", InventoryCategory.RECENTLY_OBTAINED, InventoryAction.REVIEW, note="Recycle/use behavior requires an explicit rule."),
    InventoryItemRule("Lv.42 Supply Box", InventoryCategory.RECENTLY_OBTAINED, InventoryAction.REVIEW),
    InventoryItemRule("Lv.41 Supply Box", InventoryCategory.RECENTLY_OBTAINED, InventoryAction.REVIEW),
    InventoryItemRule("Lv.38 Supply Box", InventoryCategory.RECENTLY_OBTAINED, InventoryAction.REVIEW),
)


def inventory_rules() -> tuple[InventoryItemRule, ...]:
    """Return the known screenshot-derived item rules."""
    return _RULES


def find_inventory_rule(label: str) -> InventoryItemRule | None:
    normalized = " ".join(label.casefold().split())
    return next((rule for rule in _RULES if rule.label.casefold() == normalized), None)


def choose_resource_items(resource: str, deficit: int, available: dict[str, int]) -> list[tuple[str, int]]:
    """Choose the fewest item units that cover a known resource deficit.

    Uses larger denominations first. It never spends more than the supplied
    live inventory counts and does not execute the taps itself.
    """
    if isinstance(deficit, bool) or not isinstance(deficit, int) or deficit <= 0:
        return []
    if resource not in {"food", "leaves", "water", "fungus"}:
        raise ValueError("unsupported resource")
    candidates = sorted(
        (r for r in _RULES if r.action == InventoryAction.USE_FOR_DEFICIT and r.resource == resource),
        key=lambda r: r.amount or 0, reverse=True,
    )
    remaining = deficit
    plan: list[tuple[str, int]] = []
    for rule in candidates:
        count = available.get(rule.label, 0)
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError(f"invalid inventory count for {rule.label}")
        units = min(count, remaining // int(rule.amount))
        if units:
            plan.append((rule.label, units))
            remaining -= units * int(rule.amount)
    # Never return a partial plan: callers must not spend packs unless the
    # measured inventory can cover the complete deficit.
    return plan if remaining == 0 else []


def may_auto_use(label: str, *, task_enabled: bool = False, resource_deficit: int = 0) -> bool:
    """Fail closed unless the item has a matching enabled task/deficit."""
    rule = find_inventory_rule(label)
    if rule is None or rule.action in {InventoryAction.NEVER_AUTOUSE, InventoryAction.REVIEW}:
        return False
    if rule.action == InventoryAction.USE_ONLY_WHEN_ENABLED:
        # Do not treat arbitrary truthy values (for example the string "false")
        # as operator approval.
        return task_enabled is True
    if rule.action == InventoryAction.USE_FOR_DEFICIT:
        return (
            isinstance(resource_deficit, int)
            and not isinstance(resource_deficit, bool)
            and resource_deficit > 0
        )
    return False
