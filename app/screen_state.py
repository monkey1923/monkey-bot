"""Conservative text-evidence screen-state recognition.

This layer consumes OCR/accessibility text supplied by a future screen reader.
It does not perform OCR, infer layouts from pixels, or ship guessed game
signatures. With no configured signatures, every capture remains unknown.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Iterable


def _normalize(value: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", value.casefold()).split())


@dataclass(frozen=True)
class ScreenSignature:
    """A screen label requiring one match from every evidence group."""

    state: str
    required_groups: tuple[tuple[str, ...], ...]
    forbidden_phrases: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.state.strip():
            raise ValueError("screen state name cannot be blank")
        if not self.required_groups or any(not group for group in self.required_groups):
            raise ValueError("each screen signature needs non-empty evidence groups")
        if any(not _normalize(phrase) for group in self.required_groups for phrase in group):
            raise ValueError("screen evidence phrases cannot be blank")
        if any(not _normalize(phrase) for phrase in self.forbidden_phrases):
            raise ValueError("forbidden screen phrases cannot be blank")


def load_screen_signatures(raw: str | None) -> tuple[ScreenSignature, ...]:
    """Parse operator-supplied JSON signatures; never invent default labels."""
    if raw is None:
        return ()
    if len(raw) > 20_000:
        raise ValueError("screen signature configuration exceeds 20000 characters")
    if not raw.strip():
        return ()
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("screen signature configuration must be valid JSON") from exc
    if not isinstance(payload, list) or len(payload) > 50:
        raise ValueError("screen signature configuration must be a list of at most 50 entries")
    signatures = []
    for item in payload:
        if not isinstance(item, dict):
            raise ValueError("each screen signature must be an object")
        state = item.get("state")
        groups = item.get("required_groups")
        forbidden = item.get("forbidden_phrases", [])
        if not isinstance(state, str) or not isinstance(groups, list):
            raise ValueError("each signature needs a string state and required_groups list")
        if not isinstance(forbidden, list) or any(not isinstance(term, str) for term in forbidden):
            raise ValueError("forbidden_phrases must be a list of strings")
        if any(not isinstance(group, list) or any(not isinstance(term, str) for term in group)
               for group in groups):
            raise ValueError("each required evidence group must be a list of strings")
        signatures.append(ScreenSignature(
            state=state,
            required_groups=tuple(tuple(group) for group in groups),
            forbidden_phrases=tuple(forbidden),
        ))
    return tuple(signatures)


@dataclass(frozen=True)
class ScreenRecognition:
    state: str
    confidence: float
    matched_phrases: tuple[str, ...]
    reason: str


class ScreenStateRecognizer:
    """Classify OCR text only when configured evidence is unambiguous."""

    UNKNOWN = "unknown"

    def __init__(
        self,
        signatures: Iterable[ScreenSignature] = (),
        *,
        minimum_confidence: float = 1.0,
    ) -> None:
        if not 0.0 < minimum_confidence <= 1.0:
            raise ValueError("minimum_confidence must be greater than 0 and at most 1")
        self.minimum_confidence = minimum_confidence
        self.signatures = tuple(signatures)
        names = [signature.state for signature in self.signatures]
        if len(names) != len(set(names)):
            raise ValueError("screen signature state names must be unique")

    def recognize(self, text: str | None) -> ScreenRecognition:
        """Return unknown on missing, weak, forbidden, or ambiguous evidence."""
        normalized = _normalize(text or "")
        if not normalized:
            return ScreenRecognition(self.UNKNOWN, 0.0, (), "no screen text supplied")

        candidates: list[tuple[ScreenSignature, float, tuple[str, ...]]] = []
        for signature in self.signatures:
            if any(_normalize(term) in normalized for term in signature.forbidden_phrases):
                continue
            matched: list[str] = []
            for group in signature.required_groups:
                phrase = next(
                    (term for term in group if _normalize(term) in normalized),
                    None,
                )
                if phrase is not None:
                    matched.append(phrase)
            confidence = len(matched) / len(signature.required_groups)
            if confidence >= self.minimum_confidence:
                candidates.append((signature, confidence, tuple(matched)))

        if not candidates:
            return ScreenRecognition(
                self.UNKNOWN, 0.0, (), "no signature met the evidence threshold"
            )

        best_confidence = max(candidate[1] for candidate in candidates)
        best = [candidate for candidate in candidates if candidate[1] == best_confidence]
        if len(best) != 1:
            return ScreenRecognition(
                self.UNKNOWN, best_confidence, (), "ambiguous: multiple screen signatures matched"
            )

        signature, confidence, matched = best[0]
        return ScreenRecognition(signature.state, confidence, matched, "evidence matched")
