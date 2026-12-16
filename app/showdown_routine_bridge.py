"""Explicit capability routing; generic daily routines are not assumed quest-safe."""
from dataclasses import dataclass

@dataclass(frozen=True)
class RoutineRequest:
    routine: str
    capability: str
    kind: str
    remaining: int

def route_quest(kind, remaining, capabilities):
    if type(remaining) is not int or remaining <= 0:
        return None
    if kind == "training":
        routine, capability = "train_ants", "bounded_training_progress"
    elif kind == "specialized_ant_shards":
        routine, capability = "hatch_special_ants", "bounded_owned_egg_hatching"
    elif kind in {"gear", "gene", "cell", "totem"}:
        routine, capability = "showdown_material", "verified_optional_box_selection"
    elif kind in {"transport_food", "transport_leaf", "transport_water", "transport_fungus"}:
        routine, capability = "showdown_transport", "bounded_verified_resource_transport"
    else:
        return None
    # Capabilities must be registered by a concrete tested runtime adapter.
    # In particular the existing hatch routine enforces free-only operation;
    # never override that guard or equate Bazaar transport with alliance transport.
    if capability not in capabilities:
        return None
    return RoutineRequest(routine, capability, kind, remaining)
