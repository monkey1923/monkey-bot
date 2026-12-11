import pytest
from app.avd_registry import AvdRegistry


def test_release_quarantines_profile_across_restart(tmp_path):
    db = tmp_path / "registry.sqlite3"
    registry = AvdRegistry(db)
    assert registry.assign("account-a", ["guest-a"]) == "guest-a"
    assert registry.release("account-a")
    registry = AvdRegistry(db)
    with pytest.raises(RuntimeError, match="retired"):
        registry.assign("account-b", ["guest-a"], preferred_avd="guest-a")
    assert registry.assign("account-b", ["guest-a", "guest-b"]) == "guest-b"


def test_assignment_survives_registry_restart(tmp_path):
    db = tmp_path / "registry.sqlite3"
    AvdRegistry(db).assign("account-a", ["guest-a"])
    assert AvdRegistry(db).assign("account-a", ["guest-b", "guest-a"]) == "guest-a"


def test_unknown_release_does_not_quarantine(tmp_path):
    registry = AvdRegistry(tmp_path / "registry.sqlite3")
    assert not registry.release("unknown")
    assert registry.assign("account-b", ["guest-a"]) == "guest-a"
