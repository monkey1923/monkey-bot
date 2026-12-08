#!/usr/bin/env python3
"""Provision a pool of Monkey Bot-owned Android Virtual Devices.

The Android SDK and requested system image must already be installed. This
script never downloads packages and never deletes existing AVDs.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path

from app.avd_provisioner import AvdProvisioner


def _tool(name: str, sdk_root: Path) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    candidates = {
        "avdmanager": [
            sdk_root / "cmdline-tools" / "latest" / "bin" / "avdmanager",
            sdk_root / "tools" / "bin" / "avdmanager",
        ],
        "emulator": [sdk_root / "emulator" / "emulator"],
    }
    return next((str(path) for path in candidates.get(name, []) if path.is_file()), None)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk-root", default=os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME"))
    parser.add_argument("--avd-home", default=os.environ.get("ANDROID_AVD_HOME"))
    parser.add_argument("--system-image", required=True, help="Installed SDK package, e.g. system-images;android-35;google_apis;x86_64")
    parser.add_argument("--device-id", default="pixel_2")
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--name-prefix", default="monkeybot")
    parser.add_argument("--assigned", action="append", default=[], help="Existing bot AVD assigned to a guest; repeat as needed")
    args = parser.parse_args()

    if args.count < 0:
        parser.error("--count cannot be negative")
    sdk_root = Path(args.sdk_root).expanduser() if args.sdk_root else Path.home() / "Android" / "Sdk"
    avd_home = Path(args.avd_home).expanduser() if args.avd_home else Path.home() / ".android" / "avd"
    env = {**os.environ, "ANDROID_SDK_ROOT": str(sdk_root), "ANDROID_AVD_HOME": str(avd_home)}
    avdmanager = _tool("avdmanager", sdk_root)
    emulator = _tool("emulator", sdk_root)
    if not avdmanager or not emulator:
        print(json.dumps({
            "created": [],
            "error": "Android SDK tools missing",
            "blockers": [
                label for label, path in (
                    ("avdmanager not found", avdmanager),
                    ("emulator not found", emulator),
                ) if not path
            ],
        }, indent=2))
        return 2

    try:
        listed = subprocess.run(
            [emulator, "-list-avds"], capture_output=True, text=True,
            check=True, timeout=15, env=env,
        )
        installed = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
        provisioner = AvdProvisioner(
            avdmanager, args.system_image, args.device_id, args.name_prefix,
            env=env,
        )
        before = set(installed)
        pool = provisioner.ensure_pool(args.count, installed, set(args.assigned))
        created = sorted(set(pool) - before)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(json.dumps({
            "created": [],
            "error": f"{type(exc).__name__}: {exc}",
        }, indent=2))
        return 2

    print(json.dumps({
        "created": created,
        "managed_pool": pool,
        "requested_count": args.count,
        "assigned_preserved": sorted(set(args.assigned)),
        "sdk_root": str(sdk_root),
        "avd_home": str(avd_home),
        "system_image": args.system_image,
        "note": "AVDs are provisioned, not boot-tested. Run the host readiness probe and guest smoke test next.",
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
