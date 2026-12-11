"""Readiness decision only; actual traffic blocking requires host firewall enforcement."""
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class NetworkObservation:
    instance_id: str
    profile_id: str
    tunnel_up: bool
    route_verified: bool
    observed_at: float


def network_readiness(instance_id: str, profile_id: str,
                      observation: NetworkObservation | None,
                      now: float, max_age: float = 15.0) -> str:
    if not instance_id.strip() or not profile_id.strip():
        raise ValueError("Instance and network profile required")
    if not math.isfinite(now) or not math.isfinite(max_age) or max_age <= 0:
        raise ValueError("Invalid observation timing")
    if observation is None:
        return "network_unverified"
    if (observation.instance_id, observation.profile_id) != (instance_id, profile_id):
        return "network_assignment_mismatch"
    age = now - observation.observed_at
    if not math.isfinite(age) or not 0 <= age <= max_age:
        return "network_observation_stale"
    if observation.tunnel_up is not True:
        return "vpn_disconnected"
    if observation.route_verified is not True:
        return "vpn_route_unverified"
    return "network_ready"
