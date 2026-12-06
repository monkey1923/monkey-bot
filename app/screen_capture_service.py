"""Bounded, lease-guarded screen capture service for the Monkey Bot UI.

The service deliberately exposes screenshots only; input controls remain behind
AndroidAutomationSession and are not reachable through this read-only interface.
"""
from __future__ import annotations

from dataclasses import dataclass
from threading import Lock
from time import monotonic
from typing import Callable

from .android_session import AndroidAutomationSession, ScreenCapture


@dataclass(frozen=True)
class CapturePolicy:
    min_interval_seconds: float = 1.0
    max_png_bytes: int = 12 * 1024 * 1024
    max_dimension: int = 8192

    def __post_init__(self) -> None:
        if self.min_interval_seconds < 0:
            raise ValueError("min_interval_seconds cannot be negative")
        if self.max_png_bytes < 1024:
            raise ValueError("max_png_bytes must be at least 1024")
        if self.max_dimension < 1:
            raise ValueError("max_dimension must be positive")


class ScreenCaptureService:
    """Read-only screenshot facade with per-instance rate and size limits."""

    def __init__(
        self,
        session: AndroidAutomationSession,
        policy: CapturePolicy | None = None,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.session = session
        self.policy = policy or CapturePolicy()
        self.clock = clock
        self._last_capture: dict[str, float] = {}
        self._lock = Lock()

    def capture(self, instance_id: str) -> ScreenCapture:
        # The session validates the active lease before invoking ADB.
        with self._lock:
            current = self.clock()
            previous = self._last_capture.get(instance_id)
            if previous is not None and current - previous < self.policy.min_interval_seconds:
                raise RuntimeError("Screenshot rate limit exceeded")
            result = self.session.capture(instance_id)
            if len(result.png) > self.policy.max_png_bytes:
                raise RuntimeError("Screenshot exceeds configured size limit")
            if max(result.width, result.height) > self.policy.max_dimension:
                raise RuntimeError("Screenshot dimensions exceed configured limit")
            self._last_capture[instance_id] = current
            return result

    def forget(self, instance_id: str) -> None:
        """Clear rate-limit state after a guest is released."""
        with self._lock:
            self._last_capture.pop(instance_id, None)
