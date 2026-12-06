#!/usr/bin/env python3
"""Read-only diagnostics for a free, local Android-emulator host.

This script does not install packages, create AVDs, start emulators, or change
system settings. It reports whether the current Linux host appears suitable
for a first local Android Emulator test.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
from pathlib import Path


def _read_mem_available_mb() -> int | None:
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def _find_sdk() -> Path | None:
    candidates = []
    for key in ("ANDROID_SDK_ROOT", "ANDROID_HOME"):
        value = os.environ.get(key)
        if value:
            candidates.append(Path(value).expanduser())
    candidates.extend([
        Path.home() / "Android" / "Sdk",
        Path("/opt/android-sdk"),
        Path("/usr/lib/android-sdk"),
    ])
    for candidate in candidates:
        if candidate.is_dir() and (
            (candidate / "platform-tools" / "adb").exists()
            or (candidate / "emulator" / "emulator").exists()
        ):
            return candidate
    return None


def collect_diagnostics() -> dict:
    system = platform.system()
    architecture = platform.machine()
    sdk = _find_sdk()
    emulator_on_path = shutil.which("emulator")
    adb_on_path = shutil.which("adb")
    kvm = Path("/dev/kvm")
    kvm_present = kvm.exists()
    try:
        kvm_accessible = kvm_present and os.access(kvm, os.R_OK | os.W_OK)
    except OSError:
        kvm_accessible = False

    try:
        disk_free_gb = round(shutil.disk_usage(Path.home()).free / (1024 ** 3), 1)
    except OSError:
        disk_free_gb = None

    sdk_emulator = str(sdk / "emulator" / "emulator") if sdk else None
    sdk_adb = str(sdk / "platform-tools" / "adb") if sdk else None
    emulator_path = emulator_on_path or (
        sdk_emulator if sdk_emulator and Path(sdk_emulator).is_file() else None
    )
    adb_path = adb_on_path or (
        sdk_adb if sdk_adb and Path(sdk_adb).is_file() else None
    )

    blockers = []
    if system != "Linux":
        blockers.append("The first local emulator prototype currently targets Linux.")
    if architecture not in {"x86_64", "amd64"}:
        blockers.append("The standard Android Emulator host acceleration path expects x86_64.")
    if not emulator_path:
        blockers.append("Android Emulator executable was not found.")
    if not adb_path:
        blockers.append("Android Debug Bridge (adb) was not found.")
    if not kvm_accessible:
        blockers.append("KVM is not accessible; hardware-accelerated emulator startup is unavailable.")
    if disk_free_gb is not None and disk_free_gb < 20:
        blockers.append("Less than 20 GB of free home-directory storage is available.")

    return {
        "system": system,
        "architecture": architecture,
        "android_sdk": str(sdk) if sdk else None,
        "emulator_executable": emulator_path,
        "adb_executable": adb_path,
        "kvm_present": kvm_present,
        "kvm_accessible": kvm_accessible,
        "memory_available_mb": _read_mem_available_mb(),
        "home_disk_free_gb": disk_free_gb,
        "hardware_accelerated_test_ready": not blockers,
        "blockers_or_warnings": blockers,
        "safety": "read_only_no_install_or_emulator_created",
    }


if __name__ == "__main__":
    print(json.dumps(collect_diagnostics(), indent=2))
