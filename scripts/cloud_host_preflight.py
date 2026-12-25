"""Read-only Linux cloud host readiness checks; no provisioning or secrets."""
import argparse
import json
import os
import platform
import shutil
import sys
from pathlib import Path


def evaluate(*, linux, kvm_access, qemu, adb, memory_mib, disk_mib, min_memory_mib=4096, min_disk_mib=20480):
    if min_memory_mib <= 0 or min_disk_mib <= 0:
        raise ValueError("Resource thresholds must be positive")
    checks = {
        "linux": linux,
        "kvm_access": kvm_access,
        "qemu": qemu,
        "adb": adb,
        "memory_budget": memory_mib >= min_memory_mib,
        "disk_budget": disk_mib >= min_disk_mib,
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


def positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def apply_kvm_probe(result, probe_result):
    """Require a successful functional probe when explicitly requested."""
    result["kvm_probe"] = probe_result
    result["checks"]["kvm_functional"] = probe_result.get("ready") is True
    result["ready_for_boot_test"] = all(result["checks"].values())
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--min-memory-mib", type=positive_int, default=4096)
    parser.add_argument("--min-disk-mib", type=positive_int, default=20480)
    parser.add_argument("--probe-kvm", action="store_true",
                        help="Create and immediately release an empty KVM VM")
    args = parser.parse_args()
    linux = platform.system() == "Linux"
    result = evaluate(
        min_memory_mib=args.min_memory_mib,
        min_disk_mib=args.min_disk_mib,
        linux=linux,
        kvm_access=linux and os.access("/dev/kvm", os.R_OK | os.W_OK),
        qemu=bool(shutil.which("qemu-system-x86_64")),
        adb=bool(shutil.which("adb")),
        memory_mib=available_memory_mib() if linux else 0,
        disk_mib=shutil.disk_usage(Path.cwd()).free // (1024 * 1024),
    )
    result["thresholds_mib"] = {"memory": args.min_memory_mib, "disk": args.min_disk_mib}
    if args.probe_kvm:
        if __package__:
            from .cloud_kvm_probe import probe
        else:
            from cloud_kvm_probe import probe
        apply_kvm_probe(result, probe())
    else:
        result["kvm_probe"] = {"stage": "not_requested"}
    print(json.dumps(result, indent=2))
    return 0 if result["ready_for_boot_test"] else 1


if __name__ == "__main__":
    sys.exit(main())
