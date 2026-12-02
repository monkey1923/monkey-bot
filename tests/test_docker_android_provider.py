import subprocess
import unittest
from unittest.mock import Mock, patch

from app.docker_android_provider import DockerAndroidProvider
from app.providers import ProviderError


def result(stdout=""):
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")


class DockerAndroidProviderTests(unittest.TestCase):
    @patch("app.docker_android_provider.os.path.exists", return_value=True)
    def test_provision_uses_kvm_and_persistent_volume_without_publishing_ports(self, _exists):
        runner = Mock(side_effect=[result("volume-id\n"), result("container-id\n")])
        provider = DockerAndroidProvider(runner=runner)
        created = provider.provision(name="THC Nest 01", region="local")

        self.assertEqual(created.provider, "docker-android")
        self.assertEqual(created.state, "created")
        self.assertFalse(created.simulated)
        self.assertTrue(created.external_id.startswith("monkey-android-thc-nest-01-"))
        volume_command = runner.call_args_list[0].args[0]
        container_command = runner.call_args_list[1].args[0]
        self.assertEqual(volume_command[1:3], ["volume", "create"])
        self.assertIn("--device", container_command)
        self.assertIn("/dev/kvm", container_command)
        self.assertIn("--volume", container_command)
        self.assertTrue(any(
            item.endswith(":/home/androidusr") for item in container_command
        ))
        self.assertNotIn("-p", container_command)
        self.assertNotIn("--publish", container_command)

    @patch("app.docker_android_provider.os.path.exists", return_value=True)
    def test_start_and_stop_report_provider_state_without_claiming_runtime(self, _exists):
        runner = Mock(side_effect=[
            result("container-id\n"), result("running\n"),
            result("container-id\n"), result("exited\n"),
        ])
        provider = DockerAndroidProvider(runner=runner)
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

    def test_rejects_invalid_container_identifier(self):
        provider = DockerAndroidProvider(runner=Mock())
        with self.assertRaises(ProviderError):
            provider.get_instance("bad;docker-rm")

    @patch("app.docker_android_provider.os.path.exists", return_value=True)
    def test_removes_volume_if_container_creation_fails(self, _exists):
        failure = subprocess.CalledProcessError(
            1, ["docker", "create"], stderr="image unavailable"
        )
        runner = Mock(side_effect=[result("volume-id"), failure, result("")])
        provider = DockerAndroidProvider(runner=runner)
        with self.assertRaises(ProviderError):
            provider.provision(name="test")
        self.assertEqual(runner.call_count, 3)
        self.assertEqual(runner.call_args_list[-1].args[0][1:3], ["volume", "rm"])


if __name__ == "__main__":
    unittest.main()
