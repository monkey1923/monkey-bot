"""Linux Android Emulator adapter.

This adapter launches existing AVDs only. It does not download SDK packages,
create virtual devices, bypass platform security, or claim boot readiness merely
because the emulator process was spawned.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Callable


class AndroidEmulatorAdapter:
    def __init__(
        self,
        avd_for_instance: Callable[[str], str],
        emulator_path: str | Path | None = None,
        avd_home: str | Path | None = None,
        extra_args: tuple[str, ...] = ("-no-audio", "-no-boot-anim"),
        proc_root: str | Path = "/proc",
        adb_path: str | Path | None = None,
        serial_for_instance: Callable[[str], str] | None = None,
        port_for_instance: Callable[[str], int] | None = None,
    ) -> None:
        self.avd_for_instance = avd_for_instance
        discovered = shutil.which("emulator")
        self.emulator_path = str(emulator_path or discovered or "")
        self.avd_home = Path(avd_home or Path.home() / ".android" / "avd").expanduser()
        self.extra_args = tuple(extra_args)
        self.proc_root = Path(proc_root)
        self.adb_path = str(adb_path or shutil.which("adb") or "")
        self.serial_for_instance = serial_for_instance
        self.port_for_instance = port_for_instance
        self._processes: dict[str, subprocess.Popen] = {}
        self.log_home = self.avd_home / "monkey-runtime-logs"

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

    def _matching_pids(self, avd_name: str) -> list[int]:
        """Find emulator processes by exact AVD argument after an agent restart."""
        matches: list[int] = []
        try:
            entries = list(self.proc_root.iterdir())
        except OSError:
            return matches
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                raw = (entry / "cmdline").read_bytes()
                argv = [part.decode("utf-8", errors="replace") for part in raw.split(bytes([0])) if part]
            except OSError:
                continue
            if not argv or Path(argv[0]).name not in {
                "emulator", "emulator64-arm", "emulator64-x86",
                "qemu-system-x86_64", "qemu-system-aarch64",
                "qemu-system-i386", "qemu-system-arm",
                "qemu-system-x86_64-headless", "qemu-system-aarch64-headless",
            }:
                continue
            if any(argv[index] == "-avd" and argv[index + 1] == avd_name for index in range(len(argv) - 1)):
                matches.append(int(entry.name))
        return matches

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
        if self._matching_pids(avd_name):
            return
        command = [self.emulator_path, "-avd", avd_name]
        if self.port_for_instance is not None:
            port = self.port_for_instance(instance_id)
            if isinstance(port, bool) or not isinstance(port, int) or port < 5554 or port > 65534 or port % 2:
                raise ValueError("Emulator console port must be an even integer from 5554 to 65534")
            command.extend(["-port", str(port)])
        command.extend(self.extra_args)
        if Path(avd_name).name != avd_name or avd_name in {".", ".."}:
            raise ValueError("Invalid AVD name")
        self.log_home.mkdir(mode=0o700, parents=True, exist_ok=True)
        log_path = self.log_home / f"{avd_name}.log"
        # Keep the latest launch diagnostics without unbounded append growth.
        with log_path.open("wb") as log:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log,
                                       stderr=subprocess.STDOUT, start_new_session=True,
                                       env={**os.environ, "ANDROID_AVD_HOME": str(self.avd_home)})
        self._processes[instance_id] = process

    def is_process_running(self, instance_id: str) -> bool:
        process = self._processes.get(instance_id)
        if process is not None and process.poll() is None:
            return True
        return bool(self._matching_pids(self.avd_for_instance(instance_id)))

    def stop(self, instance_id: str) -> None:
        process = self._processes.get(instance_id)
        if process is not None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            self._processes.pop(instance_id, None)
            return
        avd_name = self.avd_for_instance(instance_id)
        for pid in self._matching_pids(avd_name):
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                continue
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and (self.proc_root / str(pid)).exists():
                time.sleep(0.1)
            if (self.proc_root / str(pid)).exists():
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        self._processes.pop(instance_id, None)
    def restart_stalled(self, instance_id: str) -> str:
        """Restart an owned guest without wiping data; caller must hold its lease.

        Caller must serialize lifecycle operations and enforce retry budgets.
        """
        if self.is_process_running(instance_id) and self.is_booted(instance_id):
            return "already_booted"
        self.stop(instance_id)
        if self.is_process_running(instance_id):
            return "shutdown_unconfirmed"
        self.start(instance_id)
        return "restart_requested"

    def is_booted(self, instance_id: str) -> bool:
        """Perform one non-blocking boot-complete probe for the worker loop."""
        if not self.adb_path or not Path(self.adb_path).is_file():
            raise RuntimeError("ADB executable is unavailable; cannot verify Android boot")
        if self.serial_for_instance is not None:
            serial = self.serial_for_instance(instance_id)
        elif self.port_for_instance is not None:
            serial = f"emulator-{self.port_for_instance(instance_id)}"
        else:
            raise RuntimeError("No ADB serial mapping or console-port mapping is configured for this instance")
        if not serial or not serial.startswith("emulator-"):
            raise ValueError("ADB serial must be an emulator-<port> identifier")
        try:
            result = subprocess.run(
                [self.adb_path, "-s", serial, "shell", "getprop", "sys.boot_completed"],
                capture_output=True, text=True, timeout=5, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        if result.returncode != 0 or result.stdout.strip() != "1":
            return False
        # Boot completion alone does not guarantee that Android services work.
        try:
            services = subprocess.run(
                [self.adb_path, "-s", serial, "shell", "service", "check", "package"],
                capture_output=True, text=True, timeout=5, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return services.returncode == 0 and services.stdout.strip() == "Service package: found"

    def wait_until_booted(self, instance_id: str, timeout: float = 180,
                          poll_interval: float = 3) -> bool:
        """Wait for Android's boot-complete property through its configured ADB serial."""
        if timeout <= 0 or poll_interval <= 0:
            raise ValueError("timeout and poll_interval must be positive")
        if not self.adb_path or not Path(self.adb_path).is_file():
            raise RuntimeError("ADB executable is unavailable; cannot verify Android boot")
        if self.serial_for_instance is not None:
            serial = self.serial_for_instance(instance_id)
        elif self.port_for_instance is not None:
            serial = f"emulator-{self.port_for_instance(instance_id)}"
        else:
            raise RuntimeError("No ADB serial mapping or console-port mapping is configured for this instance")
        if not serial or not serial.startswith("emulator-"):
            raise ValueError("ADB serial must be an emulator-<port> identifier")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                result = subprocess.run(
                    [self.adb_path, "-s", serial, "shell", "getprop", "sys.boot_completed"],
                    capture_output=True, text=True, timeout=min(10, max(1, timeout)),
                    check=False,
                )
                if result.returncode == 0 and result.stdout.strip() == "1" and self.is_booted(instance_id):
                    return True
            except (OSError, subprocess.SubprocessError):
                pass
            time.sleep(min(poll_interval, max(0, deadline - time.monotonic())))
        return False
