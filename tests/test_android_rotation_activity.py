from datetime import datetime, timezone, timedelta
from app.android_character_selection import CharacterSelection
from app.android_character_rotation import CharacterRotation
from app.android_character_activity import CharacterActivity
from app.android_rotation_deadline import RotationDeadline


def test_daily_coverage_before_priority():
    now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
    selection = CharacterSelection(priority_ids=("a",))
    assert CharacterRotation().order(selection, ["a", "b", "c"],
        {"a": now, "c": now - timedelta(days=1)}, now) == ("b", "c", "a")


def test_activity_survives_restart_and_is_account_scoped(tmp_path):
    path = tmp_path / "activity.sqlite3"
    now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
    ledger = CharacterActivity(path)
    ledger.record_verified("account-a", "nest", "training", now)
    ledger = CharacterActivity(path)
    assert ledger.completed("account-a", "nest", now) == {"training"}
    assert not ledger.completed("account-b", "nest", now)
    ledger.record_verified("account-a", "nest", "collection", now)
    assert ledger.completed("account-a", "nest", now) == {"training", "collection"}
    assert not ledger.completed("account-a", "nest", now + timedelta(days=1))


def test_rotation_deadline():
    deadline = RotationDeadline(100, 15)
    assert deadline.remaining(100) == 900
    assert deadline.decision(990, False, 20) == "rotate"
    assert deadline.decision(1000, True) == "finish_or_safely_abort_action"
    assert deadline.decision(1000, False) == "rotate"
    assert deadline.decision(101, False, 20) == "continue"
