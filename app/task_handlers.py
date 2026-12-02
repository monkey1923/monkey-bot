"""Observation-only task handlers; no guessed coordinates or game actions.

These handlers establish the first real task path while remaining fail-closed.
They collect Android accessibility text, apply explicitly configured screen
signatures, and send every observation to operator review until a separately
verified daily workflow is implemented.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .screen_state import ScreenStateRecognizer
from .screen_observation import ScreenObservationError, observe_screenshot


class DailyObservationHandler:
    """Observe a daily-task session without claiming or performing gameplay."""

    def __init__(self, recognizer: ScreenStateRecognizer) -> None:
        self.recognizer = recognizer

    @staticmethod
    def _screenshot_evidence(provider: Any, external_id: str) -> dict[str, Any]:
        """Fingerprint a real screenshot when supported; never persist image bytes."""
        capture = getattr(provider, "screenshot", None)
        metrics_reader = getattr(provider, "display_metrics", None)
        if not callable(capture) or not callable(metrics_reader):
            return {"status": "unavailable"}
        try:
            observation = observe_screenshot(
                capture(external_id),
                expected_metrics=metrics_reader(external_id),
            )
        except (ScreenObservationError, Exception):
            # The accessibility observation remains useful, but a failed visual
            # capture must be visible to the operator rather than silently trusted.
            return {"status": "capture_failed"}
        return {
            "status": "captured",
            "width": observation.width,
            "height": observation.height,
            "sha256": observation.sha256,
            "captured_at": observation.captured_at,
        }

    def __call__(
        self,
        task: Mapping[str, Any],
        provider: Any,
        external_id: str,
    ) -> Mapping[str, Any]:
        reader = getattr(provider, "read_ui_text", None)
        if not callable(reader):
            return {
                "status": "needs_review",
                "reason": "Provider does not expose Android accessibility text",
            }

        screenshot_evidence = self._screenshot_evidence(provider, external_id)
        entries = reader(external_id)
        if not isinstance(entries, (list, tuple)):
            return {
                "status": "needs_review",
                "reason": "Provider returned an invalid accessibility observation",
            }

        # Only text labels are passed to the recognizer. Element bounds and
        # coordinates are deliberately not converted into taps here.
        labels: list[str] = []
        for entry in entries[:500]:
            if isinstance(entry, Mapping):
                value = entry.get("text")
                if isinstance(value, str) and value.strip():
                    labels.append(value.strip()[:500])
            elif isinstance(entry, str) and entry.strip():
                labels.append(entry.strip()[:500])

        recognition = self.recognizer.recognize("\n".join(labels))
        if recognition.state == ScreenStateRecognizer.UNKNOWN:
            return {
                "status": "needs_review",
                "reason": f"Daily task screen is not recognized: {recognition.reason}",
                "observation": {
                    "state": recognition.state,
                    "confidence": recognition.confidence,
                    "text_labels": labels[:80],
                    "screenshot": screenshot_evidence,
                },
            }

        # A recognized screen is not enough to infer that a daily action is
        # available or safe. Keep this observation-only handler non-mutating.
        return {
            "status": "needs_review",
            "reason": (
                f"Recognized screen '{recognition.state}', but no verified "
                "daily action workflow is configured"
            ),
            "observation": {
                "state": recognition.state,
                "confidence": recognition.confidence,
                "matched_phrases": list(recognition.matched_phrases),
                "text_labels": labels[:80],
                "screenshot": screenshot_evidence,
            },
        }


def build_observation_handlers(
    recognizer: ScreenStateRecognizer,
) -> dict[str, DailyObservationHandler]:
    """Return only the daily observation handler; upgrade/rally stay disabled."""
    return {"daily": DailyObservationHandler(recognizer)}
