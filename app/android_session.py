"""Per-instance Android session facade for higher-level game automation.

This layer only exposes controls for guests the host worker currently owns.
It deliberately contains no game-specific coordinates or quest logic.
"""
from __future__ import annotations

import struct
import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable
from pathlib import Path

from .android_device import AndroidDeviceController


@dataclass(frozen=True)
class ScreenCapture:
    instance_id: str
    captured_at: str
    width: int
    height: int
    png: bytes


class AndroidAutomationSession:
    """Guard ADB controls and screenshots behind the worker's active lease set."""

    def __init__(
        self,
        device: AndroidDeviceController,
        is_active: Callable[[str], bool],
    ) -> None:
        self.device = device
        self.is_active = is_active

    def _require_active(self, instance_id: str) -> None:
        if not instance_id or not instance_id.strip():
            raise ValueError("instance_id is required")
        if not self.is_active(instance_id):
            raise RuntimeError("Android guest is not an active lease owned by this host")

    def tap(self, instance_id: str, x: int, y: int) -> None:
        self._require_active(instance_id)
        self.device.tap(instance_id, x, y)

    def swipe(self, instance_id: str, x1: int, y1: int, x2: int, y2: int,
              duration_ms: int = 300) -> None:
        self._require_active(instance_id)
        self.device.swipe(instance_id, x1, y1, x2, y2, duration_ms)

    def keyevent(self, instance_id: str, key: str | int) -> None:
        self._require_active(instance_id)
        self.device.keyevent(instance_id, key)

    def text(self, instance_id: str, value: str) -> None:
        self._require_active(instance_id)
        self.device.text(instance_id, value)

    def capture(self, instance_id: str) -> ScreenCapture:
        self._require_active(instance_id)
        png = self.device.screenshot(instance_id)
        # PNG IHDR stores width and height as unsigned big-endian integers.
        if len(png) < 24 or png[12:16] != b"IHDR":
            raise RuntimeError("Screenshot is missing a valid PNG IHDR header")
        width, height = struct.unpack(">II", png[16:24])
        if width < 1 or height < 1:
            raise RuntimeError("Screenshot has invalid dimensions")
        return ScreenCapture(
            instance_id=instance_id,
            captured_at=datetime.now(timezone.utc).isoformat(),
            width=width,
            height=height,
            png=png,
        )

    def install_ant_legion(self, instance_id: str, apk_path: str | Path,
                           expected_sha256: str) -> None:
        self._require_active(instance_id)
        self.device.install_ant_legion(instance_id, apk_path, expected_sha256)

    def launch_ant_legion(self, instance_id: str) -> None:
        self._require_active(instance_id)
        self.device.launch_ant_legion(instance_id)

    def ant_legion_ready(self, instance_id: str) -> bool:
        """Check package presence and foreground activity, not gameplay readiness."""
        self._require_active(instance_id)
        return (self.device.ant_legion_installed(instance_id)
                and self.device.ant_legion_in_foreground(instance_id))

    def health_status(self, instance_id: str) -> dict[str, str]:
        self._require_active(instance_id)
        return self.device.health_status(instance_id)

    def recover_stopped_game(self, instance_id: str) -> dict[str, str]:
        """One recovery attempt; caller owns retry scheduling and cooldown."""
        self._require_active(instance_id)
        status = self.device.health_status(instance_id)
        if status.get("state") != "game_stopped":
            return status
        self._require_active(instance_id)
        return {"state": self.device.recover_ant_legion(instance_id)}

    def tap_normalized(self, instance_id: str, x: float, y: float,
                       expected_width: int, expected_height: int) -> None:
        """Map a browser tap relative to the displayed screenshot, excluding padding."""
        if not 0 <= x <= 1 or not 0 <= y <= 1:
            raise ValueError("Normalized coordinates must be between zero and one")
        capture = self.capture(instance_id)
        if (capture.width, capture.height) != (expected_width, expected_height):
            raise RuntimeError("Screen dimensions changed; refresh before sending input")
        self.tap(instance_id, round(x * (capture.width - 1)),
                 round(y * (capture.height - 1)))

    def swipe_normalized(self, instance_id: str, x1: float, y1: float,
                         x2: float, y2: float, expected_width: int,
                         expected_height: int, duration_ms: int = 300) -> None:
        """Translate a browser drag into guest coordinates, excluding padding."""
        if not all(0 <= v <= 1 for v in (x1, y1, x2, y2)):
            raise ValueError("Normalized coordinates must be between zero and one")
        capture = self.capture(instance_id)
        if (capture.width, capture.height) != (expected_width, expected_height):
            raise RuntimeError("Screen dimensions changed; refresh before sending input")
        self.swipe(instance_id,
                   round(x1 * (capture.width - 1)),
                   round(y1 * (capture.height - 1)),
                   round(x2 * (capture.width - 1)),
                   round(y2 * (capture.height - 1)), duration_ms)

    def capture_if_changed(self, instance_id: str,
                           previous_digest: str | None = None) -> tuple[str, ScreenCapture | None]:
        """Return a frame only when its PNG content differs from the client's last frame."""
        capture = self.capture(instance_id)
        digest = hashlib.sha256(capture.png).hexdigest()
        return digest, None if digest == previous_digest else capture
