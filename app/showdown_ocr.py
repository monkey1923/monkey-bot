"""Opt-in OCR helpers for captured Android screenshots.

OCR output is evidence for review, not authoritative game state. The parser
never clicks, accepts quests, or marks offers available on its own.
"""
from __future__ import annotations

import hashlib
import io
import re

from PIL import Image, UnidentifiedImageError
import pytesseract

from .screen_observation import MAX_SCREENSHOT_BYTES, observe_screenshot


POINTS_RE = re.compile(r"(?<![\\d,])([1-9]\\d{0,5})(?![\\d,])")


class QuestOCRUnavailable(RuntimeError):
    """OCR engine or image support is unavailable."""


def read_quest_board(image_bytes: bytes) -> dict:
    """Extract OCR text and conservative point-bearing line candidates."""
    observation = observe_screenshot(image_bytes)
    try:
        with Image.open(io.BytesIO(image_bytes)) as source:
            image = source.convert("RGB")
            image.thumbnail((2400, 2400))
            text = pytesseract.image_to_string(image, config="--psm 6")
    except (UnidentifiedImageError, OSError, pytesseract.TesseractNotFoundError) as exc:
        raise QuestOCRUnavailable(
            "OCR could not run. Install the Tesseract system executable and Python dependencies."
        ) from exc

    candidates = []
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = " ".join(raw_line.split())
        if not line:
            continue
        values = [int(value.replace(",", "")) for value in POINTS_RE.findall(line)]
        if not values:
            continue
        candidates.append({
            "line_number": line_number,
            "text": line[:240],
            "point_candidates": values,
            "review_required": True,
        })

    return {
        "source": "android_screenshot_ocr",
        "screenshot_sha256": observation.sha256,
        "captured_at": observation.captured_at,
        "width": observation.width,
        "height": observation.height,
        "raw_text": text[:12000],
        "quest_line_candidates": candidates[:100],
        "automatic_offer_creation": False,
        "warning": "OCR is fallible. Confirm quest names, point values, and availability before submitting a board snapshot.",
    }
