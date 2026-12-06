"""Safe, per-profile ADB input and screenshot primitives."""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Callable

class AndroidDeviceController:
    """Low-level ADB control addressed by each profile's configured serial."""
    _KEYCODE = re.compile(r"(?:KEYCODE_[A-Z0-9_]+|[0-9]{1,3})\\Z")

    def __init__(self, serial_for_instance: Callable[[str], str], adb_path: str | Path | None = None, command_timeout: float = 15) -> None:
        if command_timeout <= 0: raise ValueError("command_timeout must be positive")
        self.serial_for_instance = serial_for_instance
        self.adb_path = str(adb_path or shutil.which("adb") or "")
        self.command_timeout = command_timeout

    def _run(self, instance_id: str, *args: str, binary: bool = False) -> str | bytes:
        if not instance_id or not instance_id.strip(): raise ValueError("instance_id is required")
        if not self.adb_path or not Path(self.adb_path).is_file(): raise RuntimeError("ADB executable is unavailable")
        serial = self.serial_for_instance(instance_id)
        if not serial or not re.fullmatch(r"emulator-[0-9]+", serial): raise ValueError("A valid emulator serial is not configured for this instance")
        result = subprocess.run([self.adb_path, "-s", serial, *args], capture_output=True, text=not binary, timeout=self.command_timeout, check=False)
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
