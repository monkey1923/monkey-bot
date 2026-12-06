"""Linux Android Emulator adapter.

This adapter launches existing AVDs only. It does not download SDK packages,
create virtual devices, bypass platform security, or claim boot readiness merely
because the emulator process was spawned.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Callable


class AndroidEmulatorAdapter:
    def __init__(
        self,
        avd_for_instance: Callable[[str], str],
        emulator_path: str | Path | None = None,
        avd_home: str | Path | None = None,
        extra_args: tuple[str, ...] = ("-no-audio", "-no-boot-anim"),
    ) -> None:
        self.avd_for_instance = avd_for_instance
        discovered = shutil.which("emulator")
        self.emulator_path = str(emulator_path or discovered or "")
        self.avd_home = Path(avd_home or Path.home() / ".android" / "avd").expanduser()
        self.extra_args = tuple(extra_args)
        self._processes: dict[str, subprocess.Popen] = {}

    def check(self) -> dict[str, object]:
        """Report whether the emulator binary and at least one AVD are present."""
        if not self.emulator_path:
            return {
                "available": False,
                "reason": "Android emulator executable was not found on PATH",
                "avd_home": str(self.avd_home),
            }
        if not Path(self.emulator_path).is_file():
            return {
                "available": False,
                "reason": "Configured emulator executable does not exist",
                "avd_home": str(self.avd_home),
            }
        if not self.avd_home.is_dir():
            return {
                "available": False,
                "reason": "Android AVD directory does not exist",
                "avd_home": str(self.avd_home),
            }
        try:
            result = subprocess.run(
                [self.emulator_path, "-list-avds"],
                check=True,
                capture_output=True,
                text=True,
                timeout=10,
                env={**os.environ, "ANDROID_AVD_HOME": str(self.avd_home)},
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return {
                "available": False,
                "reason": f"Could not query Android virtual devices: {type(exc).__name__}",
                "avd_home": str(self.avd_home),
            }
        avds = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        return {
            "available": bool(avds),
            "reason": None if avds else "No Android virtual devices are configured",
            "avd_home": str(self.avd_home),
            "avds": avds,
        }

    def start(self, instance_id: str) -> None:
        if not instance_id or not instance_id.strip():
            raise ValueError("instance_id is required")
        existing = self._processes.get(instance_id)
        if existing is not None and existing.poll() is None:
            return
        status = self.check()
        if not status["available"]:
            raise RuntimeError(str(status["reason"]))
        avd_name = self.avd_for_instance(instance_id)
        if avd_name not in status["avds"]:
            raise RuntimeError(f"AVD is not configured for instance: {avd_name}")
        command = [
            self.emulator_path,
            "-avd",
            avd_name,
            *self.extra_args,
        ]
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env={**os.environ, "ANDROID_AVD_HOME": str(self.avd_home)},
        )
        self._processes[instance_id] = process

    def is_process_running(self, instance_id: str) -> bool:
        process = self._processes.get(instance_id)
        return process is not None and process.poll() is None

    def stop(self, instance_id: str) -> None:
        process = self._processes.get(instance_id)
        if process is None:
            return
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        self._processes.pop(instance_id, None)
