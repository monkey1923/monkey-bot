"""Capacity policy and honest readiness accounting for Android instances."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping


@dataclass(frozen=True)
class InstancePoolPolicy:
    registered_capacity: int = 500
    rotation_target: int = 160
    default_concurrency: int = 160
    maximum_concurrency: int = 160

    def __post_init__(self) -> None:
        if not 1 <= self.registered_capacity <= 500:
            raise ValueError("registered_capacity must be between 1 and 500")
        if not 1 <= self.rotation_target <= self.registered_capacity:
            raise ValueError("rotation_target must fit within registered_capacity")
        if not 1 <= self.default_concurrency <= 160:
            raise ValueError("default_concurrency must be between 1 and 160")
        if not self.default_concurrency <= self.maximum_concurrency <= 160:
            raise ValueError("maximum_concurrency must be between default_concurrency and 160")
        if self.maximum_concurrency > self.rotation_target:
            raise ValueError("maximum_concurrency cannot exceed rotation_target")


@dataclass(frozen=True)
class PoolSnapshot:
    registered: int
    provider_backed: int
    runtime_verified: int
    rotation_ready: int
    online_now: int
    registered_capacity: int
    rotation_target: int
    default_concurrency: int
    maximum_concurrency: int
    simulated: int = 0

    @property
    def registered_slots_remaining(self) -> int:
        return max(0, self.registered_capacity - self.registered)

    @property
    def rotation_slots_remaining(self) -> int:
        return max(0, self.rotation_target - self.rotation_ready)

    @classmethod
    def from_instances(
        cls,
        instances: Iterable[Mapping[str, object]],
        policy: InstancePoolPolicy | None = None,
    ) -> "PoolSnapshot":
        policy = policy or InstancePoolPolicy()
        rows = list(instances)
        registered = len(rows)
        provider_backed = sum(
            bool(row.get("provider_instance_id")) and not bool(row.get("simulated"))
            for row in rows
        )
        simulated = sum(bool(row.get("simulated")) for row in rows)
        runtime_verified = sum(
            bool(row.get("provider_instance_id"))
            and bool(row.get("runtime_verified_at"))
            and not bool(row.get("simulated"))
            and row.get("status") in {"online", "offline"}
            and row.get("provider_state") not in {"error", "dead", "removing"}
            for row in rows
        )
        # Rotation capacity means persistent environments that have passed a
        # real Android check-in at least once. They may be stopped between jobs.
        rotation_ready = runtime_verified
        online_now = sum(
            row.get("status") == "online"
            and bool(row.get("runtime_seen_at"))
            and bool(row.get("runtime_verified_at"))
            and bool(row.get("provider_instance_id"))
            and not bool(row.get("simulated"))
            for row in rows
        )
        return cls(
            registered=registered,
            provider_backed=provider_backed,
            runtime_verified=runtime_verified,
            rotation_ready=rotation_ready,
            online_now=online_now,
            registered_capacity=policy.registered_capacity,
            rotation_target=policy.rotation_target,
            default_concurrency=policy.default_concurrency,
            maximum_concurrency=policy.maximum_concurrency,
            simulated=simulated,
        )
