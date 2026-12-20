"""Read-only Linux cloud host readiness checks; no provisioning or secrets."""
import json
import os
import platform
import shutil
import sys
from pathlib import Path


def evaluate(*, linux, kvm_access, qemu, adb, memory_mib, disk_mib):
    checks = {
        "linux": linux,
        "kvm_access": kvm_access,
        "qemu": qemu,
        "adb": adb,
        "memory_budget": memory_mib >= 4096,
        "disk_budget": disk_mib >= 20480,
    }
    return {"checks": checks, "ready_for_boot_test": all(checks.values()),
            "available_memory_mib": memory_mib, "free_disk_mib": disk_mib}


def available_memory_mib():
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def main():
    linux = platform.system() == "Linux"
    result = evaluate(
        linux=linux,
        kvm_access=linux and os.access("/dev/kvm", os.R_OK | os.W_OK),
        qemu=bool(shutil.which("qemu-system-x86_64")),
        adb=bool(shutil.which("adb")),
        memory_mib=available_memory_mib() if linux else 0,
        disk_mib=shutil.disk_usage(Path.cwd()).free // (1024 * 1024),
    )
    print(json.dumps(result, indent=2))
    return 0 if result["ready_for_boot_test"] else 1


if __name__ == "__main__":
    sys.exit(main())
