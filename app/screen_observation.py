"""Safe metadata extraction for provider-captured Android screenshots.

This module deliberately does not guess game state from pixels. It verifies
that a captured PNG is bounded and consistent with the active display before
higher-level vision/OCR or game actions are allowed to consume it.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import struct


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_SCREENSHOT_BYTES = 32 * 1024 * 1024
MAX_DIMENSION = 10000


class ScreenObservationError(ValueError):
    """Raised when a screenshot cannot be safely observed."""


@dataclass(frozen=True)
class ScreenObservation:
    width: int
    height: int
    sha256: str
    captured_at: str


def observe_screenshot(
    image: bytes,
    *,
    expected_metrics: dict[str, int] | None = None,
) -> ScreenObservation:
    """Validate PNG header/dimensions and return stable capture metadata."""
    if not isinstance(image, bytes) or len(image) < 24:
        raise ScreenObservationError("Screenshot is empty or truncated")
    if len(image) > MAX_SCREENSHOT_BYTES:
        raise ScreenObservationError("Screenshot exceeds the 32 MiB safety limit")
    if image[:8] != PNG_SIGNATURE or image[12:16] != b"IHDR":
        raise ScreenObservationError("Screenshot is not a PNG with an IHDR header")

    width, height = struct.unpack(">II", image[16:24])
    if not 1 <= width <= MAX_DIMENSION or not 1 <= height <= MAX_DIMENSION:
        raise ScreenObservationError("Screenshot dimensions are outside safe bounds")

    if expected_metrics is not None:
        expected_width = expected_metrics.get("width")
        expected_height = expected_metrics.get("height")
        if (expected_width, expected_height) != (width, height):
            raise ScreenObservationError(
                "Screenshot dimensions do not match the active Android display"
            )

    return ScreenObservation(
        width=width,
        height=height,
        sha256=hashlib.sha256(image).hexdigest(),
        captured_at=datetime.now(timezone.utc).isoformat(),
    )
