"""Translate a host probe report into scheduler-safe capacity units."""
from __future__ import annotations

from typing import Any

from .instance_scheduler import HostCapacity


def capacity_from_probe(
    host_id: str,
    runtime_platform: str,
    report: dict[str, Any],
) -> HostCapacity:
    """Build scheduler capacity only when every hard runtime gate is satisfied.

    A positive resource estimate is not sufficient: the host must also have a
    usable emulator, ADB, an AVD, and accessible hardware acceleration. This
    prevents a partially configured host from being advertised as schedulable.
    """
    assumptions = report.get("planning_assumptions", {})
    per_guest_memory_mb = int(float(assumptions.get("memory_per_guest_gb", 1.5)) * 1024)
    per_guest_disk_mb = int(float(assumptions.get("disk_per_guest_gb", 4.0)) * 1024)
    guest_ceiling = max(0, int(report.get("estimated_safe_guest_ceiling", 0)))
    ready = bool(
        report.get("runtime_ready") is True
        and report.get("emulator_path")
        and report.get("adb_path")
        and report.get("avds")
        and report.get("kvm_accessible") is True
        and not report.get("readiness_blockers")
    )
    if not ready:
        guest_ceiling = 0
    cpu_slots = max(0, int(assumptions.get("cpu_bound", 0))) if ready else 0
    return HostCapacity(
        host_id=host_id,
        platform=runtime_platform,
        cpu_slots=cpu_slots,
        memory_mb=guest_ceiling * per_guest_memory_mb,
        storage_mb=guest_ceiling * per_guest_disk_mb,
        max_instances=guest_ceiling,
        readiness_status="ready" if ready else "blocked",
        readiness_blockers=tuple(str(item) for item in report.get("readiness_blockers", []))[:30],
    )
