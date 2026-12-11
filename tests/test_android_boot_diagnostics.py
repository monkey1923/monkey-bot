from subprocess import CompletedProcess
from unittest.mock import Mock, patch

from app.android_emulator_adapter import AndroidEmulatorAdapter


def adapter(tmp_path):
    adb = tmp_path / "adb"
    adb.touch()
    return AndroidEmulatorAdapter(
        lambda _: "MonkeyBotLite", adb_path=adb,
        proc_root=tmp_path, avd_home=tmp_path,
        serial_for_instance=lambda _: "emulator-5554",
    )


def test_qemu_recovery_matches_exact_avd(tmp_path):
    runtime = adapter(tmp_path)
    for pid, name in [(101, "MonkeyBotLite"), (102, "MonkeyBotLite2")]:
        proc = tmp_path / str(pid)
        proc.mkdir()
        (proc / "cmdline").write_bytes(
            b"/sdk/qemu-system-x86_64\0-avd\0" + name.encode() + b"\0"
        )
    assert runtime._matching_pids("MonkeyBotLite") == [101]


def test_boot_property_without_package_service_is_not_ready(tmp_path):
    runtime = adapter(tmp_path)
    with patch("app.android_emulator_adapter.subprocess.run", side_effect=[
        CompletedProcess([], 0, "1\n", ""),
        CompletedProcess([], 0, "Service package: not found\n", ""),
    ]):
        assert not runtime.is_booted("one")


def test_boot_and_package_service_ready(tmp_path):
    runtime = adapter(tmp_path)
    with patch("app.android_emulator_adapter.subprocess.run", side_effect=[
        CompletedProcess([], 0, "1\n", ""),
        CompletedProcess([], 0, "Service package: found\n", ""),
    ]):
        assert runtime.is_booted("one")


def test_start_retains_diagnostics(tmp_path):
    runtime = adapter(tmp_path)
    runtime.check = Mock(return_value={"available": True, "avds": ["MonkeyBotLite"]})
    def launch(*args, **kwargs):
        kwargs["stdout"].write(b"startup diagnostic")
        return Mock()
    with patch("app.android_emulator_adapter.subprocess.Popen", side_effect=launch):
        runtime.start("one")
    assert (runtime.log_home / "MonkeyBotLite.log").read_bytes() == b"startup diagnostic"
