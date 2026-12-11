import pytest
from app.android_character_guard import CharacterIdentity, CharacterObservation
from app.android_character_handoff import CharacterHandoff

TARGET = CharacterIdentity("account", "nest", 426)
HANDOFF = CharacterHandoff("guest", "session", TARGET)
OBS = CharacterObservation("guest", "session", TARGET, 100)


@pytest.mark.parametrize("pending,expected", [
    ("running", "wait_for_action_boundary"),
    ("outcome_unknown", "reconcile_previous_action"),
    ("verified_complete", "handoff_verified"),
    ("verified_not_applied", "handoff_verified"),
    ("none", "handoff_verified"),
])
def test_action_boundary(pending, expected):
    assert HANDOFF.decision(OBS, 100, pending) == expected


def test_wrong_character():
    wrong = CharacterObservation("guest", "session", CharacterIdentity("account", "other", 426), 100)
    assert HANDOFF.decision(wrong, 100) == "character_mismatch"


def test_wrong_session():
    assert HANDOFF.decision(CharacterObservation("guest", "old", TARGET, 100), 100) == "session_mismatch"


def test_stale_or_missing_observation():
    assert HANDOFF.decision(OBS, 111) == "character_observation_stale"
    assert HANDOFF.decision(None, 100) == "character_unverified"
