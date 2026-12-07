"""Linux Android Emulator adapter.

This adapter launches existing AVDs only. It does not download SDK packages,
create virtual devices, bypass platform security, or claim boot readiness merely
because the emulator process was spawned.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import signal
import subprocess
import threading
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
        ownership_dir: str | Path | None = None,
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
        self.ownership_dir = Path(ownership_dir or Path.home() / ".cache" / "monkey-bot" / "avd-ownership").expanduser()
        self._ownership_fds: dict[str, object] = {}
        self._port_fds: dict[str, object] = {}
        self._start_lock = threading.RLock()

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
        except OSError as exc:
            raise RuntimeError("Cannot inspect /proc; refusing to assume no emulator process exists") from exc
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                raw = (entry / "cmdline").read_bytes()
                argv = [part.decode("utf-8", errors="replace") for part in raw.split(bytes([0])) if part]
            except FileNotFoundError:
                # The process exited while /proc was being scanned.
                continue
            except PermissionError as exc:
                raise RuntimeError(
                    f"Cannot inspect process {entry.name}; emulator ownership is uncertain"
                ) from exc
            except OSError as exc:
                raise RuntimeError(
                    f"Cannot inspect process {entry.name}; emulator ownership is uncertain"
                ) from exc
            if not argv or Path(argv[0]).name not in {"emulator", "emulator64-arm", "emulator64-x86"}:
                continue
            if any(argv[index] == "-avd" and argv[index + 1] == avd_name for index in range(len(argv) - 1)):
                matches.append(int(entry.name))
        return matches

    def _process_start_time(self, pid: int) -> int | None:
        """Read Linux /proc start ticks to distinguish a live PID from PID reuse."""
        try:
            raw = (self.proc_root / str(pid) / "stat").read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise RuntimeError(
                f"Cannot verify start time for process {pid}; process identity is uncertain"
            ) from exc
        # comm is parenthesized and may itself contain spaces or parentheses.
        closing = raw.rfind(")")
        if closing < 0:
            raise RuntimeError(f"Process {pid} has malformed /proc stat data")
        fields = raw[closing + 1:].strip().split()
        try:
            return int(fields[19])  # field 22 (starttime), after pid and comm
        except (IndexError, ValueError) as exc:
            raise RuntimeError(f"Process {pid} has malformed /proc start time") from exc
    def _ownership_path(self, avd_name: str) -> Path:
        digest = hashlib.sha256(avd_name.encode("utf-8")).hexdigest()
        return self.ownership_dir / f"{digest}.lock"

    def _port_ownership_path(self, port: int) -> Path:
        return self.ownership_dir / f"console-port-{port}.lock"

    def _matching_port_pids(self, port: int) -> list[int]:
        """Find emulator processes using a console port, failing closed on unreadable /proc."""
        matches: list[int] = []
        try:
            entries = list(self.proc_root.iterdir())
        except OSError as exc:
            raise RuntimeError(
                "Cannot inspect /proc; refusing to assume emulator console port is free"
            ) from exc
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                raw = (entry / "cmdline").read_bytes()
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise RuntimeError(
                    f"Cannot inspect process {entry.name}; console-port ownership is uncertain"
                ) from exc
            argv = [
                part.decode("utf-8", errors="replace")
                for part in raw.split(bytes([0])) if part
            ]
            if not argv or Path(argv[0]).name not in {
                "emulator", "emulator64-arm", "emulator64-x86"
            }:
                continue
            if "-port" not in argv:
                raise RuntimeError(
                    f"Emulator process {entry.name} has no explicit console port; "
                    "refusing to assume the requested port is free"
                )
            index = argv.index("-port")
            if index + 1 >= len(argv) or not argv[index + 1].isdigit():
                raise RuntimeError(
                    f"Emulator process {entry.name} has an unreadable console port; "
                    "port ownership is uncertain"
                )
            if argv[index + 1] == str(port):
                matches.append(int(entry.name))
        return matches

    def _claim_console_port(self, instance_id: str, port: int) -> None:
        """Reserve a console port across host-agent processes using flock."""
        if instance_id in self._port_fds:
            return
        self.ownership_dir.mkdir(parents=True, exist_ok=True)
        handle = self._port_ownership_path(port).open("a+", encoding="utf-8")
        try:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError(
                    f"Emulator console port {port} is reserved by another host-agent process"
                ) from exc
            handle.seek(0)
            raw = handle.read()
            try:
                record = json.loads(raw) if raw.strip() else {}
            except json.JSONDecodeError as exc:
                raise RuntimeError(
                    f"Console port {port} ownership metadata is invalid"
                ) from exc
            matches = self._matching_port_pids(port)
            if len(matches) > 1:
                raise RuntimeError(
                    f"Console port {port} is used by multiple emulator processes; "
                    "ownership is ambiguous and requires operator review"
                )
            if matches:
                if record.get("instance_id") != instance_id or record.get("pid") != matches[0] or (
                    record.get("start_ticks") is not None
                    and record.get("start_ticks") != self._process_start_time(matches[0])
                ):
                    raise RuntimeError(
                        f"Emulator console port {port} is already used by another or "
                        "unverified profile"
                    )
                self._port_fds[instance_id] = handle
                return
            handle.seek(0)
            handle.truncate()
            handle.write(json.dumps({"instance_id": instance_id, "pid": None, "port": port}) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
            self._port_fds[instance_id] = handle
        except Exception:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()
            raise

    def _record_console_port_pid(self, instance_id: str, port: int, pid: int) -> None:
        handle = self._port_fds[instance_id]
        handle.seek(0)
        handle.truncate()
        handle.write(json.dumps({"instance_id": instance_id, "pid": pid, "port": port, "start_ticks": self._process_start_time(pid)}) + "\n")
        handle.flush()
        os.fsync(handle.fileno())

    def _release_console_port(self, instance_id: str) -> None:
        handle = self._port_fds.pop(instance_id, None)
        if handle is None:
            return
        try:
            handle.seek(0)
            handle.truncate()
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()

    def _claim_avd(self, instance_id: str, avd_name: str) -> tuple[object, int | None]:
        """Take an OS process lock and validate persistent ownership metadata."""
        self.ownership_dir.mkdir(parents=True, exist_ok=True)
        handle = self._ownership_path(avd_name).open("a+", encoding="utf-8")
        try:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError(f"AVD {avd_name} is locked by another host-agent process") from exc
            handle.seek(0)
            raw = handle.read()
            try:
                record = json.loads(raw) if raw.strip() else {}
            except json.JSONDecodeError:
                record = {"invalid": True}
            matches = self._matching_pids(avd_name)
            if len(matches) > 1:
                raise RuntimeError(
                    f"AVD {avd_name} has multiple matching emulator processes; "
                    "ownership is ambiguous and requires operator review"
                )
            if matches:
                owner = record.get("instance_id")
                recorded_pid = record.get("pid")
                if owner != instance_id or recorded_pid != matches[0] or (
                    record.get("start_ticks") is not None
                    and record.get("start_ticks") != self._process_start_time(matches[0])
                ):
                    raise RuntimeError(
                        f"AVD {avd_name} already has an emulator process; ownership is "
                        "unknown or belongs to another profile"
                    )
                self._ownership_fds[instance_id] = handle
                return handle, recorded_pid
            # No process is using this AVD. Stale metadata can safely be replaced.
            handle.seek(0)
            handle.truncate()
            handle.write(json.dumps({"instance_id": instance_id, "pid": None, "start_ticks": None}) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
            self._ownership_fds[instance_id] = handle
            return handle, None
        except Exception:
            handle.close()
            raise

    def _record_avd_pid(self, instance_id: str, avd_name: str, pid: int) -> None:
        handle = self._ownership_fds[instance_id]
        handle.seek(0)
        handle.truncate()
        handle.write(json.dumps({"instance_id": instance_id, "pid": pid, "start_ticks": self._process_start_time(pid)}) + "\n")
        handle.flush()
        os.fsync(handle.fileno())

    def _release_avd_claim(self, instance_id: str, avd_name: str) -> None:
        handle = self._ownership_fds.pop(instance_id, None)
        if handle is None:
            return
        try:
            handle.seek(0)
            handle.truncate()
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()

    def start(self, instance_id: str) -> None:
        if not instance_id or not instance_id.strip():
            raise ValueError("instance_id is required")
        with self._start_lock:
            existing = self._processes.get(instance_id)
            if existing is not None and existing.poll() is None:
                self._assert_local_process_owned(instance_id, existing)
                return
            status = self.check()
            if not status["available"]:
                raise RuntimeError(str(status["reason"]))
            avd_name = self.avd_for_instance(instance_id)
            if avd_name not in status["avds"]:
                raise RuntimeError(f"AVD is not configured for instance: {avd_name}")
            if self.port_for_instance is not None:
                requested_port = self.port_for_instance(instance_id)
                for other_id, process in self._processes.items():
                    if other_id == instance_id or process.poll() is not None:
                        continue
                    if self.port_for_instance(other_id) == requested_port:
                        raise RuntimeError(
                            f"Emulator console port {requested_port} is already assigned "
                            f"to active profile {other_id}"
                        )
            for other_id, process in self._processes.items():
                if other_id != instance_id and process.poll() is None:
                    if self.avd_for_instance(other_id) == avd_name:
                        raise RuntimeError(
                            f"AVD {avd_name} is already assigned to active profile {other_id}"
                        )
            if instance_id in self._ownership_fds:
                return
            port = self.port_for_instance(instance_id) if self.port_for_instance is not None else None
            if port is not None and (
                isinstance(port, bool) or not isinstance(port, int)
                or port < 5554 or port > 65534 or port % 2
            ):
                raise ValueError("Emulator console port must be an even integer from 5554 to 65534")
            _, existing_pid = self._claim_avd(instance_id, avd_name)
            try:
                if port is not None:
                    self._claim_console_port(instance_id, port)
                if existing_pid is not None:
                    if port is not None:
                        self._record_console_port_pid(instance_id, port, existing_pid)
                    return
            except Exception:
                self._release_console_port(instance_id)
                self._release_avd_claim(instance_id, avd_name)
                raise
            command = [self.emulator_path, "-avd", avd_name]
            if port is not None:
                command.extend(["-port", str(port)])
            command.extend(self.extra_args)
            process = None
            try:
                process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, start_new_session=True,
                                           env={**os.environ, "ANDROID_AVD_HOME": str(self.avd_home)})
                self._processes[instance_id] = process
                self._record_avd_pid(instance_id, avd_name, process.pid)
                if port is not None:
                    self._record_console_port_pid(instance_id, port, process.pid)
            except Exception as start_error:
                if process is None:
                    self._release_console_port(instance_id)
                    self._release_avd_claim(instance_id, avd_name)
                    raise
                # Popen succeeded but ownership metadata may have failed. Do not
                # drop the lock while a newly spawned emulator could still run.
                stopped = process.poll() is not None
                if not stopped:
                    try:
                        process.terminate()
                        process.wait(timeout=10)
                    except Exception:
                        try:
                            process.kill()
                            process.wait(timeout=5)
                        except Exception:
                            pass
                    stopped = process.poll() is not None
                if stopped:
                    self._processes.pop(instance_id, None)
                    self._release_console_port(instance_id)
                    self._release_avd_claim(instance_id, avd_name)
                    raise
                raise RuntimeError(
                    f"Could not record emulator ownership for {instance_id}; "
                    "process may still be running and AVD ownership remains reserved"
                ) from start_error

    def _assert_local_process_owned(self, instance_id: str, process: subprocess.Popen) -> None:
        handle = self._ownership_fds.get(instance_id)
        if handle is None:
            raise RuntimeError(
                f"Active emulator for {instance_id} has no ownership lock"
            )
        handle.seek(0)
        try:
            record = json.loads(handle.read() or "{}")
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                f"Active emulator for {instance_id} has invalid ownership metadata"
            ) from exc
        if (
            record.get("instance_id") != instance_id
            or record.get("pid") != process.pid
            or (record.get("start_ticks") is not None and record.get("start_ticks") != self._process_start_time(process.pid))
        ):
            raise RuntimeError(
                f"Active emulator process identity does not match ownership for {instance_id}"
            )

    def is_process_running(self, instance_id: str) -> bool:
        """Report only guests whose process is positively owned by this profile."""
        process = self._processes.get(instance_id)
        if process is not None and process.poll() is None:
            self._assert_local_process_owned(instance_id, process)
            return True

        avd_name = self.avd_for_instance(instance_id)
        if instance_id in self._ownership_fds:
            handle = self._ownership_fds[instance_id]
            matches = self._matching_pids(avd_name)
            if len(matches) > 1:
                raise RuntimeError(
                    f"AVD {avd_name} has multiple matching emulator processes; "
                    "ownership is ambiguous and requires operator review"
                )
            if not matches:
                self._release_avd_claim(instance_id, avd_name)
                return False
            handle.seek(0)
            try:
                record = json.loads(handle.read() or "{}")
            except json.JSONDecodeError as exc:
                raise RuntimeError(f"AVD {avd_name} ownership metadata is invalid") from exc
            if (
                record.get("instance_id") != instance_id
                or record.get("pid") != matches[0]
                or (
                    record.get("start_ticks") is not None
                    and record.get("start_ticks") != self._process_start_time(matches[0])
                )
            ):
                raise RuntimeError(
                    f"AVD {avd_name} process identity is not owned by {instance_id}"
                )
            return True

        _, pid = self._claim_avd(instance_id, avd_name)
        if pid is None:
            self._release_avd_claim(instance_id, avd_name)
            return False
        return True

    def stop(self, instance_id: str) -> None:
        avd_name = self.avd_for_instance(instance_id)
        process = self._processes.get(instance_id)
        if process is not None:
            if process.poll() is None:
                try:
                    self._assert_local_process_owned(instance_id, process)
                except RuntimeError as exc:
                    raise RuntimeError(
                        f"Refusing to stop unverified emulator for {instance_id}: {exc}"
                    ) from exc
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            self._processes.pop(instance_id, None)
        else:
            # Reuse a claim already held by this adapter after same-profile
            # reattachment. A second open/flock of the same lock file can
            # conflict with the first file description even in this process.
            # Otherwise acquire the persistent claim before touching a process
            # left by a previous agent.
            if instance_id not in self._ownership_fds:
                _, owned_pid = self._claim_avd(instance_id, avd_name)
            else:
                handle = self._ownership_fds[instance_id]
                handle.seek(0)
                try:
                    record = json.loads(handle.read() or "{}")
                except json.JSONDecodeError as exc:
                    raise RuntimeError(
                        f"AVD {avd_name} ownership metadata is invalid; refusing shutdown"
                    ) from exc
                matches = self._matching_pids(avd_name)
                if len(matches) > 1:
                    raise RuntimeError(
                        f"AVD {avd_name} has multiple matching emulator processes; "
                        "ownership is ambiguous and requires operator review"
                    )
                owned_pid = record.get("pid")
                if (
                    record.get("instance_id") != instance_id
                    or not isinstance(owned_pid, int)
                    or matches != [owned_pid]
                    or (
                        record.get("start_ticks") is not None
                        and record.get("start_ticks") != self._process_start_time(owned_pid)
                    )
                ):
                    raise RuntimeError(
                        f"AVD {avd_name} process does not match the persistent owner; "
                        "refusing shutdown"
                    )
            for pid in ([owned_pid] if owned_pid is not None else []):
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
                    # Never release the AVD lock until process disappearance is
                    # confirmed. A failed SIGKILL or inaccessible /proc must
                    # leave the profile quarantined behind its ownership claim.
                    kill_deadline = time.monotonic() + 5
                    while time.monotonic() < kill_deadline and (self.proc_root / str(pid)).exists():
                        time.sleep(0.1)
                    if (self.proc_root / str(pid)).exists():
                        raise RuntimeError(
                            f"Emulator process {pid} did not exit; AVD ownership remains reserved"
                        )
        self._release_console_port(instance_id)
        self._release_avd_claim(instance_id, avd_name)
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
        return result.returncode == 0 and result.stdout.strip() == "1"

    def health_status(self, instance_id: str) -> str:
        """Classify process, ADB transport, and Android boot health separately."""
        if not self.is_process_running(instance_id):
            return "process_absent"
        if not self.adb_path or not Path(self.adb_path).is_file():
            return "adb_unavailable"
        if self.serial_for_instance is not None:
            serial = self.serial_for_instance(instance_id)
        elif self.port_for_instance is not None:
            serial = f"emulator-{self.port_for_instance(instance_id)}"
        else:
            return "adb_unavailable"
        if not serial or not serial.startswith("emulator-"):
            return "adb_unavailable"
        try:
            result = subprocess.run(
                [self.adb_path, "-s", serial, "shell", "getprop", "sys.boot_completed"],
                capture_output=True, text=True, timeout=5, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return "adb_unresponsive"
        if result.returncode != 0:
            return "adb_unresponsive"
        if result.stdout.strip() != "1":
            return "android_not_booted"
        return "healthy"

    def is_healthy(self, instance_id: str) -> bool:
        """Compatibility boolean wrapper around the detailed runtime health check."""
        return self.health_status(instance_id) == "healthy"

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
                if result.returncode == 0 and result.stdout.strip() == "1":
                    return True
            except (OSError, subprocess.SubprocessError):
                pass
            time.sleep(min(poll_interval, max(0, deadline - time.monotonic())))
        return False
