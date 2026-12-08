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
    if memory_per_guest_gb <= 0 or disk_per_guest_gb <= 0:
        raise ValueError("per-guest memory and disk assumptions must be positive")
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
    adb = shutil.which("adb")
    if not adb:
        candidate = sdk / "platform-tools" / "adb"
        if candidate.is_file():
            adb = str(candidate)
    # These tools are needed to create new managed AVDs, but not to boot
    # an already-provisioned AVD. Report them separately from runtime readiness.
    avdmanager_candidates = [
        sdk / "cmdline-tools" / "latest" / "bin" / "avdmanager",
        sdk / "tools" / "bin" / "avdmanager",
    ]
    avdmanager = next((str(path) for path in avdmanager_candidates if path.is_file()), None)
    if not avdmanager:
        avdmanager = shutil.which("avdmanager")
    sdkmanager_candidates = [
        sdk / "cmdline-tools" / "latest" / "bin" / "sdkmanager",
        sdk / "tools" / "bin" / "sdkmanager",
    ]
    sdkmanager = next((str(path) for path in sdkmanager_candidates if path.is_file()), None)
    if not sdkmanager:
        sdkmanager = shutil.which("sdkmanager")
    java = shutil.which("java")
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
    estimate = min(cpu_bound, memory_bound, disk_bound) if avds and emulator and adb else 0
    kvm_path = Path("/dev/kvm")
    kvm_accessible = kvm_path.exists() and os.access(kvm_path, os.R_OK | os.W_OK)
    readiness_blockers = []
    if platform.system() != "Linux":
        readiness_blockers.append("Android Emulator host agent currently requires Linux.")
    if platform.machine().lower() not in {"x86_64", "amd64"}:
        readiness_blockers.append("The supported hardware-accelerated host architecture is x86_64.")
    if not emulator:
        readiness_blockers.append("Android Emulator executable was not found.")
    if not adb:
        readiness_blockers.append("Android Debug Bridge (adb) was not found.")
    if not avds:
        readiness_blockers.append("No Android Virtual Devices were discovered.")
    if not kvm_accessible:
        readiness_blockers.append("KVM is not accessible; hardware acceleration is unavailable.")
    if total_mem is None or available_mem is None:
        readiness_blockers.append("Available system memory could not be measured.")
    elif available_gb < memory_per_guest_gb:
        readiness_blockers.append(
            f"Insufficient available RAM: {available_gb:.2f} GB available; "
            f"at least {memory_per_guest_gb:.2f} GB is budgeted for one guest."
        )
    if free_disk_gb < disk_per_guest_gb:
        readiness_blockers.append(
            f"Insufficient free disk: {free_disk_gb:.2f} GB available; "
            f"at least {disk_per_guest_gb:.2f} GB is budgeted for one guest."
        )
    if cpu_bound < 1:
        readiness_blockers.append("No CPU capacity is available under the conservative host budget.")
    if avd_error:
        readiness_blockers.append(
            f"Android Virtual Device discovery failed ({avd_error}); check the emulator installation."
        )
    return {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "architecture": platform.machine(),
        "cpu_count": cpu_count,
        "memory_total_bytes": total_mem,
        "memory_available_bytes": available_mem,
        "disk_free_bytes": disk.free,
        "kvm_present": kvm_path.exists(),
        "kvm_accessible": kvm_accessible,
        "android_sdk_root": str(sdk),
        "emulator_path": emulator,
        "adb_path": adb,
        "avdmanager_path": avdmanager,
        "sdkmanager_path": sdkmanager,
        "java_path": java,
        "avd_provisioning_toolchain_ready": bool(avdmanager and sdkmanager and java),
        "avd_provisioning_toolchain_blockers": [
            label for label, available in (
                ("Android avdmanager was not found.", avdmanager),
                ("Android sdkmanager was not found.", sdkmanager),
                ("Java runtime was not found.", java),
            ) if not available
        ],
        "avds": avds,
        "runtime_ready": not readiness_blockers,
        "readiness_blockers": readiness_blockers,
        "readiness_summary": (
            "Ready for conservative guest scheduling."
            if not readiness_blockers
            else "Not ready: " + " ".join(readiness_blockers)
        ),
        "hardware_acceleration_ready": kvm_accessible,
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
