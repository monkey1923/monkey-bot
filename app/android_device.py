"""Safe, per-profile ADB input and screenshot primitives."""
from __future__ import annotations

import re
import hashlib
import hmac
import shutil
import subprocess
from pathlib import Path
from typing import Callable

class AndroidDeviceController:
    """Low-level ADB control addressed by each profile's configured serial."""
    _KEYCODE = re.compile(r"(?:KEYCODE_[A-Z0-9_]+|[0-9]{1,3})\Z")

    def __init__(self, serial_for_instance: Callable[[str], str], adb_path: str | Path | None = None, command_timeout: float = 15) -> None:
        if command_timeout <= 0: raise ValueError("command_timeout must be positive")
        self.serial_for_instance = serial_for_instance
        self.adb_path = str(adb_path or shutil.which("adb") or "")
        self.command_timeout = command_timeout

    def _run(self, instance_id: str, *args: str, binary: bool = False, timeout: float | None = None) -> str | bytes:
        if not instance_id or not instance_id.strip(): raise ValueError("instance_id is required")
        if not self.adb_path or not Path(self.adb_path).is_file(): raise RuntimeError("ADB executable is unavailable")
        serial = self.serial_for_instance(instance_id)
        if not serial or not re.fullmatch(r"emulator-[0-9]+", serial): raise ValueError("A valid emulator serial is not configured for this instance")
        result = subprocess.run([self.adb_path, "-s", serial, *args], capture_output=True, text=not binary, timeout=timeout if timeout is not None else self.command_timeout, check=False)
        if result.returncode != 0:
            detail = result.stderr.strip() if not binary else "binary ADB command failed"
            raise RuntimeError(f"ADB command failed ({result.returncode}): {detail[:240]}")
        return result.stdout

    @staticmethod
    def _coordinate(value: int, label: str) -> str:
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100000: raise ValueError(f"{label} must be an integer from 0 to 100000")
        return str(value)

    def tap(self, instance_id: str, x: int, y: int) -> None:
        self._run(instance_id, "shell", "input", "tap", self._coordinate(x, "x"), self._coordinate(y, "y"))

    def swipe(self, instance_id: str, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> None:
        if isinstance(duration_ms, bool) or not isinstance(duration_ms, int) or not 1 <= duration_ms <= 60000: raise ValueError("duration_ms must be an integer from 1 to 60000")
        coords = [self._coordinate(v, n) for v, n in ((x1,"x1"),(y1,"y1"),(x2,"x2"),(y2,"y2"))]
        self._run(instance_id, "shell", "input", "swipe", *coords, str(duration_ms))

    def keyevent(self, instance_id: str, key: str | int) -> None:
        value = str(key)
        if not self._KEYCODE.fullmatch(value): raise ValueError("key must be a numeric Android keycode or KEYCODE_* name")
        self._run(instance_id, "shell", "input", "keyevent", value)

    def text(self, instance_id: str, value: str) -> None:
        if not isinstance(value, str) or not value or len(value) > 500: raise ValueError("text must contain 1 to 500 characters")
        escaped = value.replace("%", r"\%").replace(" ", "%s")
        for char in ("\\", chr(34), chr(39), "&", "|", ";", "<", ">", "(", ")", "$", chr(96)): escaped = escaped.replace(char, "\\" + char)
        self._run(instance_id, "shell", "input", "text", escaped)

    def screenshot(self, instance_id: str) -> bytes:
        data = self._run(instance_id, "exec-out", "screencap", "-p", binary=True)
        if not isinstance(data, bytes) or not data.startswith(bytes([137,80,78,71,13,10,26,10])): raise RuntimeError("ADB did not return a valid PNG screenshot")
        return data

    def install_ant_legion(self, instance_id: str, apk_path: str | Path,
                           expected_sha256: str) -> None:
        """Install an operator-supplied, independently verified standalone APK."""
        apk = Path(apk_path).expanduser().resolve(strict=True)
        if not apk.is_file() or apk.suffix.lower() != ".apk":
            raise ValueError("A standalone APK file is required")
        if not re.fullmatch(r"[a-fA-F0-9]{64}", expected_sha256):
            raise ValueError("A trusted SHA-256 digest is required")
        with apk.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        if not hmac.compare_digest(digest, expected_sha256.lower()):
            raise ValueError("APK checksum mismatch")
        # No uninstall, data wipe, downgrade, or signature bypass.
        result = self._run(instance_id, "install", "-r", str(apk), timeout=180)
        if not isinstance(result, str) or "Success" not in result.splitlines():
            raise RuntimeError("APK installation was not confirmed")
        if not self.ant_legion_installed(instance_id):
            raise RuntimeError("Ant Legion package was not found after installation")

    def ant_legion_installed(self, instance_id: str) -> bool:
        result = self._run(instance_id, "shell", "pm", "path", "com.global.antgame")
        return isinstance(result, str) and any(
            line.startswith("package:") for line in result.splitlines()
        )

    def launch_ant_legion(self, instance_id: str) -> None:
        """Request launch of the installed game; foreground readiness is separate."""
        if not self.ant_legion_installed(instance_id):
            raise RuntimeError("Ant Legion is not installed")
        result = self._run(instance_id, "shell", "monkey", "-p",
                           "com.global.antgame", "-c",
                           "android.intent.category.LAUNCHER", "1")
        if not isinstance(result, str) or "Events injected: 1" not in result:
            raise RuntimeError("Game launch request was not confirmed")

    def ant_legion_in_foreground(self, instance_id: str) -> bool:
        """Conservatively check the resumed activity, not merely a running process."""
        result = self._run(instance_id, "shell", "dumpsys", "activity", "activities")
        if not isinstance(result, str):
            return False
        resumed = [line for line in result.splitlines()
                   if re.search(r"\b(?:mResumedActivity|topResumedActivity)\s*[:=]", line)]
        return bool(resumed) and all(
            re.search(r"\bcom\.global\.antgame/", line) is not None
            for line in resumed
        )

    def ant_legion_process_running(self, instance_id: str) -> bool:
        """Check the main game process; absence alone does not prove a crash."""
        result = self._run(instance_id, "shell", "ps", "-A")
        if not isinstance(result, str) or not result.strip():
            raise RuntimeError("Android process listing unavailable")
        lines = result.splitlines()
        if not lines or "PID" not in lines[0].split():
            raise RuntimeError("Unrecognized Android process listing")
        return any(line.split()[-1:] == ["com.global.antgame"]
                   for line in lines[1:])

    def recover_ant_legion(self, instance_id: str) -> str:
        """Request recovery only if the game process is absent; never wipe data."""
        if not self.ant_legion_installed(instance_id):
            return "game_missing"
        if self.ant_legion_process_running(instance_id):
            return "process_running"
        self.launch_ant_legion(instance_id)
        return "recovery_requested"

    def health_status(self, instance_id: str) -> dict[str, str]:
        """Read-only health probe; never restart or mutate a guest."""
        try:
            state = self._run(instance_id, "get-state")
            if not isinstance(state, str) or state.strip() != "device":
                return {"state": "adb_unavailable"}
            boot = self._run(instance_id, "shell", "getprop", "sys.boot_completed")
            if not isinstance(boot, str) or boot.strip() != "1":
                return {"state": "android_booting"}
            service = self._run(instance_id, "shell", "service", "check", "package")
            if not isinstance(service, str) or service.strip() != "Service package: found":
                return {"state": "android_services_unready"}
            if not self.ant_legion_installed(instance_id):
                return {"state": "game_missing"}
            if not self.ant_legion_process_running(instance_id):
                return {"state": "game_stopped"}
            if not self.ant_legion_in_foreground(instance_id):
                return {"state": "game_background"}
            return {"state": "game_foreground"}
        except subprocess.TimeoutExpired:
            return {"state": "probe_timeout"}
        except (RuntimeError, OSError, ValueError) as exc:
            return {"state": "probe_failed", "error": type(exc).__name__}
