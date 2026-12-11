import hashlib
from unittest.mock import Mock

import pytest

from app.android_device import AndroidDeviceController
from app.android_session import AndroidAutomationSession


def test_checksum_mismatch_never_installs(tmp_path):
    apk = tmp_path / "game.apk"
    apk.write_bytes(b"test fixture")
    device = AndroidDeviceController(lambda _: "emulator-5554")
    device._run = Mock()
    with pytest.raises(ValueError, match="checksum mismatch"):
        device.install_ant_legion("one", apk, "0" * 64)
    device._run.assert_not_called()


def test_install_verifies_package(tmp_path):
    apk = tmp_path / "game.apk"
    apk.write_bytes(b"test fixture")
    device = AndroidDeviceController(lambda _: "emulator-5554")
    device._run = Mock(side_effect=["Success\n", "package:/data/app/game/base.apk\n"])
    device.install_ant_legion("one", apk, hashlib.sha256(apk.read_bytes()).hexdigest())
    device._run.assert_any_call("one", "install", "-r", str(apk), timeout=180)


def test_launch_requires_installed_package():
    device = AndroidDeviceController(lambda _: "emulator-5554")
    device.ant_legion_installed = Mock(return_value=False)
    device._run = Mock()
    with pytest.raises(RuntimeError, match="not installed"):
        device.launch_ant_legion("one")
    device._run.assert_not_called()


@pytest.mark.parametrize("activity,expected", [
    ("mResumedActivity: ActivityRecord{abc com.global.antgame/.Main}", True),
    ("mResumedActivity: ActivityRecord{abc com.android.settings/.Main}", False),
    ("com.global.antgame is running", False),
])
def test_foreground(activity, expected):
    device = AndroidDeviceController(lambda _: "emulator-5554")
    device._run = Mock(return_value=activity)
    assert device.ant_legion_in_foreground("one") is expected


def test_inactive_session_rejects_game_operations():
    device = Mock()
    session = AndroidAutomationSession(device, lambda _: False)
    with pytest.raises(RuntimeError, match="active lease"):
        session.install_ant_legion("one", "game.apk", "0" * 64)
    with pytest.raises(RuntimeError, match="active lease"):
        session.launch_ant_legion("one")
    with pytest.raises(RuntimeError, match="active lease"):
        session.ant_legion_ready("one")
    assert not device.mock_calls
