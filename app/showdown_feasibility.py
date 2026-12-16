"""Evaluate live, verified inventory evidence before accepting a quest."""
from dataclasses import dataclass
from .showdown_policy import APPROVED, BOX_MATERIALS, plan_boxes

@dataclass(frozen=True)
class Evidence:
    verified: bool
    achievable_units: int
    estimated_minutes: int
    premium_cost: int = 0

def feasible(kind, required, remaining_minutes, evidence):
    if kind not in APPROVED or type(required) is not int or required <= 0:
        return False
    if evidence is None or evidence.verified is not True:
        return False
    if any(type(v) is not int or v < 0 for v in (
            remaining_minutes, evidence.achievable_units,
            evidence.estimated_minutes, evidence.premium_cost)):
        return False
    return (evidence.premium_cost == 0 and evidence.achievable_units >= required
            and evidence.estimated_minutes <= remaining_minutes)

def material_plan(kind, required, verified_boxes, *, inventory_verified):
    # Acquisition quests count newly obtained materials, not previously owned stock.
    if inventory_verified is not True or kind not in BOX_MATERIALS:
        return None
    return plan_boxes(kind, required, 0, verified_boxes)
