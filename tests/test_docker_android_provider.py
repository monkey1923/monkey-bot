import struct
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from app.docker_android_provider import DockerAndroidProvider
from app.providers import ProviderError


REAL_MANAGED_CONTAINER_COUNT = DockerAndroidProvider._managed_container_count


def result(stdout=""):
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")


class DockerAndroidProviderTests(unittest.TestCase):
    def setUp(self):
        capacity_patch = patch(
            "app.docker_android_provider._host_capacity_blockers", return_value=[]
        )
        capacity_patch.start()
        self.addCleanup(capacity_patch.stop)
        kvm_access_patch = patch(
            "app.docker_android_provider.os.access", return_value=True
        )
        kvm_access_patch.start()
        self.addCleanup(kvm_access_patch.stop)
        managed_count_patch = patch(
            "app.docker_android_provider.DockerAndroidProvider._managed_container_count",
            return_value=0,
        )
        managed_count_patch.start()
        self.addCleanup(managed_count_patch.stop)

    @patch("app.docker_android_provider.os.path.exists", return_value=True)
    def test_recovery_rejects_volume_with_mismatched_ownership_labels(self, _exists):
        import uuid
        expected_id = "monkey-android-" + uuid.uuid5(
            uuid.NAMESPACE_URL, "monkey-bot:docker-android:account-123"
        ).hex[:24]
        runner = Mock(side_effect=[
            result(expected_id + "\n"),
            result(expected_id + "|account-123|true|" + expected_id + "-data\n"),
            result(expected_id + "-data:/home/androidusr\n"),
            result("true|some-other-account\n"),
        ])
        provider = DockerAndroidProvider(runner=runner)
        with self.assertRaisesRegex(ProviderError, "volume ownership labels"):
            provider.find_instance("account-123")
        self.assertEqual(runner.call_count, 4)

    def test_recovery_rejects_duplicate_managed_containers(self):
        runner = Mock(side_effect=[
            result("monkey-android-abcdef123456\nmonkey-android-fedcba654321\n"),
        ])
        provider = DockerAndroidProvider(runner=runner)
        with self.assertRaisesRegex(ProviderError, "Multiple Docker containers"):
            provider.find_instance("account-123")
        self.assertEqual(runner.call_count, 1)

    def test_find_instance_rejects_unsafe_identity_before_docker_call(self):
        runner = Mock()
        provider = DockerAndroidProvider(runner=runner)
        for invalid in ("../account", "account/name", "account\\nother", ""):
            with self.subTest(instance_id=invalid):
                with self.assertRaises(ValueError):
                    provider.find_instance(invalid)
        runner.assert_not_called()

    def test_provision_recovers_existing_container_by_stable_instance_id(self):
        import uuid
        expected_id = "monkey-android-" + uuid.uuid5(
            uuid.NAMESPACE_URL, "monkey-bot:docker-android:account-123"
        ).hex[:24]
        runner = Mock(side_effect=[
            result(expected_id + "\n"),
            result(expected_id + "|account-123|true|" + expected_id + "-data\n"),
            result(expected_id + "-data:/home/androidusr\n"),
            result("true|account-123\n"),
            result("running\n"),
        ])
        provider = DockerAndroidProvider(runner=runner, max_instances=1)
        with patch.object(provider, "_managed_container_count", return_value=1):
            recovered = provider.provision(
                name="renamed display name", region="local", instance_id="account-123"
            )
        self.assertEqual(recovered.external_id, expected_id)
        self.assertEqual(recovered.state, "running")
        self.assertEqual(runner.call_count, 5)
        self.assertIn("label=com.monkey-bot.instance-id=account-123",
                      runner.call_args_list[0].args[0])

    @patch("app.docker_android_provider.os.path.exists", return_value=True)
    def test_provision_uses_kvm_and_persistent_volume_without_publishing_ports(self, _exists):
        runner = Mock(side_effect=[result("volume-id\n"), result("true|<no value>\n"), result("container-id\n")])
        provider = DockerAndroidProvider(runner=runner)
        created = provider.provision(name="THC Nest 01", region="local")

        self.assertEqual(created.provider, "docker-android")
        self.assertEqual(created.state, "created")
        self.assertFalse(created.simulated)
        self.assertTrue(created.external_id.startswith("monkey-android-thc-nest-01-"))
        volume_command = runner.call_args_list[0].args[0]
        container_command = runner.call_args_list[2].args[0]
        self.assertEqual(volume_command[1:3], ["volume", "create"])
        self.assertIn("com.monkey-bot.managed=true", volume_command)
        self.assertIn("--restart", container_command)
        self.assertIn("unless-stopped", container_command)
        self.assertIn("--device", container_command)
        self.assertIn("/dev/kvm", container_command)
        self.assertIn("--volume", container_command)
        self.assertTrue(any(
            item.endswith(":/home/androidusr") for item in container_command
        ))
        self.assertNotIn("-p", container_command)
        self.assertNotIn("--publish", container_command)


    @patch("app.docker_android_provider.os.path.exists", return_value=True)
    @patch.dict("os.environ", {"MONKEY_BOT_ANDROID_DEVICE_PROFILE": "Pixel 7"})
    def test_device_profile_can_be_configured_for_emulator_image(self, _exists):
        runner = Mock(side_effect=[result("volume-id"), result("true|<no value>"), result("container-id")])
        provider = DockerAndroidProvider(runner=runner)
        provider.provision(name="pixel-profile")
        create_command = runner.call_args_list[2].args[0]
        self.assertIn("EMULATOR_DEVICE=Pixel 7", create_command)

    @patch("app.docker_android_provider.os.path.exists", return_value=True)
    def test_explicit_device_profile_overrides_environment(self, _exists):
        runner = Mock(side_effect=[result("volume-id"), result("true|<no value>"), result("container-id")])
        provider = DockerAndroidProvider(
            device_profile="Samsung Galaxy S10", runner=runner
        )
        provider.provision(name="explicit-profile")
        create_command = runner.call_args_list[2].args[0]
        self.assertIn("EMULATOR_DEVICE=Samsung Galaxy S10", create_command)

    def test_managed_volume_is_verified_before_attachment(self):
        runner = Mock(side_effect=[
            result("account-volume\n"),
            result("true|account-123\n"),
        ])
        provider = DockerAndroidProvider(runner=runner)
        provider._ensure_managed_volume("account-volume", "account-123")
        self.assertEqual(runner.call_count, 2)
        create_command = runner.call_args_list[0].args[0]
        inspect_command = runner.call_args_list[1].args[0]
        self.assertIn("com.monkey-bot.managed=true", create_command)
        self.assertIn("com.monkey-bot.instance-id=account-123", create_command)
        self.assertEqual(inspect_command[1:3], ["volume", "inspect"])
        self.assertIn("com.monkey-bot.instance-id", " ".join(inspect_command))

    def test_existing_foreign_volume_is_rejected_before_attachment(self):
        runner = Mock(side_effect=[
            result("account-volume\n"),
            result("true|different-account\n"),
        ])
        provider = DockerAndroidProvider(runner=runner)
        with self.assertRaisesRegex(ProviderError, "before attachment"):
            provider._ensure_managed_volume("account-volume", "account-123")
        self.assertEqual(runner.call_count, 2)

    @patch("app.docker_android_provider.os.path.exists", return_value=True)
    def test_foreign_volume_blocks_full_provision_before_container_create(self, _exists):
        runner = Mock(side_effect=[
            result(""),
            result("volume-id\n"),
            result("true|different-account\n"),
        ])
        provider = DockerAndroidProvider(runner=runner)
        with self.assertRaisesRegex(ProviderError, "before attachment"):
            provider.provision(
                name="account-123", region="local", instance_id="account-123"
            )
        self.assertEqual(runner.call_count, 3)
        self.assertEqual(runner.call_args_list[1].args[0][1:3], ["volume", "create"])
        self.assertEqual(runner.call_args_list[2].args[0][1:3], ["volume", "inspect"])
        self.assertFalse(any(call.args[0][1] == "create" for call in runner.call_args_list))

    def test_default_image_includes_google_play_store(self):
        provider = DockerAndroidProvider(runner=Mock())
        self.assertEqual(
            provider.image,
            "budtmo/docker-android:emulator_playstore_14.0",
        )

    def test_android_status_requires_boot_and_play_store_package_presence(self):
        runner = Mock(side_effect=[
            result("0\n"),
            result(""),
            result("1\n"),
            result("package:/system/priv-app/Phonesky/Phonesky.apk\n"),
        ])
        provider = DockerAndroidProvider(runner=runner)
        starting = provider.android_status("monkey-android-test-12345678")
        self.assertFalse(starting["android_boot_completed"])
        self.assertFalse(starting["play_store_installed"])
        self.assertFalse(starting["play_store_ready"])
        self.assertFalse(starting["game_ready"])
        ready = provider.android_status("monkey-android-test-12345678")
        self.assertTrue(ready["android_boot_completed"])
        self.assertTrue(ready["play_store_installed"])
        self.assertTrue(ready["play_store_ready"])
        # Play Store package presence alone never marks the game ready.
        self.assertFalse(ready["game_ready"])
        self.assertEqual(runner.call_count, 4)

    def test_restart_restarts_container_and_waits_for_android_boot(self):
        runner = Mock(side_effect=[
            result(""), result("running"),
        ])
        provider = DockerAndroidProvider(runner=runner)
        provider.wait_for_android_boot = Mock(return_value={"android_boot_completed": True})
        instance = provider.restart("monkey-android-test-12345678")
        self.assertEqual(instance.state, "running")
        self.assertEqual(
            runner.call_args_list[0].args[0],
            ["docker", "restart", "--time", "30", "monkey-android-test-12345678"],
        )
        provider.wait_for_android_boot.assert_called_once_with(
            "monkey-android-test-12345678"
        )

    @patch("app.docker_android_provider.os.path.exists", return_value=True)
    def test_start_and_stop_report_provider_state_without_claiming_runtime(self, _exists):
        runner = Mock(side_effect=[
            result("container-id\n"), result("running\n"),
            result("container-id\n"), result("exited\n"),
        ])
        provider = DockerAndroidProvider(runner=runner)
        with patch.object(provider, "wait_for_android_boot", return_value={"android_boot_completed": True}):
            started = provider.start("monkey-android-test-12345678")
        stopped = provider.stop("monkey-android-test-12345678")
        self.assertEqual(started.state, "running")
        self.assertEqual(stopped.state, "exited")
        self.assertEqual(started.provider, "docker-android")

    @patch("app.docker_android_provider.os.path.exists", return_value=False)
    def test_requires_kvm_before_creating_any_resource(self, _exists):
        runner = Mock()
        provider = DockerAndroidProvider(runner=runner)
        with self.assertRaises(ProviderError):
            provider.provision(name="test")
        runner.assert_not_called()

    @patch("app.docker_android_provider.os.path.exists", return_value=True)
    @patch("app.docker_android_provider.os.access", return_value=False)
    def test_requires_kvm_device_permissions_before_creating_any_resource(self, _access, _exists):
        runner = Mock()
        provider = DockerAndroidProvider(runner=runner)
        with self.assertRaisesRegex(ProviderError, "not readable and writable"):
            provider.provision(name="kvm-permission-denied")
        runner.assert_not_called()

    @patch("app.docker_android_provider.os.path.exists", return_value=True)
    def test_rejects_low_memory_and_disk_before_creating_any_resource(self, _exists):
        runner = Mock()
        provider = DockerAndroidProvider(runner=runner)
        with patch(
            "app.docker_android_provider._host_capacity_blockers",
            return_value=["Only 0.76 GiB RAM is available", "Only 6.6 GiB disk space is free"],
        ):
            with self.assertRaisesRegex(ProviderError, "Host is not ready"):
                provider.provision(name="underpowered-host")
        runner.assert_not_called()


    @patch("app.docker_android_provider.os.path.exists", return_value=True)
    @patch("app.docker_android_provider.os.access", return_value=True)
    def test_host_status_reports_docker_kvm_and_limited_scope(self, _access, _exists):
        provider = DockerAndroidProvider(runner=Mock(return_value=result("27.5.1\n")))
        status = provider.host_status()
        self.assertTrue(status["docker_available"])
        self.assertEqual(status["docker_server_version"], "27.5.1")
        self.assertTrue(status["kvm_exists"])
        self.assertTrue(status["kvm_accessible"])
        self.assertTrue(status["single_emulator_preflight_passed"])
        self.assertIn("logical_cpu_count", status)
        self.assertIn("available_memory_gib", status)
        self.assertIn("free_disk_gib", status)
        self.assertIn("does not establish", status["capacity_note"])

    @patch("app.docker_android_provider.os.path.exists", return_value=False)
    @patch("app.docker_android_provider.os.access", return_value=False)
    def test_host_status_fails_closed_without_kvm_or_docker(self, _access, _exists):
        provider = DockerAndroidProvider(runner=Mock(
            side_effect=ProviderError("Docker daemon unavailable")
        ))
        status = provider.host_status()
        self.assertFalse(status["docker_available"])
        self.assertFalse(status["kvm_exists"])
        self.assertFalse(status["single_emulator_preflight_passed"])
        self.assertTrue(any("KVM device" in item for item in status["blockers"]))
        self.assertEqual(status["docker_error"], "Docker daemon unavailable")

    def test_rejects_provision_when_configured_host_limit_is_reached(self):
        runner = Mock()
        provider = DockerAndroidProvider(max_instances=4, runner=runner)
        with patch.object(provider, "_managed_container_count", return_value=4):
            with patch("app.docker_android_provider.os.path.exists", return_value=True):
                with self.assertRaisesRegex(ProviderError, "limit reached \(4/4\)"):
                    provider.provision(name="fifth-emulator")
        runner.assert_not_called()

    def test_managed_container_count_includes_stopped_containers(self):
        provider = DockerAndroidProvider(runner=Mock())
        with patch.object(
            provider, "_run", return_value=result("abc123\ndef456\n")
        ) as docker_run:
            self.assertEqual(REAL_MANAGED_CONTAINER_COUNT(provider), 2)
        self.assertIn("--all", docker_run.call_args.args[0])

    def test_remote_context_does_not_claim_local_kvm_or_resources_as_remote_preflight(self):
        provider = DockerAndroidProvider(
            docker_context="farm-west", provider_name="docker-android-farm-west",
            runner=Mock(return_value=result("27.5.1\n")),
        )
        with patch.object(provider, "_managed_container_count", return_value=2):
            with patch("app.docker_android_provider._host_capacity_blockers") as blockers:
                status = provider.host_status()
        blockers.assert_not_called()
        self.assertIsNone(status["kvm_exists"])
        self.assertIsNone(status["kvm_accessible"])
        self.assertIsNone(status["available_memory_gib"])
        self.assertIsNone(status["free_disk_gib"])
        self.assertFalse(status["single_emulator_preflight_passed"])

    def test_docker_context_routes_commands_to_named_remote_host(self):
        runner = Mock(return_value=result("27.5.1\n"))
        provider = DockerAndroidProvider(
            docker_context="farm-west", provider_name="docker-android-farm-west",
            max_instances=24, runner=runner,
        )
        self.assertEqual(provider.name, "docker-android-farm-west")
        self.assertEqual(provider.capabilities.maximum_instances, 24)
        provider._run(["info", "--format", "{{.ServerVersion}}"])
        self.assertEqual(
            runner.call_args.args[0][:4],
            ["docker", "--context", "farm-west", "info"],
        )

    def test_rejects_invalid_docker_context_name(self):
        with self.assertRaisesRegex(ValueError, "docker_context"):
            DockerAndroidProvider(docker_context="farm west")

    def test_host_status_exposes_configured_capacity_and_remaining_slots(self):
        provider = DockerAndroidProvider(max_instances=6, runner=Mock(return_value=result("27.5.1\n")))
        with patch.object(provider, "_managed_container_count", return_value=2):
            with patch("app.docker_android_provider.os.path.exists", return_value=True):
                with patch("app.docker_android_provider.os.access", return_value=True):
                    status = provider.host_status()
        self.assertEqual(status["configured_instance_limit"], 6)
        self.assertEqual(status["managed_emulator_count"], 2)
        self.assertEqual(status["remaining_instance_slots"], 4)

    def test_rejects_invalid_container_identifier(self):
        provider = DockerAndroidProvider(runner=Mock())
        with self.assertRaises(ProviderError):
            provider.get_instance("bad;docker-rm")

    @patch("app.docker_android_provider.os.path.exists", return_value=True)
    def test_preserves_volume_if_container_creation_outcome_is_uncertain(self, _exists):
        failure = subprocess.CalledProcessError(
            1, ["docker", "create"], stderr="image unavailable"
        )
        runner = Mock(side_effect=[result("volume-id"), result("true|<no value>"), failure])
        provider = DockerAndroidProvider(runner=runner)
        with self.assertRaises(ProviderError):
            provider.provision(name="test")
        self.assertEqual(runner.call_count, 3)
        self.assertEqual(runner.call_args_list[0].args[0][1:3], ["volume", "create"])


    def test_internal_emulator_controls_use_docker_exec_not_physical_phone_adb(self):
        png_header = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + struct.pack(">II", 1080, 1920)
        screenshot = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=png_header, stderr=b""
        )
        runner = Mock(side_effect=[
            result(""), result(""), result(""), result(""), result(""),
            result("package:/data/app/game/base.apk\\n"), result(""), screenshot
        ])
        provider = DockerAndroidProvider(runner=runner)
        instance_id = "monkey-android-test-12345678"
        provider.tap(instance_id, 100, 200)
        provider.swipe(instance_id, 100, 200, 300, 400, 500)
        provider.press_key(instance_id, 4)
        provider.type_text(instance_id, "THC Nest 01")
        provider.launch_app(instance_id, "com.example.game")
        image = provider.screenshot(instance_id)

        self.assertTrue(image.startswith(b"\x89PNG"))
        commands = [call.args[0] for call in runner.call_args_list]
        self.assertTrue(all(command[1:3] == ["exec", instance_id]
                            for command in commands))
        self.assertTrue(all("connect" not in command for command in commands))
        self.assertEqual(commands[0][-3:], ["tap", "100", "200"])

    def test_remote_context_screenshot_routes_through_selected_docker_context(self):
        png_header = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + struct.pack(">II", 1080, 1920)
        runner = Mock(return_value=subprocess.CompletedProcess(
            args=[], returncode=0, stdout=png_header, stderr=b""
        ))
        provider = DockerAndroidProvider(
            docker_context="farm-east", provider_name="docker-android-farm-east",
            runner=runner,
        )
        image = provider.screenshot("monkey-android-test-12345678")
        self.assertTrue(image.startswith(b"\x89PNG"))
        command = runner.call_args.args[0]
        self.assertEqual(command[:4], ["docker", "--context", "farm-east", "exec"])
        self.assertIn("monkey-android-test-12345678", command)

    def test_installs_apk_through_remote_docker_context_and_cleans_container_copy(self):
        runner = Mock(side_effect=[
            result(""), result("Success"), result("")
        ])
        provider = DockerAndroidProvider(
            docker_context="farm-east", provider_name="docker-android-farm-east",
            runner=runner,
        )
        with tempfile.NamedTemporaryFile(suffix=".apk") as apk:
            apk.write(b"fake-apk-bytes")
            apk.flush()
            outcome = provider.install_apk(
                "monkey-android-test-12345678", apk.name
            )
        self.assertTrue(outcome["installed"])
        commands = [call.args[0] for call in runner.call_args_list]
        self.assertEqual(commands[0][:4], ["docker", "--context", "farm-east", "cp"])
        self.assertEqual(commands[1][0:4], ["docker", "--context", "farm-east", "exec"])
        self.assertIn("adb", commands[1])
        self.assertEqual(commands[2][0:4], ["docker", "--context", "farm-east", "exec"])
        self.assertIn("rm", commands[2])

    def test_apk_install_cleans_remote_copy_when_adb_install_fails(self):
        runner = Mock(side_effect=[
            result(""),
            ProviderError("adb install failed"),
            result(""),
        ])
        provider = DockerAndroidProvider(runner=runner)
        with tempfile.NamedTemporaryFile(suffix=".apk") as apk:
            apk.write(b"fake-apk-bytes")
            apk.flush()
            with self.assertRaisesRegex(ProviderError, "adb install failed"):
                provider.install_apk("monkey-android-test-12345678", apk.name)
        commands = [call.args[0] for call in runner.call_args_list]
        self.assertEqual(len(commands), 3)
        self.assertIn("cp", commands[0])
        self.assertIn("install", commands[1])
        self.assertIn("rm", commands[2])
        self.assertIn("-f", commands[2])

    def test_apk_install_rejects_non_apk_and_empty_files(self):
        provider = DockerAndroidProvider(runner=Mock())
        with tempfile.NamedTemporaryFile(suffix=".txt") as other:
            other.write(b"not apk")
            other.flush()
            with self.assertRaises(ValueError):
                provider.install_apk("monkey-android-test-12345678", other.name)
        with tempfile.NamedTemporaryFile(suffix=".apk") as empty:
            with self.assertRaises(ValueError):
                provider.install_apk("monkey-android-test-12345678", empty.name)

    def test_wait_for_android_boot_retries_until_framework_is_ready(self):
        provider = DockerAndroidProvider(
            runner=Mock(), boot_timeout_seconds=10, boot_poll_interval_seconds=0.1
        )
        provider.android_status = Mock(side_effect=[
            {"android_boot_completed": False},
            {"android_boot_completed": True, "play_store_ready": True},
        ])
        with patch("app.docker_android_provider.time.sleep") as sleep:
            status = provider.wait_for_android_boot("monkey-android-test-12345678")
        self.assertTrue(status["android_boot_completed"])
        self.assertEqual(provider.android_status.call_count, 2)
        sleep.assert_called_once()

    def test_wait_for_android_boot_times_out_without_claiming_readiness(self):
        provider = DockerAndroidProvider(
            runner=Mock(), boot_timeout_seconds=1, boot_poll_interval_seconds=0.1
        )
        provider.android_status = Mock(
            side_effect=ProviderError("Android framework is not responding")
        )
        with patch(
            "app.docker_android_provider.time.monotonic", side_effect=[0, 0, 2]
        ), patch("app.docker_android_provider.time.sleep"):
            with self.assertRaisesRegex(ProviderError, "did not finish booting"):
                provider.wait_for_android_boot("monkey-android-test-12345678")
        provider.android_status.assert_called()

    def test_launch_app_refuses_missing_package_before_starting_activity(self):
        runner = Mock(return_value=result(""))
        provider = DockerAndroidProvider(runner=runner)
        with self.assertRaisesRegex(ProviderError, "does not report it installed"):
            provider.launch_app("monkey-android-test-12345678", "com.example.game")
        runner.assert_called_once()
        self.assertIn("pm", runner.call_args.args[0])
        self.assertIn("path", runner.call_args.args[0])

    def test_verify_app_installed_confirms_package_manager_presence(self):
        runner = Mock(return_value=result("package:/data/app/game/base.apk\n"))
        provider = DockerAndroidProvider(runner=runner)
        outcome = provider.verify_app_installed(
            "monkey-android-test-12345678", "com.example.antlegion"
        )
        self.assertTrue(outcome["installed"])
        self.assertTrue(outcome["verified"])
        self.assertEqual(outcome["package_name"], "com.example.antlegion")
        self.assertIn("pm", runner.call_args.args[0])

    def test_verify_app_installed_reports_missing_package(self):
        provider = DockerAndroidProvider(runner=Mock(return_value=result("")))
        outcome = provider.verify_app_installed(
            "monkey-android-test-12345678", "com.example.antlegion"
        )
        self.assertFalse(outcome["installed"])
        self.assertFalse(outcome["verified"])

    def test_verify_app_installed_rejects_invalid_package_name(self):
        provider = DockerAndroidProvider(runner=Mock())
        with self.assertRaises(ValueError):
            provider.verify_app_installed(
                "monkey-android-test-12345678", "not a package"
            )

    def test_android_status_distinguishes_boot_from_play_store_presence(self):
        runner = Mock(side_effect=[
            result("1\n"), result("package:/system/priv-app/Phonesky/Phonesky.apk\n")
        ])
        provider = DockerAndroidProvider(runner=runner)
        status = provider.android_status("monkey-android-test-12345678")
        self.assertTrue(status["android_boot_completed"])
        self.assertTrue(status["play_store_installed"])
        self.assertTrue(status["ready"])
        self.assertTrue(status["play_store_ready"])
        self.assertFalse(status["game_ready"])

    def test_android_status_does_not_claim_game_ready_without_play_store(self):
        runner = Mock(side_effect=[result("1\n"), result("")])
        provider = DockerAndroidProvider(runner=runner)
        status = provider.android_status("monkey-android-test-12345678")
        self.assertTrue(status["ready"])
        self.assertFalse(status["game_ready"])

    def test_rejects_malformed_screenshot_data(self):
        runner = Mock(return_value=subprocess.CompletedProcess(
            args=[], returncode=0, stdout=b"not a png", stderr=b""
        ))
        provider = DockerAndroidProvider(runner=runner)
        with self.assertRaises(ProviderError):
            provider.screenshot("monkey-android-test-12345678")

    def test_rejects_screenshot_with_unsafe_dimensions(self):
        png_header = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + struct.pack(">II", 20000, 1920)
        runner = Mock(return_value=subprocess.CompletedProcess(
            args=[], returncode=0, stdout=png_header, stderr=b""
        ))
        provider = DockerAndroidProvider(runner=runner)
        with self.assertRaises(ProviderError):
            provider.screenshot("monkey-android-test-12345678")

    def test_reads_android_display_metrics_for_ui_calibration(self):
        runner = Mock(side_effect=[
            result("Physical size: 1080x1920\${token}"),
            result("Physical density: 420\${token}"),
        ])
        provider = DockerAndroidProvider(runner=runner)
        metrics = provider.display_metrics("monkey-android-test-12345678")
        self.assertEqual(metrics, {
            "width": 1080, "height": 1920, "density_dpi": 420
        })
        self.assertEqual(runner.call_args_list[0].args[0][-3:], ["shell", "wm", "size"])
        self.assertEqual(runner.call_args_list[1].args[0][-3:], ["shell", "wm", "density"])

    def test_rejects_unrecognized_android_display_metrics(self):
        runner = Mock(side_effect=[result("unknown"), result("unknown")])
        provider = DockerAndroidProvider(runner=runner)
        with self.assertRaises(ProviderError):
            provider.display_metrics("monkey-android-test-12345678")

    def test_reads_accessibility_text_and_redacts_editable_fields(self):
        hierarchy = """<?xml version="1.0" encoding="UTF-8"?>
        <hierarchy>
          <node text="Daily Rewards" content-desc="" class="android.widget.TextView"
                password="false" bounds="[10,20][200,60]" />
          <node text="secret@example.com" content-desc="" class="android.widget.EditText"
                password="false" bounds="[10,80][300,120]" />
          <node text="password123" content-desc="" class="android.widget.TextView"
                password="true" bounds="[10,130][300,170]" />
          <node text="" content-desc="Collect" class="android.widget.Button"
                password="false" bounds="[400,800][600,900]" />
        </hierarchy>"""
        runner = Mock(side_effect=[result("UI hierchary dumped"), result(hierarchy)])
        provider = DockerAndroidProvider(runner=runner)
        entries = provider.read_ui_text("monkey-android-test-12345678")
        self.assertEqual([entry["text"] for entry in entries], [
            "Daily Rewards", "Collect"
        ])
        self.assertEqual(runner.call_args_list[0].args[0][-4:], [
            "shell", "uiautomator", "dump", "/sdcard/monkey-window.xml"
        ])
        self.assertEqual(runner.call_args_list[1].args[0][-3:], [
            "exec-out", "cat", "/sdcard/monkey-window.xml"
        ])

    def test_rejects_malformed_accessibility_hierarchy(self):
        runner = Mock(side_effect=[result("dumped"), result("<hierarchy>")])
        provider = DockerAndroidProvider(runner=runner)
        with self.assertRaises(ProviderError):
            provider.read_ui_text("monkey-android-test-12345678")

    def test_types_shell_metacharacters_as_text_without_shell_interpolation(self):
        runner = Mock(return_value=result(""))
        provider = DockerAndroidProvider(runner=runner)
        value = "P@ss;word!#$%"
        provider.type_text("monkey-android-test-12345678", value)
        command = runner.call_args.args[0]
        self.assertEqual(command[1:3], ["exec", "monkey-android-test-12345678"])
        self.assertIn("base64 -d", command[-1])
        self.assertNotIn(value, command[-1])

    def test_rejects_control_characters_and_unsafe_coordinates(self):
        provider = DockerAndroidProvider(runner=Mock())
        with self.assertRaises(ValueError):
            provider.type_text("monkey-android-test-12345678", "line one\nline two")
        with self.assertRaises(ValueError):
            provider.tap("monkey-android-test-12345678", -1, 20)


if __name__ == "__main__":
    unittest.main()
