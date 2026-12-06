"""Read-only Linux host capability probe for Android guest planning."""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
from pathlib import Path


def _memory_bytes() -> tuple[int | None, int | None]:
    """Return (total, available) bytes from Linux /proc/meminfo."""
    path = Path("/proc/meminfo")
    if not path.exists():
        return None, None
    values: dict[str, int] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, _, rest = line.partition(":")
        parts = rest.strip().split()
        if parts and parts[0].isdigit():
            values[key] = int(parts[0]) * 1024
    return values.get("MemTotal"), values.get("MemAvailable", values.get("MemFree"))


def probe_host(
    workspace: str | Path = ".",
    sdk_root: str | Path | None = None,
    memory_per_guest_gb: float = 1.5,
    disk_per_guest_gb: float = 4.0,
) -> dict[str, object]:
    """Inspect host resources; estimates are conservative planning ceilings only."""
    root = Path(workspace).expanduser()
    total_mem, available_mem = _memory_bytes()
    disk = shutil.disk_usage(root if root.exists() else Path.home())
    cpu_count = os.cpu_count() or 1
    sdk = Path(sdk_root or os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME") or Path.home() / "Android" / "Sdk").expanduser()
    emulator = shutil.which("emulator")
    if not emulator:
        candidate = sdk / "emulator" / "emulator"
        if candidate.is_file():
            emulator = str(candidate)
    avds: list[str] = []
    avd_error = None
    if emulator:
        try:
            result = subprocess.run(
                [emulator, "-list-avds"],
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
                env={**os.environ, "ANDROID_SDK_ROOT": str(sdk)},
            )
            avds = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        except (OSError, subprocess.SubprocessError) as exc:
            avd_error = type(exc).__name__
    available_gb = (available_mem / (1024 ** 3)) if available_mem is not None else 0.0
    free_disk_gb = disk.free / (1024 ** 3)
    # CPU is a soft planning bound; memory and disk are hard resource bounds.
    cpu_bound = max(0, cpu_count // 2)
    memory_bound = int(available_gb // memory_per_guest_gb) if memory_per_guest_gb > 0 else 0
    disk_bound = int(free_disk_gb // disk_per_guest_gb) if disk_per_guest_gb > 0 else 0
    estimate = min(cpu_bound, memory_bound, disk_bound) if avds and emulator else 0
    kvm_path = Path("/dev/kvm")
    return {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "cpu_count": cpu_count,
        "memory_total_bytes": total_mem,
        "memory_available_bytes": available_mem,
        "disk_free_bytes": disk.free,
        "kvm_present": kvm_path.exists(),
        "kvm_accessible": os.access(kvm_path, os.R_OK | os.W_OK) if kvm_path.exists() else False,
        "android_sdk_root": str(sdk),
        "emulator_path": emulator,
        "avds": avds,
        "avd_discovery_error": avd_error,
        "planning_assumptions": {
            "memory_per_guest_gb": memory_per_guest_gb,
            "disk_per_guest_gb": disk_per_guest_gb,
            "cpu_bound": cpu_bound,
            "memory_bound": memory_bound,
            "disk_bound": disk_bound,
        },
        "estimated_safe_guest_ceiling": estimate,
        "estimate_is_not_a_load_test": True,
        "notes": [
            "This is a planning estimate, not a benchmark or guarantee.",
            "No guest can launch until the emulator binary and at least one AVD exist.",
            "KVM access is checked separately; software emulation may be substantially slower.",
            "The estimate does not establish capacity for 160 or 500 guests.",
        ],
    }
