"""Read-only task preflight against a single verified inventory observation.

The planner never performs taps. It emits resource-pack plans only when the
entire measured deficit is covered and the OCR snapshot has no warnings.
"""
from __future__ import annotations

from dataclasses import dataclass

from .inventory_catalog import choose_resource_items, may_auto_use
from .inventory_observation import InventoryObservation


@dataclass(frozen=True)
class TaskRequirements:
    task_id: str
    resource_deficits: dict[str, int]
    enabled_item_labels: tuple[str, ...] = ()


@dataclass(frozen=True)
class TaskPreflight:
    task_id: str
    ready: bool
    resource_plan: tuple[tuple[str, int], ...]
    enabled_items: tuple[str, ...]
    blockers: tuple[str, ...]


def _observed_counts(observation: InventoryObservation) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in observation.snapshot.items:
        if item.count is None:
            continue
        if item.label in counts:
            raise ValueError(f"duplicate parsed inventory label: {item.label}")
        counts[item.label] = item.count
    return counts


def plan_task_preflight(
    observation: InventoryObservation, requirements: TaskRequirements
) -> TaskPreflight:
    """Evaluate requirements without spending, tapping, or mutating inventory."""
    if not requirements.task_id.strip():
        raise ValueError("task_id is required")
    blockers: list[str] = []
    resource_plan: list[tuple[str, int]] = []
    enabled_items: list[str] = []

    if observation.snapshot.warnings:
        blockers.append("inventory snapshot has OCR/catalog warnings")

    counts = _observed_counts(observation)
    if not blockers:
        for resource, deficit in requirements.resource_deficits.items():
            if isinstance(deficit, bool) or not isinstance(deficit, int) or deficit < 0:
                blockers.append(f"invalid {resource} deficit")
                continue
            if deficit == 0:
                continue
            selected = choose_resource_items(
                resource, deficit,
                {label: count for label, count in counts.items()},
            )
            if not selected:
                blockers.append(f"insufficient observed {resource} packs for full deficit")
            else:
                resource_plan.extend(selected)

        for label in requirements.enabled_item_labels:
            if may_auto_use(label, task_enabled=True):
                enabled_items.append(label)
            else:
                blockers.append(f"item is unknown, protected, or not eligible: {label}")

    return TaskPreflight(
        task_id=requirements.task_id,
        ready=not blockers,
        resource_plan=tuple(resource_plan) if not blockers else (),
        enabled_items=tuple(enabled_items) if not blockers else (),
        blockers=tuple(blockers),
    )
