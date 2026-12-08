#!/usr/bin/env python3
"""Boot one explicitly selected Android AVD and verify ADB screenshot capture.

This is an opt-in hardware smoke test. It starts and then stops the selected
AVD, writes one PNG screenshot, and does not enroll a host or contact a
coordinator. Use a disposable or otherwise idle AVD.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from app.android_emulator_adapter import AndroidEmulatorAdapter
from app.host_capabilities import probe_host


SMOKE_INSTANCE_ID = "monkeybot-host-smoke-test"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def run_smoke_test(
    adapter: AndroidEmulatorAdapter,
    avd_name: str,
    adb_path: str,
    serial: str,
    output_path: str | Path,
    timeout_seconds: float = 300,
    poll_seconds: float = 3,
    runner=subprocess.run,
    clock=time.monotonic,
    sleep=time.sleep,
) -> dict[str, object]:
    """Start one AVD, wait for Android boot, capture a PNG, and always stop it."""
    output = Path(output_path).expanduser()
    if output.exists():
        raise FileExistsError(f"Refusing to overwrite existing screenshot: {output}")
    if timeout_seconds <= 0 or poll_seconds <= 0:
        raise ValueError("timeout_seconds and poll_seconds must be positive")
    if not avd_name.strip() or not adb_path or not serial.startswith("emulator-"):
        raise ValueError("AVD name, ADB executable, and emulator serial are required")

    started = False
    booted = False
    try:
        adapter.start(SMOKE_INSTANCE_ID)
        started = True
        deadline = clock() + timeout_seconds
        while clock() < deadline:
            if adapter.is_booted(SMOKE_INSTANCE_ID):
                booted = True
                break
            sleep(min(poll_seconds, max(0, deadline - clock())))
        if not booted:
            raise TimeoutError(
                f"Android did not report sys.boot_completed=1 within {timeout_seconds:g}s"
            )

        result = runner(
            [adb_path, "-s", serial, "exec-out", "screencap", "-p"],
            capture_output=True,
            timeout=30,
            check=False,
        )
        png = result.stdout
        if result.returncode != 0:
            raise RuntimeError("ADB screenshot command failed")
        if not isinstance(png, bytes) or not png.startswith(PNG_SIGNATURE):
            raise RuntimeError("ADB returned data that is not a PNG screenshot")

        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("xb") as handle:
            handle.write(png)
        return {
            "success": True,
            "avd": avd_name,
            "serial": serial,
            "android_booted": True,
            "screenshot_path": str(output.resolve()),
            "screenshot_bytes": len(png),
        }
    finally:
        if started:
            adapter.stop(SMOKE_INSTANCE_ID)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--avd", required=True, help="Exact AVD name to boot and stop")
    parser.add_argument("--port", type=int, default=5554, help="Even emulator console port")
    parser.add_argument("--sdk-root")
    parser.add_argument("--avd-home", default=str(Path.home() / ".android" / "avd"))
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--output", help="PNG destination (must not already exist)")
    args = parser.parse_args()

    if args.port < 5554 or args.port > 65534 or args.port % 2:
        parser.error("--port must be an even integer from 5554 through 65534")
    if args.timeout <= 0:
        parser.error("--timeout must be positive")

    avd_home = Path(args.avd_home).expanduser()
    os.environ["ANDROID_AVD_HOME"] = str(avd_home)
    report = probe_host(sdk_root=args.sdk_root)
    if report.get("runtime_ready") is not True:
        print(json.dumps(report, indent=2))
        print("Host preflight is blocked; no emulator was started.", file=sys.stderr)
        return 2
    if args.avd not in report.get("avds", []):
        print(f"Selected AVD was not discovered: {args.avd}", file=sys.stderr)
        return 2

    adb_path = str(report["adb_path"])
    emulator_path = str(report["emulator_path"])
    serial = f"emulator-{args.port}"
    output = Path(args.output) if args.output else Path.cwd() / f"{args.avd}-smoke-test.png"
    adapter = AndroidEmulatorAdapter(
        lambda _instance_id: args.avd,
        emulator_path=emulator_path,
        avd_home=avd_home,
        adb_path=adb_path,
        serial_for_instance=lambda _instance_id: serial,
        port_for_instance=lambda _instance_id: args.port,
    )
    try:
        result = run_smoke_test(
            adapter, args.avd, adb_path, serial, output,
            timeout_seconds=args.timeout,
        )
    except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
        print(json.dumps({"success": False, "error": str(exc)}, indent=2))
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
