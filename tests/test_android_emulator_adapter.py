import signal
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from app.android_emulator_adapter import AndroidEmulatorAdapter


class AndroidEmulatorAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        root = Path(self.tempdir.name)
        self.binary = root / "emulator"
        self.binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.avd_home = root / "avd"
        self.avd_home.mkdir()
        self.adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            ownership_dir=Path(self.tempdir.name) / "ownership",
        )

    def test_process_start_time_parses_stat_with_parentheses_in_command_name(self):
        proc_root = Path(self.tempdir.name) / "proc-start-time"
        process_dir = proc_root / "4321"
        process_dir.mkdir(parents=True)
        fields = ["S"] + ["0"] * 18 + ["987654"]
        (process_dir / "stat").write_text("4321 (emulator (worker)) " + " ".join(fields), encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            proc_root=proc_root,
        )
        self.assertEqual(adapter._process_start_time(4321), 987654)

    def test_process_start_time_returns_none_for_exited_process(self):
        self.assertIsNone(self.adapter._process_start_time(999999))
    def test_health_probe_rejects_reused_pid_with_different_start_time(self):
        import json
        import fcntl

        proc_root = Path(self.tempdir.name) / "proc-pid-reuse"
        process_dir = proc_root / "4321"
        process_dir.mkdir(parents=True)
        (process_dir / "cmdline").write_bytes(
            b"/opt/android/emulator\0-avd\0Test_Device\0"
        )
        fields = ["S"] + ["0"] * 18 + ["200"]
        (process_dir / "stat").write_text("4321 (emulator) " + " ".join(fields), encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            proc_root=proc_root,
            ownership_dir=Path(self.tempdir.name) / "pid-reuse-locks",
        )
        adapter.ownership_dir.mkdir(parents=True, exist_ok=True)
        handle = adapter._ownership_path("Test_Device").open("w+", encoding="utf-8")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        handle.write(json.dumps({"instance_id": "nest-1", "pid": 4321, "start_ticks": 100}) + "\n")
        handle.flush()
        adapter._ownership_fds["nest-1"] = handle
        with self.assertRaisesRegex(RuntimeError, "process identity is not owned"):
            adapter.is_process_running("nest-1")
    def test_shutdown_refuses_reused_pid_with_different_start_time(self):
        import json
        import fcntl

        proc_root = Path(self.tempdir.name) / "proc-pid-reuse-stop"
        process_dir = proc_root / "4322"
        process_dir.mkdir(parents=True)
        (process_dir / "cmdline").write_bytes(
            b"/opt/android/emulator\0-avd\0Test_Device\0"
        )
        fields = ["S"] + ["0"] * 18 + ["200"]
        (process_dir / "stat").write_text("4322 (emulator) " + " ".join(fields), encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            proc_root=proc_root,
            ownership_dir=Path(self.tempdir.name) / "pid-reuse-stop-locks",
        )
        adapter.ownership_dir.mkdir(parents=True, exist_ok=True)
        handle = adapter._ownership_path("Test_Device").open("w+", encoding="utf-8")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        handle.write(json.dumps({"instance_id": "nest-1", "pid": 4322, "start_ticks": 100}) + "\n")
        handle.flush()
        adapter._ownership_fds["nest-1"] = handle
        with patch("app.android_emulator_adapter.os.kill") as kill:
            with self.assertRaisesRegex(RuntimeError, "persistent owner"):
                adapter.stop("nest-1")
        kill.assert_not_called()
    @patch("app.android_emulator_adapter.subprocess.run")
    def test_check_lists_configured_avds(self, run):
        run.return_value = MagicMock(stdout="Test_Device\n", returncode=0)
        result = self.adapter.check()
        self.assertTrue(result["available"])
        self.assertEqual(result["avds"], ["Test_Device"])

    @patch("app.android_emulator_adapter.subprocess.Popen")
    @patch("app.android_emulator_adapter.subprocess.run")
    def test_start_uses_argument_list_and_existing_avd(self, run, popen):
        run.return_value = MagicMock(stdout="Test_Device\n", returncode=0)
        process = MagicMock()
        process.poll.return_value = None
        process.pid = 1234
        popen.return_value = process

        self.adapter.start("nest-1")

        command = popen.call_args.args[0]
        self.assertEqual(command[:3], [str(self.binary), "-avd", "Test_Device"])
        self.assertTrue(self.adapter.is_process_running("nest-1"))


    @patch("app.android_emulator_adapter.subprocess.Popen")
    @patch("app.android_emulator_adapter.subprocess.run")
    def test_start_releases_claim_if_metadata_fails_and_process_stops(self, run, popen):
        run.return_value = MagicMock(stdout="Test_Device\n", returncode=0)
        process = MagicMock()
        process.pid = 1234
        process.poll.side_effect = [None, 0]
        process.wait.return_value = 0
        popen.return_value = process

        with patch.object(self.adapter, "_record_avd_pid", side_effect=OSError("disk error")):
            with self.assertRaisesRegex(OSError, "disk error"):
                self.adapter.start("nest-1")

        process.terminate.assert_called_once()
        self.assertNotIn("nest-1", self.adapter._ownership_fds)

    @patch("app.android_emulator_adapter.subprocess.Popen")
    @patch("app.android_emulator_adapter.subprocess.run")
    def test_start_keeps_claim_if_metadata_fails_and_process_may_survive(self, run, popen):
        run.return_value = MagicMock(stdout="Test_Device\n", returncode=0)
        process = MagicMock()
        process.pid = 1234
        process.poll.side_effect = [None, None, None]
        process.wait.side_effect = TimeoutError("still running")
        popen.return_value = process

        with patch.object(self.adapter, "_record_avd_pid", side_effect=OSError("disk error")):
            with self.assertRaisesRegex(RuntimeError, "ownership remains reserved"):
                self.adapter.start("nest-1")

        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        self.assertIn("nest-1", self.adapter._ownership_fds)

    @patch("app.android_emulator_adapter.subprocess.Popen")
    @patch("app.android_emulator_adapter.subprocess.run")
    def test_start_uses_reserved_console_port(self, run, popen):
        run.return_value = MagicMock(stdout="Test_Device\n", returncode=0)
        process = MagicMock()
        process.poll.return_value = None
        process.pid = 1234
        popen.return_value = process
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            port_for_instance=lambda instance_id: 5570,
        )
        adapter.start("nest-1")
        command = popen.call_args.args[0]
        self.assertIn(["-port", "5570"][0], command)
        self.assertEqual(command[command.index("-port") + 1], "5570")

    def test_console_port_claim_rejects_emulator_with_implicit_port(self):
        proc_root = Path(self.tempdir.name) / "proc-implicit-port"
        process_dir = proc_root / "4322"
        process_dir.mkdir(parents=True)
        (process_dir / "cmdline").write_bytes(
            b"/opt/android/emulator\0-avd\0Other_Device\0"
        )
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            proc_root=proc_root,
            ownership_dir=Path(self.tempdir.name) / "implicit-port-locks",
        )
        with self.assertRaisesRegex(RuntimeError, "no explicit console port"):
            adapter._claim_console_port("nest-1", 5592)
        self.assertNotIn("nest-1", adapter._port_fds)
    def test_console_port_claim_rejects_unmanaged_emulator_using_port(self):
        proc_root = Path(self.tempdir.name) / "proc-unmanaged-port"
        process_dir = proc_root / "4321"
        process_dir.mkdir(parents=True)
        (process_dir / "cmdline").write_bytes(
            b"/opt/android/emulator\0-avd\0Other_Device" + b"\0-port\0" + b"5590\0"
        )
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            proc_root=proc_root,
            ownership_dir=Path(self.tempdir.name) / "unmanaged-port-locks",
        )
        with self.assertRaisesRegex(RuntimeError, "already used by another or unverified profile"):
            adapter._claim_console_port("nest-1", 5590)
        self.assertNotIn("nest-1", adapter._port_fds)

    def test_console_port_claim_rejects_reused_pid_with_different_start_time(self):
        import json
        import fcntl

        ownership = Path(self.tempdir.name) / "port-pid-reuse"
        ownership.mkdir()
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            ownership_dir=ownership,
            proc_root=Path(self.tempdir.name) / "proc-port-reuse",
        )
        port = 5570
        adapter._port_ownership_path(port).write_text(json.dumps({
            "instance_id": "nest-1", "pid": 4321, "port": port, "start_ticks": 100
        }) + "\n", encoding="utf-8")
        with (
            patch.object(adapter, "_matching_port_pids", return_value=[4321]),
            patch.object(adapter, "_process_start_time", return_value=200),
        ):
            with self.assertRaisesRegex(RuntimeError, "another or unverified profile"):
                adapter._claim_console_port("nest-1", port)
        self.assertNotIn("nest-1", adapter._port_fds)
    def test_console_port_claim_rejects_live_process_without_recorded_start_time(self):
        import json

        ownership = Path(self.tempdir.name) / "port-missing-start-time"
        ownership.mkdir()
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            ownership_dir=ownership,
            proc_root=Path(self.tempdir.name) / "proc-port-missing-start-time",
        )
        port = 5572
        adapter._port_ownership_path(port).write_text(json.dumps({
            "instance_id": "nest-1", "pid": 4321, "port": port
        }) + "\n", encoding="utf-8")
        with (
            patch.object(adapter, "_matching_port_pids", return_value=[4321]),
            patch.object(adapter, "_process_start_time", return_value=200),
        ):
            with self.assertRaisesRegex(RuntimeError, "another or unverified profile"):
                adapter._claim_console_port("nest-1", port)
        self.assertNotIn("nest-1", adapter._port_fds)

    @patch("app.android_emulator_adapter.subprocess.Popen")
    @patch("app.android_emulator_adapter.subprocess.run")
    def test_console_port_lock_blocks_second_adapter_process(self, run, popen):
        run.return_value = MagicMock(stdout="Test_Device\nOther_Device\n", returncode=0)
        first_process = MagicMock()
        first_process.poll.return_value = None
        first_process.pid = 1234
        popen.return_value = first_process
        shared_dir = Path(self.tempdir.name) / "shared-port-locks"
        first = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            port_for_instance=lambda instance_id: 5590,
            ownership_dir=shared_dir,
        )
        second = AndroidEmulatorAdapter(
            lambda instance_id: "Other_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            port_for_instance=lambda instance_id: 5590,
            ownership_dir=shared_dir,
        )
        with patch.object(first, "check", return_value={"available": True, "avds": ["Test_Device"]}), \
             patch.object(second, "check", return_value={"available": True, "avds": ["Other_Device"]}):
            first.start("nest-1")
            with self.assertRaisesRegex(RuntimeError, "reserved by another host-agent process"):
                second.start("nest-2")
        popen.assert_called_once()
        self.assertIn("nest-1", first._port_fds)
        self.assertNotIn("nest-2", second._port_fds)

    @patch("app.android_emulator_adapter.subprocess.Popen")
    @patch("app.android_emulator_adapter.subprocess.run")
    def test_refuses_to_share_console_port_between_active_profiles(self, run, popen):
        run.return_value = MagicMock(
            stdout="Test_Device\nOther_Device\n", returncode=0
        )
        first_process = MagicMock()
        first_process.poll.return_value = None
        first_process.pid = 1234
        popen.return_value = first_process
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device" if instance_id == "nest-1" else "Other_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            port_for_instance=lambda instance_id: 5570,
        )
        with patch.object(
            adapter, "check",
            return_value={"available": True, "avds": ["Test_Device", "Other_Device"]},
        ):
            adapter.start("nest-1")
            with self.assertRaisesRegex(RuntimeError, "console port 5570 is already assigned"):
                adapter.start("nest-2")
        popen.assert_called_once()

    @patch("app.android_emulator_adapter.subprocess.Popen")
    @patch("app.android_emulator_adapter.subprocess.run")
    def test_refuses_to_share_one_active_avd_between_profiles(self, run, popen):
        run.return_value = MagicMock(stdout="Test_Device\n", returncode=0)
        process = MagicMock()
        process.poll.return_value = None
        process.pid = 1234
        popen.return_value = process

        self.adapter.start("nest-1")
        with self.assertRaisesRegex(RuntimeError, "already assigned to active profile nest-1"):
            self.adapter.start("nest-2")

        popen.assert_called_once()

    def test_detects_existing_avd_after_agent_restart_and_avoids_duplicate(self):
        proc_root = Path(self.tempdir.name) / "proc"
        process_dir = proc_root / "4321"
        process_dir.mkdir(parents=True)
        (process_dir / "cmdline").write_bytes(
            b"/opt/android/emulator\0-avd\0Test_Device\0"
        )
        ownership = Path(self.tempdir.name) / "reattach-default-ownership"
        ownership.mkdir()
        import hashlib, json
        lock_path = ownership / (hashlib.sha256(b"Test_Device").hexdigest() + ".lock")
        lock_path.write_text(json.dumps({"instance_id": "nest-1", "pid": 4321}), encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            proc_root=proc_root,
            ownership_dir=ownership,
        )
        self.assertTrue(adapter.is_process_running("nest-1"))
        with patch("app.android_emulator_adapter.subprocess.run") as run, \
             patch("app.android_emulator_adapter.subprocess.Popen") as popen:
            run.return_value = MagicMock(stdout="Test_Device\n", returncode=0)
            adapter.start("nest-1")
            popen.assert_not_called()

    def test_avd_claim_rejects_live_process_without_recorded_start_time(self):
        import json

        proc_root = Path(self.tempdir.name) / "proc-avd-missing-start-time"
        process_dir = proc_root / "4323"
        process_dir.mkdir(parents=True)
        (process_dir / "cmdline").write_bytes(
            b"/opt/android/emulator\0-avd\0Test_Device\0"
        )
        ownership = Path(self.tempdir.name) / "avd-missing-start-time"
        ownership.mkdir()
        import hashlib
        lock_path = ownership / (hashlib.sha256(b"Test_Device").hexdigest() + ".lock")
        lock_path.write_text(json.dumps({"instance_id": "nest-1", "pid": 4323}) + "\n", encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            proc_root=proc_root,
            ownership_dir=ownership,
        )
        with patch.object(adapter, "_process_start_time", return_value=200):
            with self.assertRaisesRegex(RuntimeError, "ownership is unknown"):
                adapter._claim_avd("nest-1", "Test_Device")
        self.assertNotIn("nest-1", adapter._ownership_fds)

    def test_persistent_owner_prevents_different_profile_after_agent_restart(self):
        proc_root = Path(self.tempdir.name) / "proc"
        process_dir = proc_root / "4321"
        process_dir.mkdir(parents=True)
        (process_dir / "cmdline").write_bytes(
            b"/opt/android/emulator\0-avd\0Test_Device\0"
        )
        ownership = Path(self.tempdir.name) / "shared-ownership"
        ownership.mkdir()
        import hashlib, json
        lock_path = ownership / (hashlib.sha256(b"Test_Device").hexdigest() + ".lock")
        lock_path.write_text(json.dumps({"instance_id": "nest-1", "pid": 4321}), encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            proc_root=proc_root,
            ownership_dir=ownership,
        )
        with self.assertRaisesRegex(RuntimeError, "already has an emulator process"):
            adapter.is_process_running("nest-2")
        with patch("app.android_emulator_adapter.subprocess.run") as run, \
             patch("app.android_emulator_adapter.subprocess.Popen") as popen:
            run.return_value = MagicMock(stdout="Test_Device\n", returncode=0)
            with self.assertRaisesRegex(RuntimeError, "belongs to another profile"):
                adapter.start("nest-2")
            popen.assert_not_called()

    def test_duplicate_matching_emulator_processes_fail_closed(self):
        proc_root = Path(self.tempdir.name) / "proc-duplicate"
        for pid in (4321, 8765):
            process_dir = proc_root / str(pid)
            process_dir.mkdir(parents=True)
            (process_dir / "cmdline").write_bytes(
                b"/opt/android/emulator\0-avd\0Test_Device\0"
            )
        ownership = Path(self.tempdir.name) / "duplicate-ownership"
        ownership.mkdir()
        import hashlib, json
        lock_path = ownership / (hashlib.sha256(b"Test_Device").hexdigest() + ".lock")
        lock_path.write_text(json.dumps({"instance_id": "nest-1", "pid": 8765}), encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            proc_root=proc_root,
            ownership_dir=ownership,
        )
        with patch("app.android_emulator_adapter.subprocess.run") as run:
            run.return_value = MagicMock(stdout="Test_Device\n", returncode=0)
            with self.assertRaisesRegex(RuntimeError, "multiple matching emulator processes"):
                adapter.start("nest-1")
        self.assertNotIn("nest-1", adapter._ownership_fds)

    def test_proc_scan_error_fails_closed_without_replacing_owner(self):
        proc_root = Path(self.tempdir.name) / "proc-inaccessible"
        proc_root.mkdir()
        ownership = Path(self.tempdir.name) / "ownership-inaccessible"
        ownership.mkdir()
        import hashlib, json
        lock_path = ownership / (hashlib.sha256(b"Test_Device").hexdigest() + ".lock")
        original = {"instance_id": "nest-1", "pid": 8765}
        lock_path.write_text(json.dumps(original), encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            proc_root=proc_root,
            ownership_dir=ownership,
        )
        with patch.object(Path, "iterdir", side_effect=PermissionError("proc denied")):
            with self.assertRaisesRegex(RuntimeError, "Cannot inspect /proc"):
                adapter._claim_avd("nest-1", "Test_Device")
        self.assertEqual(json.loads(lock_path.read_text(encoding="utf-8")), original)
        self.assertNotIn("nest-1", adapter._ownership_fds)

    def test_unreadable_process_cmdline_fails_closed(self):
        proc_root = Path(self.tempdir.name) / "proc-unreadable"
        process_dir = proc_root / "4321"
        process_dir.mkdir(parents=True)
        cmdline = process_dir / "cmdline"
        cmdline.write_bytes(b"/opt/android/emulator\0-avd\0Test_Device\0")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            proc_root=proc_root,
            ownership_dir=Path(self.tempdir.name) / "ownership-unreadable",
        )
        with patch.object(Path, "read_bytes", side_effect=PermissionError("denied")):
            with self.assertRaisesRegex(RuntimeError, "Cannot inspect process 4321"):
                adapter._matching_pids("Test_Device")

    def test_process_exit_during_proc_scan_is_treated_as_vanished(self):
        proc_root = Path(self.tempdir.name) / "proc-race"
        process_dir = proc_root / "4321"
        process_dir.mkdir(parents=True)
        cmdline = process_dir / "cmdline"
        cmdline.write_bytes(b"/opt/android/emulator\0-avd\0Test_Device\0")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            proc_root=proc_root,
            ownership_dir=Path(self.tempdir.name) / "ownership-race",
        )
        with patch.object(Path, "read_bytes", side_effect=FileNotFoundError("process exited")):
            self.assertEqual(adapter._matching_pids("Test_Device"), [])

    def test_stop_does_not_signal_when_process_table_is_unreadable(self):
        proc_root = Path(self.tempdir.name) / "proc-stop-inaccessible"
        proc_root.mkdir()
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            proc_root=proc_root,
            ownership_dir=Path(self.tempdir.name) / "ownership-stop-inaccessible",
        )
        with patch.object(Path, "iterdir", side_effect=PermissionError("proc denied")):
            with patch("app.android_emulator_adapter.os.kill") as kill:
                with self.assertRaisesRegex(RuntimeError, "Cannot inspect /proc"):
                    adapter.stop("nest-1")
        kill.assert_not_called()
        self.assertNotIn("nest-1", adapter._ownership_fds)

    def test_same_profile_can_reattach_after_agent_restart(self):
        proc_root = Path(self.tempdir.name) / "proc"
        process_dir = proc_root / "4321"
        process_dir.mkdir(parents=True)
        (process_dir / "cmdline").write_bytes(
            b"/opt/android/emulator\0-avd\0Test_Device\0"
        )
        ownership = Path(self.tempdir.name) / "shared-ownership"
        ownership.mkdir()
        import hashlib, json
        lock_path = ownership / (hashlib.sha256(b"Test_Device").hexdigest() + ".lock")
        lock_path.write_text(json.dumps({"instance_id": "nest-1", "pid": 4321}), encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            proc_root=proc_root,
            ownership_dir=ownership,
        )
        with patch("app.android_emulator_adapter.subprocess.run") as run, \
             patch("app.android_emulator_adapter.subprocess.Popen") as popen:
            run.return_value = MagicMock(stdout="Test_Device\n", returncode=0)
            adapter.start("nest-1")
            popen.assert_not_called()
            self.assertIn("nest-1", adapter._ownership_fds)

    def test_stop_reuses_claim_after_same_profile_reattachment(self):
        proc_root = Path(self.tempdir.name) / "proc"
        proc_root.mkdir()
        ownership = Path(self.tempdir.name) / "reattach-ownership"
        ownership.mkdir()
        import hashlib, json
        lock_path = ownership / (hashlib.sha256(b"Test_Device").hexdigest() + ".lock")
        lock_path.write_text(json.dumps({"instance_id": "nest-1", "pid": 4321}), encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            proc_root=proc_root,
            ownership_dir=ownership,
        )
        with patch.object(adapter, "_matching_pids", return_value=[4321]), \
             patch("app.android_emulator_adapter.subprocess.run") as run, \
             patch("app.android_emulator_adapter.subprocess.Popen") as popen:
            run.return_value = MagicMock(stdout="Test_Device\n", returncode=0)
            adapter.start("nest-1")
            popen.assert_not_called()
            with patch.object(adapter, "_claim_avd", side_effect=AssertionError("claim reacquired")), \
                 patch("app.android_emulator_adapter.os.kill"):
                adapter.stop("nest-1")
        self.assertNotIn("nest-1", adapter._ownership_fds)

    def test_stop_refuses_ambiguous_external_processes_without_signaling(self):
        proc_root = Path(self.tempdir.name) / "proc-stop-ambiguous"
        for pid in (4321, 8765):
            process_dir = proc_root / str(pid)
            process_dir.mkdir(parents=True)
            (process_dir / "cmdline").write_bytes(
                b"/opt/android/emulator\0-avd\0Test_Device\0"
            )
        ownership = Path(self.tempdir.name) / "stop-ambiguous-ownership"
        ownership.mkdir()
        import hashlib, json
        lock_path = ownership / (hashlib.sha256(b"Test_Device").hexdigest() + ".lock")
        lock_path.write_text(json.dumps({"instance_id": "nest-1", "pid": 4321}), encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            proc_root=proc_root,
            ownership_dir=ownership,
        )
        with patch.object(adapter, "_matching_pids", return_value=[4321]):
            adapter._claim_avd("nest-1", "Test_Device")
        with patch.object(adapter, "_matching_pids", return_value=[4321, 8765]):
            with patch("app.android_emulator_adapter.os.kill") as kill:
                with self.assertRaisesRegex(RuntimeError, "multiple matching emulator processes"):
                    adapter.stop("nest-1")
        kill.assert_not_called()
        self.assertIn("nest-1", adapter._ownership_fds)

    def test_stop_keeps_ownership_when_external_process_survives_kill(self):
        proc_root = Path(self.tempdir.name) / "proc-stop"
        process_dir = proc_root / "4321"
        process_dir.mkdir(parents=True)
        (process_dir / "cmdline").write_bytes(
            b"/opt/android/emulator\0-avd\0Test_Device\0"
        )
        ownership = Path(self.tempdir.name) / "stop-ownership"
        ownership.mkdir()
        import hashlib, json
        lock_path = ownership / (hashlib.sha256(b"Test_Device").hexdigest() + ".lock")
        lock_path.write_text(json.dumps({"instance_id": "nest-1", "pid": 4321}), encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            proc_root=proc_root,
            ownership_dir=ownership,
        )
        with (
            patch("app.android_emulator_adapter.os.kill") as kill,
            patch("app.android_emulator_adapter.time.monotonic", side_effect=[0, 11, 12, 18]),
        ):
            with self.assertRaisesRegex(RuntimeError, "ownership remains reserved"):
                adapter.stop("nest-1")
        self.assertEqual(json.loads(lock_path.read_text(encoding="utf-8"))["instance_id"], "nest-1")
        self.assertIn(signal.SIGKILL, [call.args[1] for call in kill.call_args_list])
        self.assertIn("nest-1", adapter._ownership_fds)

    @patch("app.android_emulator_adapter.subprocess.Popen")
    @patch("app.android_emulator_adapter.subprocess.run")
    def test_start_revalidates_ownership_for_existing_local_process(self, run, popen):
        import json
        run.return_value = MagicMock(stdout="Test_Device\n", returncode=0)
        process = MagicMock()
        process.poll.return_value = None
        process.pid = 1234
        popen.return_value = process
        with patch.object(self.adapter, "check", return_value={"available": True, "avds": ["Test_Device"]}):
            self.adapter.start("nest-1")
        handle = self.adapter._ownership_fds["nest-1"]
        handle.seek(0)
        handle.truncate()
        handle.write(json.dumps({"instance_id": "nest-2", "pid": 1234}) + "\n")
        handle.flush()
        with self.assertRaisesRegex(RuntimeError, "process identity does not match"):
            self.adapter.start("nest-1")
        popen.assert_called_once()

    def test_stop_refuses_active_process_without_ownership_lock(self):
        process = MagicMock()
        process.poll.return_value = None
        self.adapter._processes["nest-1"] = process

        with self.assertRaisesRegex(RuntimeError, "no ownership lock"):
            self.adapter.stop("nest-1")

        process.terminate.assert_not_called()
        process.kill.assert_not_called()
        self.assertIn("nest-1", self.adapter._processes)

    @patch("app.android_emulator_adapter.subprocess.Popen")
    @patch("app.android_emulator_adapter.subprocess.run")
    def test_stop_refuses_when_owned_pid_metadata_does_not_match(self, run, popen):
        import json
        run.return_value = MagicMock(stdout="Test_Device\n", returncode=0)
        process = MagicMock()
        process.poll.return_value = None
        process.pid = 1234
        popen.return_value = process
        with patch.object(self.adapter, "check", return_value={"available": True, "avds": ["Test_Device"]}):
            self.adapter.start("nest-1")

        handle = self.adapter._ownership_fds["nest-1"]
        handle.seek(0)
        handle.truncate()
        handle.write(json.dumps({"instance_id": "nest-1", "pid": 9999}) + "\n")
        handle.flush()

        with self.assertRaisesRegex(RuntimeError, "process identity does not match"):
            self.adapter.stop("nest-1")
        process.terminate.assert_not_called()

    @patch("app.android_emulator_adapter.subprocess.Popen")
    @patch("app.android_emulator_adapter.subprocess.run")
    def test_health_probe_refuses_when_owned_pid_metadata_does_not_match(self, run, popen):
        import json
        run.return_value = MagicMock(stdout="Test_Device\n", returncode=0)
        process = MagicMock()
        process.poll.return_value = None
        process.pid = 1234
        popen.return_value = process
        self.adapter.start("nest-1")

        handle = self.adapter._ownership_fds["nest-1"]
        handle.seek(0)
        handle.truncate()
        handle.write(json.dumps({"instance_id": "nest-1", "pid": 9999}) + "\n")
        handle.flush()

        with self.assertRaisesRegex(RuntimeError, "process identity does not match"):
            self.adapter.is_process_running("nest-1")

    def test_is_booted_performs_single_nonblocking_probe(self):
        adb = Path(self.tempdir.name) / "adb"
        adb.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device", emulator_path=self.binary,
            avd_home=self.avd_home, adb_path=adb,
            serial_for_instance=lambda instance_id: "emulator-5554",
        )
        with patch("app.android_emulator_adapter.subprocess.run") as run:
            run.return_value = MagicMock(stdout="1\n", returncode=0)
            self.assertTrue(adapter.is_booted("nest-1"))
            run.assert_called_once()
            self.assertEqual(run.call_args.kwargs["timeout"], 5)


    def test_adb_probe_timeout_is_configurable_and_must_be_positive(self):
        adb = Path(self.tempdir.name) / "adb"
        adb.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device", emulator_path=self.binary,
            avd_home=self.avd_home, adb_path=adb,
            serial_for_instance=lambda instance_id: "emulator-5554",
            adb_probe_timeout_seconds=12,
        )
        with patch("app.android_emulator_adapter.subprocess.run") as run:
            run.return_value = MagicMock(stdout="1\n", returncode=0)
            self.assertTrue(adapter.is_booted("nest-1"))
            self.assertEqual(run.call_args.kwargs["timeout"], 12)
        with self.assertRaises(ValueError):
            AndroidEmulatorAdapter(
                lambda instance_id: "Test_Device", adb_probe_timeout_seconds=0,
            )

    def test_is_healthy_requires_android_shell_round_trip(self):
        adb = Path(self.tempdir.name) / "adb"
        adb.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device", emulator_path=self.binary,
            avd_home=self.avd_home, adb_path=adb,
            serial_for_instance=lambda instance_id: "emulator-5554",
        )
        with patch.object(adapter, "is_process_running", return_value=True):
            with patch("app.android_emulator_adapter.subprocess.run") as run:
                run.return_value = MagicMock(stdout="1\n", returncode=0)
                self.assertTrue(adapter.is_healthy("nest-1"))
                self.assertEqual(run.call_args.args[0][-3:], [
                    "shell", "getprop", "sys.boot_completed"
                ])
                run.return_value = MagicMock(stdout="", returncode=1)
                self.assertFalse(adapter.is_healthy("nest-1"))


    def test_health_status_uses_configured_adb_probe_timeout(self):
        adb = Path(self.tempdir.name) / "adb"
        adb.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device", emulator_path=self.binary,
            avd_home=self.avd_home, adb_path=adb,
            serial_for_instance=lambda instance_id: "emulator-5554",
            adb_probe_timeout_seconds=14,
        )
        with patch.object(adapter, "is_process_running", return_value=True):
            with patch("app.android_emulator_adapter.subprocess.run") as run:
                run.return_value = MagicMock(stdout="1", returncode=0)
                self.assertEqual(adapter.health_status("nest-1"), "healthy")
                self.assertEqual(run.call_args.kwargs["timeout"], 14)

    def test_health_status_classifies_adb_probe_timeout_as_unresponsive(self):
        adb = Path(self.tempdir.name) / "adb"
        adb.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device", emulator_path=self.binary,
            avd_home=self.avd_home, adb_path=adb,
            serial_for_instance=lambda instance_id: "emulator-5554",
            adb_probe_timeout_seconds=7,
        )
        with patch.object(adapter, "is_process_running", return_value=True):
            with patch("app.android_emulator_adapter.subprocess.run",
                       side_effect=subprocess.TimeoutExpired("adb", 7)) as run:
                self.assertEqual(adapter.health_status("nest-1"), "adb_unresponsive")
                self.assertEqual(run.call_args.kwargs["timeout"], 7)

    def test_health_status_distinguishes_process_adb_and_android_boot(self):
        adb = Path(self.tempdir.name) / "adb"
        adb.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device", emulator_path=self.binary,
            avd_home=self.avd_home, adb_path=adb,
            serial_for_instance=lambda instance_id: "emulator-5554",
        )
        with patch.object(adapter, "is_process_running", return_value=False):
            self.assertEqual(adapter.health_status("nest-1"), "process_absent")
        with patch.object(adapter, "is_process_running", return_value=True):
            with patch("app.android_emulator_adapter.subprocess.run") as run:
                run.return_value = MagicMock(stdout="0\n", returncode=0)
                self.assertEqual(adapter.health_status("nest-1"), "android_not_booted")
                run.return_value = MagicMock(stdout="", returncode=1)
                self.assertEqual(adapter.health_status("nest-1"), "adb_unresponsive")
                run.return_value = MagicMock(stdout="1\n", returncode=0)
                self.assertEqual(adapter.health_status("nest-1"), "healthy")

    def test_wait_until_booted_checks_sys_boot_completed(self):
        adb = Path(self.tempdir.name) / "adb"
        adb.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            adb_path=adb,
            serial_for_instance=lambda instance_id: "emulator-5554",
        )
        with patch("app.android_emulator_adapter.subprocess.run") as run:
            run.return_value = MagicMock(stdout="1\n", returncode=0)
            self.assertTrue(adapter.wait_until_booted("nest-1", timeout=1))
            self.assertEqual(run.call_args.args[0], [
                str(adb), "-s", "emulator-5554", "shell", "getprop", "sys.boot_completed"
            ])


    def test_is_booted_derives_serial_from_reserved_console_port(self):
        adb = Path(self.tempdir.name) / "adb"
        adb.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device", emulator_path=self.binary,
            avd_home=self.avd_home, adb_path=adb,
            port_for_instance=lambda instance_id: 5570,
        )
        with patch("app.android_emulator_adapter.subprocess.run") as run:
            run.return_value = MagicMock(stdout="1\n", returncode=0)
            self.assertTrue(adapter.is_booted("nest-1"))
            self.assertEqual(run.call_args.args[0][2], "emulator-5570")

    def test_wait_until_booted_derives_serial_from_reserved_console_port(self):
        adb = Path(self.tempdir.name) / "adb"
        adb.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device", emulator_path=self.binary,
            avd_home=self.avd_home, adb_path=adb,
            port_for_instance=lambda instance_id: 5570,
        )
        with patch("app.android_emulator_adapter.subprocess.run") as run:
            run.return_value = MagicMock(stdout="1\n", returncode=0)
            self.assertTrue(adapter.wait_until_booted("nest-1", timeout=1))
            self.assertEqual(run.call_args.args[0][2], "emulator-5570")

    def test_wait_until_booted_fails_closed_without_serial_mapping(self):
        adb = Path(self.tempdir.name) / "adb"
        adb.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device", emulator_path=self.binary,
            avd_home=self.avd_home, adb_path=adb,
        )
        with self.assertRaisesRegex(RuntimeError, "serial mapping"):
            adapter.wait_until_booted("nest-1", timeout=1)

    def test_wait_until_booted_retries_transient_adb_errors_until_complete(self):
        adb = Path(self.tempdir.name) / "adb"
        adb.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary, avd_home=self.avd_home,
            adb_path=adb, serial_for_instance=lambda instance_id: "emulator-5554",
        )
        responses = [
            OSError("adb starting"),
            MagicMock(stdout="0\n", returncode=0),
            MagicMock(stdout="1\n", returncode=0),
        ]
        calls = {"count": 0}

        def adb_probe(*args, **kwargs):
            index = min(calls["count"], len(responses) - 1)
            calls["count"] += 1
            response = responses[index]
            if isinstance(response, BaseException):
                raise response
            return response

        with patch("app.android_emulator_adapter.subprocess.run", side_effect=adb_probe) as run:
            self.assertTrue(adapter.wait_until_booted("nest-1", timeout=2, poll_interval=0.01))
        self.assertGreaterEqual(run.call_count, 3)

    def test_wait_until_booted_rejects_invalid_adb_serial(self):
        adb = Path(self.tempdir.name) / "adb"
        adb.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary, avd_home=self.avd_home,
            adb_path=adb, serial_for_instance=lambda instance_id: "phone-5554",
        )
        with self.assertRaisesRegex(ValueError, "emulator-<port>"):
            adapter.wait_until_booted("nest-1", timeout=1)

    @patch("app.android_emulator_adapter.subprocess.run")
    def test_start_refuses_when_emulator_binary_is_missing(self, run):
        self.adapter.emulator_path = ""
        with self.assertRaises(RuntimeError):
            self.adapter.start("nest-1")
        run.assert_not_called()

    @patch("app.android_emulator_adapter.subprocess.Popen")
    @patch("app.android_emulator_adapter.subprocess.run")
    def test_stop_terminates_process(self, run, popen):
        run.return_value = MagicMock(stdout="Test_Device\n", returncode=0)
        process = MagicMock()
        process.poll.return_value = None
        process.pid = 1234
        popen.return_value = process
        self.adapter.start("nest-1")

        self.adapter.stop("nest-1")

        process.terminate.assert_called_once()
        process.wait.assert_called_once_with(timeout=10)
        self.assertFalse(self.adapter.is_process_running("nest-1"))


    def test_local_process_ownership_rejects_missing_start_time_metadata(self):
        import json
        import fcntl

        ownership = Path(self.tempdir.name) / "local-missing-start-time"
        ownership.mkdir()
        adapter = AndroidEmulatorAdapter(
            lambda instance_id: "Test_Device",
            emulator_path=self.binary,
            avd_home=self.avd_home,
            ownership_dir=ownership,
        )
        handle = adapter._ownership_path("Test_Device").open("w+", encoding="utf-8")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        handle.write(json.dumps({"instance_id": "nest-1", "pid": 4324}) + "\n")
        handle.flush()
        adapter._ownership_fds["nest-1"] = handle
        process = MagicMock()
        process.pid = 4324

        with patch.object(adapter, "_process_start_time", return_value=200):
            with self.assertRaisesRegex(RuntimeError, "process identity does not match"):
                adapter._assert_local_process_owned("nest-1", process)


if __name__ == "__main__":
    unittest.main()
