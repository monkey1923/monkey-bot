#!/usr/bin/env python3
"""Print a machine-readable Android runtime host report."""
from __future__ import annotations

import argparse
import json

from app.host_capabilities import probe_host


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default=".")
    parser.add_argument("--sdk-root")
    args = parser.parse_args()
    report = probe_host(workspace=args.workspace, sdk_root=args.sdk_root)
    print(json.dumps(report, indent=2))
    return 0 if report["emulator_path"] and report["avds"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
