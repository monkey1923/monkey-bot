"""Ant Legion screen rules grounded in the supplied gameplay captures.

Rules identify broad screen families only. They intentionally do not infer
coordinates, building levels, available tasks, or whether a button is safe.
"""
from .screen_observer import RuleScreenRecognizer, ScreenRule


def build_ant_legion_recognizer() -> RuleScreenRecognizer:
    """Return conservative rules for the observed nest and alliance screens."""
    return RuleScreenRecognizer(
        [
            ScreenRule(
                screen_id="ant_legion_alliance_overview",
                all_terms=("Alliance",),
                any_terms=("Alliance Territory", "Alliance War", "Alliance Tech"),
                none_terms=("Alliance Help",),
                priority=20,
            ),
            ScreenRule(
                screen_id="ant_legion_nest_home",
                all_terms=("Quests", "Bag", "Alliance", "More"),
                any_terms=("Build", "Research", "Queen"),
                priority=10,
            ),
        ],
        minimum_confidence=1.0,
    )
