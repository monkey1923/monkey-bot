#!/usr/bin/env python3
"""Print a machine-readable Android emulator host readiness report.

Exit codes:
  0: required Android runtime prerequisites are present
  1: host is not runtime-ready
  2: probe failed or arguments are invalid
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from app.host_capabilities import probe_host


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default=".", help="filesystem path used for free-space measurement")
    parser.add_argument("--sdk-root", default=None, help="Android SDK root (defaults to ANDROID_SDK_ROOT/ANDROID_HOME)")
    parser.add_argument("--memory-per-guest-gb", type=float, default=1.5)
    parser.add_argument("--disk-per-guest-gb", type=float, default=4.0)
    args = parser.parse_args()

    try:
        report = probe_host(
            workspace=Path(args.workspace),
            sdk_root=args.sdk_root,
            memory_per_guest_gb=args.memory_per_guest_gb,
            disk_per_guest_gb=args.disk_per_guest_gb,
        )
    except (OSError, ValueError) as exc:
        print(json.dumps({"runtime_ready": False, "error": type(exc).__name__, "detail": str(exc)}))
        return 2

    print(json.dumps(report, indent=2, sort_keys=True))
    if report["runtime_ready"]:
        print("Android runtime prerequisites: READY", file=sys.stderr)
        return 0

    print("Android runtime prerequisites: NOT READY", file=sys.stderr)
    for blocker in report["readiness_blockers"]:
        print(f"- {blocker}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
