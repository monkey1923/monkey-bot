"""Offline OCR and rule-based screen classification primitives.

No Ant Legion coordinates or screen names are hard-coded here. Rules are
configured from real captures and can be injected by a future game profile.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass
from typing import Protocol, Sequence

from .android_session import AndroidAutomationSession


class OCRBackend(Protocol):
    def recognize(self, png: bytes) -> str: ...


class TesseractOCR:
    """Run a locally installed Tesseract binary without writing screenshots to disk."""

    def __init__(self, executable: str | None = None, timeout: float = 8.0) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self.executable = executable or shutil.which("tesseract") or ""
        self.timeout = timeout

    def recognize(self, png: bytes) -> str:
        if not self.executable:
            raise RuntimeError("Tesseract is not installed; configure an OCR backend")
        if not png.startswith(bytes([137, 80, 78, 71, 13, 10, 26, 10])):
            raise ValueError("OCR input must be a PNG image")
        try:
            result = subprocess.run(
                [self.executable, "stdin", "stdout", "--psm", "6"],
                input=png, capture_output=True, timeout=self.timeout, check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("OCR timed out") from exc
        except OSError as exc:
            raise RuntimeError("Could not execute Tesseract") from exc
        if result.returncode:
            detail = result.stderr.decode("utf-8", errors="replace")[:200]
            raise RuntimeError(f"Tesseract failed: {detail}")
        return result.stdout.decode("utf-8", errors="replace")


@dataclass(frozen=True)
class ScreenRule:
    screen_id: str
    all_terms: tuple[str, ...] = ()
    any_terms: tuple[str, ...] = ()
    none_terms: tuple[str, ...] = ()
    priority: int = 0

    def __post_init__(self) -> None:
        if not self.screen_id.strip():
            raise ValueError("screen_id is required")
        if not self.all_terms and not self.any_terms:
            raise ValueError("a screen rule needs at least one positive term")


@dataclass(frozen=True)
class ScreenMatch:
    screen_id: str
    confidence: float
    matched_terms: tuple[str, ...]


@dataclass(frozen=True)
class ScreenObservation:
    instance_id: str
    captured_at: str
    width: int
    height: int
    text: str
    match: ScreenMatch | None


class RuleScreenRecognizer:
    """Classify OCR text using explicit positive and exclusion terms."""

    def __init__(self, rules: Sequence[ScreenRule], minimum_confidence: float = 0.6):
        if not 0 < minimum_confidence <= 1:
            raise ValueError("minimum_confidence must be in (0, 1]")
        ids = [rule.screen_id for rule in rules]
        if len(ids) != len(set(ids)):
            raise ValueError("screen_id values must be unique")
        self.rules = tuple(sorted(rules, key=lambda rule: rule.priority, reverse=True))
        self.minimum_confidence = minimum_confidence

    @staticmethod
    def _contains(text: str, term: str) -> bool:
        return re.search(r"(?<![a-z0-9])" + re.escape(term.casefold())
                         + r"(?![a-z0-9])", text.casefold()) is not None

    def classify(self, text: str) -> ScreenMatch | None:
        for rule in self.rules:
            if any(self._contains(text, term) for term in rule.none_terms):
                continue
            if not all(self._contains(text, term) for term in rule.all_terms):
                continue
            if rule.any_terms and not any(self._contains(text, term) for term in rule.any_terms):
                continue
            matched_all = tuple(term for term in rule.all_terms if self._contains(text, term))
            matched_any = next((term for term in rule.any_terms
                                if self._contains(text, term)), None)
            matched = matched_all + ((matched_any,) if matched_any else ())
            required = len(rule.all_terms) + (1 if rule.any_terms else 0)
            confidence = len(matched) / required if required else 0.0
            if confidence >= self.minimum_confidence:
                return ScreenMatch(rule.screen_id, confidence, matched)
        return None


class AndroidScreenObserver:
    """Capture an owned guest, OCR it, and return a conservative screen match."""

    def __init__(self, session: AndroidAutomationSession, ocr: OCRBackend,
                 recognizer: RuleScreenRecognizer):
        self.session = session
        self.ocr = ocr
        self.recognizer = recognizer

    def observe(self, instance_id: str) -> ScreenObservation:
        capture = self.session.capture(instance_id)
        text = self.ocr.recognize(capture.png)
        return ScreenObservation(
            instance_id=capture.instance_id,
            captured_at=capture.captured_at,
            width=capture.width,
            height=capture.height,
            text=text,
            match=self.recognizer.classify(text),
        )
