"""Additional launch admission checks, not a replacement for scheduler reservations."""
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class LaunchResources:
    available_memory_mb: int
    available_disk_mb: int
    active_guests: int
    starting_guests: int


def launch_readiness(resources: LaunchResources, guest_ceiling: int,
                     memory_per_guest_mb: int = 1536,
                     disk_per_guest_mb: int = 4096,
                     host_memory_reserve_mb: int = 512) -> str:
    values = (resources.available_memory_mb, resources.available_disk_mb,
              resources.active_guests, resources.starting_guests, guest_ceiling,
              memory_per_guest_mb, disk_per_guest_mb, host_memory_reserve_mb)
    if any(type(v) is not int or v < 0 for v in values):
        raise ValueError("Resource counts must be nonnegative integers")
    if not memory_per_guest_mb or not disk_per_guest_mb:
        raise ValueError("Guest resource estimates must be positive")
    if resources.active_guests + resources.starting_guests >= guest_ceiling:
        return "capacity_reached"
    if resources.available_memory_mb < host_memory_reserve_mb + memory_per_guest_mb * (resources.starting_guests + 1):
        return "memory_pressure"
    if resources.available_disk_mb < disk_per_guest_mb * (resources.starting_guests + 1):
        return "storage_pressure"
    return "launch_allowed"
