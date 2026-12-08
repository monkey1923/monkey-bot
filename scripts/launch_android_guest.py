#!/usr/bin/env python3
"""Provision (if needed), launch, and verify one Monkey Bot Android guest."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path

from app.avd_provisioner import AvdProvisioner
from app.android_emulator_adapter import AndroidEmulatorAdapter


def _find_tool(name: str, sdk_root: Path) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    candidates = {
        "avdmanager": [sdk_root / "cmdline-tools" / "latest" / "bin" / "avdmanager"],
        "emulator": [sdk_root / "emulator" / "emulator"],
        "adb": [sdk_root / "platform-tools" / "adb"],
    }
    return next((str(p) for p in candidates.get(name, []) if p.is_file()), None)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk-root", default=os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME"))
    parser.add_argument("--avd-home", default=os.environ.get("ANDROID_AVD_HOME"))
    parser.add_argument("--instance-id", required=True)
    parser.add_argument("--avd-name", default="monkeybot_0001")
    parser.add_argument("--system-image", help="Installed SDK image; required only when AVD must be created")
    parser.add_argument("--device-id", default="pixel_2")
    parser.add_argument("--console-port", type=int, default=5554)
    parser.add_argument("--boot-timeout", type=float, default=240)
    args = parser.parse_args()

    if not args.instance_id.strip():
        parser.error("--instance-id cannot be blank")
    if not args.avd_name.startswith("monkeybot_"):
        parser.error("--avd-name must be a Monkey Bot-managed AVD")
    if args.console_port < 5554 or args.console_port > 65534 or args.console_port % 2:
        parser.error("--console-port must be an even port from 5554 to 65534")

    sdk_root = Path(args.sdk_root).expanduser() if args.sdk_root else Path.home() / "Android" / "Sdk"
    avd_home = Path(args.avd_home).expanduser() if args.avd_home else Path.home() / ".android" / "avd"
    env = {**os.environ, "ANDROID_SDK_ROOT": str(sdk_root), "ANDROID_AVD_HOME": str(avd_home)}
    avdmanager = _find_tool("avdmanager", sdk_root)
    emulator = _find_tool("emulator", sdk_root)
    adb = _find_tool("adb", sdk_root)
    missing = [name for name, path in (("emulator", emulator), ("adb", adb)) if not path]
    if missing:
        print(json.dumps({"state": "blocked", "blockers": [f"{name} executable not found" for name in missing]}, indent=2))
        return 2

    os.environ.update(env)
    avd_home.mkdir(parents=True, exist_ok=True)
    if not (avd_home / f"{args.avd_name}.ini").is_file():
        if not avdmanager or not args.system_image:
            print(json.dumps({"state": "blocked", "blockers": ["AVD is missing; provide --system-image and install avdmanager"]}, indent=2))
            return 2
        provisioner = AvdProvisioner(avdmanager, args.system_image, args.device_id, env=env)
        try:
            provisioner.create(args.avd_name)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            print(json.dumps({"state": "provision_failed", "error": f"{type(exc).__name__}: {exc}"}, indent=2))
            return 2

    adapter = AndroidEmulatorAdapter(
        avd_for_instance=lambda _instance: args.avd_name,
        emulator_path=emulator,
        avd_home=avd_home,
        adb_path=adb,
        port_for_instance=lambda _instance: args.console_port,
        ownership_dir=Path.home() / ".cache" / "monkey-bot" / "avd-ownership",
    )
    try:
        adapter.start(args.instance_id)
        booted = adapter.wait_until_booted(args.instance_id, timeout=args.boot_timeout)
        if not booted:
            adapter.stop(args.instance_id)
            print(json.dumps({"state": "boot_timeout", "instance_id": args.instance_id, "avd": args.avd_name}, indent=2))
            return 3
        print(json.dumps({
            "state": "booted",
            "instance_id": args.instance_id,
            "avd": args.avd_name,
            "adb_serial": f"emulator-{args.console_port}",
            "note": "Guest remains running; manage its lease and shutdown through the host agent.",
        }, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({"state": "launch_failed", "error": f"{type(exc).__name__}: {exc}"}, indent=2))
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
