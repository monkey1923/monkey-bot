"""Ant Legion screen rules derived from the user's supplied gameplay captures.

These are text anchors only. Coordinates and tap targets are intentionally not
inferred from screenshots; those require calibrated emulator captures.
"""
from __future__ import annotations

from .screen_observer import RuleScreenRecognizer, ScreenRule


def build_ant_legion_recognizer(*, minimum_confidence: float = 1.0) -> RuleScreenRecognizer:
    """Build conservative classifiers for the confirmed base, Bag, and Alliance views."""
    return RuleScreenRecognizer(
        rules=(
            ScreenRule(
                "bag.resource_speed", all_terms=("Bag",),
                any_terms=("Resource", "Speed"), priority=100,
            ),
            ScreenRule(
                "bag.war", all_terms=("Bag", "War"), priority=100,
            ),
            ScreenRule(
                "bag.treasure", all_terms=("Bag", "Treasure"), priority=100,
            ),
            ScreenRule(
                "bag.misc", all_terms=("Bag", "Misc"), priority=100,
            ),
            ScreenRule(
                "bag.recently_obtained", all_terms=("Bag",),
                any_terms=("Recently Obtained",), priority=100,
            ),
            ScreenRule(
                "bag", all_terms=("Bag",), any_terms=("Use", "Owned"), priority=50,
            ),
            ScreenRule(
                "alliance", all_terms=("Alliance",),
                any_terms=("Alliance Territory", "Alliance Tech", "Alliance Member"),
                priority=80,
            ),
            ScreenRule(
                "nest.home", any_terms=("Queen", "Adventure", "Research", "Build"),
                priority=10,
            ),
        ),
        minimum_confidence=minimum_confidence,
    )
