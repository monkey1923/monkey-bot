#!/usr/bin/env python3
"""Read-only diagnostics for a Linux host intended to run Monkey Bot emulators.

This script does not install packages, change host settings, or create containers.
It reports basic prerequisites only; a successful result is not a capacity
benchmark and does not certify support for any particular emulator count.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
from pathlib import Path


def command_output(command: list[str]) -> tuple[bool, str]:
    try:
        result = subprocess.run(
            command, check=False, capture_output=True, text=True, timeout=8
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    output = (result.stdout or result.stderr).strip()
    return result.returncode == 0, output[:1200]


def main() -> int:
    checks: dict[str, dict[str, object]] = {}
    checks["linux_host"] = {
        "ok": platform.system() == "Linux",
        "detail": f"{platform.system()} {platform.release()}",
    }

    docker_path = shutil.which("docker")
    docker_ok, docker_detail = (
        command_output(["docker", "info", "--format", "{{.ServerVersion}}"])
        if docker_path else (False, "docker executable not found")
    )
    checks["docker_daemon"] = {
        "ok": bool(docker_path and docker_ok),
        "detail": docker_detail or "Docker daemon is unavailable",
    }

    kvm = Path("/dev/kvm")
    checks["kvm_device"] = {
        "ok": kvm.exists() and os.access(kvm, os.R_OK | os.W_OK),
        "detail": (
            f"{kvm} exists and is accessible" if kvm.exists()
            else "No /dev/kvm device; hardware acceleration is unavailable here"
        ),
    }

    cpuinfo = Path("/proc/cpuinfo")
    flags = ""
    if cpuinfo.exists():
        try:
            for line in cpuinfo.read_text(errors="ignore").splitlines():
                if line.lower().startswith(("flags", "features")):
                    flags = line.partition(":")[2].lower()
                    break
        except OSError:
            pass
    virt_flags = [flag for flag in ("vmx", "svm") if flag in flags.split()]
    checks["cpu_virtualization_flags"] = {
        "ok": bool(virt_flags),
        "detail": ", ".join(virt_flags) if virt_flags else
                  "No vmx/svm flag visible (may be hidden by the hypervisor)",
    }

    try:
        meminfo = Path("/proc/meminfo").read_text()
        available_kib = next(
            int(line.split()[1]) for line in meminfo.splitlines()
            if line.startswith("MemAvailable:")
        )
        available_gib = round(available_kib / 1024 / 1024, 2)
        checks["available_memory"] = {
            "ok": available_gib >= 8,
            "detail": f"{available_gib} GiB available; 8 GiB is only a minimal single-host screening threshold",
        }
    except (OSError, StopIteration, ValueError):
        checks["available_memory"] = {
            "ok": False, "detail": "Unable to read available memory"
        }

    disk_ok, disk_detail = command_output(["df", "-h", str(Path.home())])
    checks["home_disk"] = {
        "ok": disk_ok, "detail": disk_detail or "Unable to inspect home filesystem"
    }

    ready = all(bool(item["ok"]) for item in checks.values())
    print(json.dumps({
        "host": platform.node() or "unknown",
        "emulator_host_screening_passed": ready,
        "checks": checks,
        "warning": (
            "Passing these checks does not establish capacity for 160 emulators. "
            "Benchmark one emulator, then a small batch, and measure RAM, CPU, "
            "disk, thermals, and stability before increasing concurrency."
        ),
    }, indent=2))
    return 0 if ready else 1


if __name__ == "__main__":
    raise SystemExit(main())
