"""Self-hosted Docker Android provider using persistent Docker volumes.

This adapter controls emulator containers on a Linux Docker host. It does not
connect physical phones to the Chromebook. The host must have Docker and KVM.
The selected image must be tested separately for Google Play Services and
Ant Legion compatibility before being treated as a game-ready environment.
"""
from __future__ import annotations

import os
import re
import shutil
import struct
import time
import uuid
import base64
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable
from uuid import uuid4

from .providers import ProviderCapabilities, ProviderError, ProviderInstance


def _host_capacity_blockers() -> list[str]:
    """Return resource blockers before creating a persistent emulator container.

    These conservative minimums are a safety floor for one emulator, not a
    promise that a host can run any particular number of instances.
    """
    blockers: list[str] = []
    try:
        meminfo = Path("/proc/meminfo").read_text()
        available_kib = next(
            int(line.split()[1]) for line in meminfo.splitlines()
            if line.startswith("MemAvailable:")
        )
        available_gib = available_kib / 1024 / 1024
        if available_gib < 4:
            blockers.append(
                f"Only {available_gib:.2f} GiB RAM is available; at least 4 GiB is required for one emulator"
            )
    except (OSError, StopIteration, ValueError):
        blockers.append("Unable to verify available host memory")

    try:
        free_gib = shutil.disk_usage(Path.home()).free / 1024**3
        if free_gib < 20:
            blockers.append(
                f"Only {free_gib:.1f} GiB disk space is free; at least 20 GiB is required"
            )
    except OSError:
        blockers.append("Unable to verify free disk space")
    return blockers


class DockerAndroidProvider:
    name = "docker-android"
    capabilities = ProviderCapabilities(
        persistent_instances=True,
        start_stop=True,
        snapshots=False,
        maximum_instances=None,
    )

    def __init__(
        self,
        *,
        image: str | None = None,
        docker_binary: str = "docker",
        device_profile: str | None = None,
        kvm_device: str = "/dev/kvm",
        max_instances: int | None = None,
        docker_context: str | None = None,
        provider_name: str | None = None,
        boot_timeout_seconds: int | None = None,
        boot_poll_interval_seconds: float = 5,
        runner: Callable = subprocess.run,
    ) -> None:
        self.image = image or os.getenv(
            "MONKEY_BOT_ANDROID_IMAGE", "budtmo/docker-android:emulator_playstore_14.0"
        )
        self.docker_binary = docker_binary
        self.docker_context = docker_context.strip() if docker_context else None
        self.name = provider_name or type(self).name
        if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", self.name):
            raise ValueError("provider_name must contain only letters, numbers, dots, underscores, or hyphens")
        if self.docker_context and not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", self.docker_context):
            raise ValueError("docker_context must be a valid Docker context name")
        self.device_profile = device_profile or os.getenv(
            "MONKEY_BOT_ANDROID_DEVICE_PROFILE", "Samsung Galaxy S10"
        )
        self.kvm_device = kvm_device
        configured_limit = os.getenv("MONKEY_BOT_DOCKER_MAX_INSTANCES", "4")
        try:
            env_limit = int(configured_limit)
        except ValueError as exc:
            raise ValueError("MONKEY_BOT_DOCKER_MAX_INSTANCES must be a positive integer") from exc
        self.max_instances = max_instances if max_instances is not None else env_limit
        if not isinstance(self.max_instances, int) or self.max_instances < 1:
            raise ValueError("max_instances must be a positive integer")
        configured_boot_timeout = os.getenv("MONKEY_BOT_ANDROID_BOOT_TIMEOUT_SECONDS", "180")
        try:
            self.boot_timeout_seconds = (
                int(configured_boot_timeout) if boot_timeout_seconds is None
                else boot_timeout_seconds
            )
        except ValueError as exc:
            raise ValueError("MONKEY_BOT_ANDROID_BOOT_TIMEOUT_SECONDS must be an integer") from exc
        if not 1 <= self.boot_timeout_seconds <= 900:
            raise ValueError("Android boot timeout must be between 1 and 900 seconds")
        if not isinstance(boot_poll_interval_seconds, (int, float)) or not 0.1 <= boot_poll_interval_seconds <= 30:
            raise ValueError("Android boot poll interval must be between 0.1 and 30 seconds")
        self.boot_poll_interval_seconds = float(boot_poll_interval_seconds)
        self.runner = runner
        self.capabilities = ProviderCapabilities(
            persistent_instances=True,
            start_stop=True,
            snapshots=False,
            maximum_instances=self.max_instances,
        )

    def host_status(self) -> dict:
        """Return live host preflight facts; this is not a multi-emulator capacity estimate."""
        # Docker contexts can target a remote daemon: local /dev/kvm, RAM, and
        # disk values must never be misreported as facts about that remote host.
        kvm_exists = os.path.exists(self.kvm_device) if not self.docker_context else None
        kvm_accessible = (
            kvm_exists and os.access(self.kvm_device, os.R_OK | os.W_OK)
            if not self.docker_context else None
        )
        blockers = _host_capacity_blockers() if not self.docker_context else []
        managed_count = None
        try:
            managed_count = self._managed_container_count()
        except ProviderError as exc:
            blockers.append(f"Unable to verify existing managed emulator count: {exc}")
        available_memory_gib = None
        try:
            if self.docker_context:
                raise OSError("remote host memory is not read from local /proc")
            meminfo = Path("/proc/meminfo").read_text()
            available_kib = next(
                int(line.split()[1]) for line in meminfo.splitlines()
                if line.startswith("MemAvailable:")
            )
            available_memory_gib = round(available_kib / 1024 / 1024, 2)
        except (OSError, StopIteration, ValueError):
            pass
        free_disk_gib = None
        try:
            if self.docker_context:
                raise OSError("remote host disk is not read from local filesystem")
            free_disk_gib = round(shutil.disk_usage(Path.home()).free / 1024**3, 2)
        except OSError:
            pass
        if not self.docker_context:
            if not kvm_exists:
                blockers.append(f"KVM device '{self.kvm_device}' is unavailable")
            elif not kvm_accessible:
                blockers.append(f"KVM device '{self.kvm_device}' is not readable and writable")

        docker_available = False
        docker_server_version = None
        docker_error = None
        try:
            result = self._run(["info", "--format", "{{.ServerVersion}}"])
            docker_server_version = result.stdout.strip() or None
            docker_available = bool(docker_server_version)
            if not docker_available:
                docker_error = "Docker returned no server version"
        except ProviderError as exc:
            docker_error = str(exc)

        return {
            "provider": self.name,
            "docker_available": docker_available,
            "docker_server_version": docker_server_version,
            "kvm_exists": kvm_exists,
            "kvm_accessible": kvm_accessible,
            "logical_cpu_count": os.cpu_count(),
            "available_memory_gib": available_memory_gib,
            "free_disk_gib": free_disk_gib,
            "managed_emulator_count": managed_count,
            "configured_instance_limit": self.max_instances,
            "remaining_instance_slots": (
                max(0, self.max_instances - managed_count)
                if managed_count is not None else None
            ),
            "single_emulator_preflight_passed": (
                docker_available and not blockers
                and (not self.docker_context or kvm_accessible is True)
            ),
            "blockers": blockers,
            "docker_error": docker_error,
            "docker_context": self.docker_context,
            "capacity_note": (
                "Passing this preflight only clears minimum checks for one emulator. "
                "It does not establish safe concurrency or 160-instance capacity. "
                + (
                    "This is a remote Docker context; KVM and host resources are not "
                    "verified locally and are validated only when provisioning."
                    if self.docker_context else ""
                )
            ),
        }

    def provision(
        self, *, name: str, region: str | None = None, instance_id: str | None = None
    ) -> ProviderInstance:
        if not name.strip():
            raise ValueError("Instance name must not be blank")
        if instance_id is not None:
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", instance_id):
                raise ValueError("instance_id must be a valid stable identifier")
            identity = uuid.uuid5(
                uuid.NAMESPACE_URL, f"monkey-bot:{self.name}:{instance_id}"
            ).hex[:24]
            external_id = f"monkey-android-{identity}"
            existing = self._find_managed_instance(instance_id)
            if existing is not None:
                return existing
        else:
            slug = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")[:32] or "instance"
            external_id = f"monkey-android-{slug}-{uuid4().hex[:8]}"

        # Apply creation-only host checks after recovery lookup: a full or
        # temporarily resource-constrained host must still recover a container
        # that already exists and has passed ownership/storage verification.
        if not self.docker_context:
            if not os.path.exists(self.kvm_device):
                raise ProviderError(
                    f"KVM device '{self.kvm_device}' is unavailable on this host"
                )
            if not os.access(self.kvm_device, os.R_OK | os.W_OK):
                raise ProviderError(
                    f"KVM device '{self.kvm_device}' is not readable and writable by the Docker host process"
                )
        blockers = _host_capacity_blockers() if not self.docker_context else []
        if blockers:
            raise ProviderError(
                "Host is not ready to provision an Android emulator: "
                + "; ".join(blockers)
            )
        managed_count = self._managed_container_count()
        if managed_count >= self.max_instances:
            raise ProviderError(
                f"Host emulator limit reached ({managed_count}/{self.max_instances}); "
                "register another host or raise the limit after capacity testing"
            )
        volume_name = f"{external_id}-data"

        self._ensure_managed_volume(volume_name, instance_id)
        # Do not delete the volume when container creation reports an error:
        # a timeout can mean Docker created the container but the response was
        # lost. Keeping deterministic storage makes a retry recoverable and
        # avoids destroying data mounted by a possibly-created container.
        self._run([
            "create",
            "--name", external_id,
            "--restart", "unless-stopped",
            "--label", "com.monkey-bot.managed=true",
            *(["--label", f"com.monkey-bot.instance-id={instance_id}"] if instance_id else []),
            "--label", f"com.monkey-bot.volume={volume_name}",
            "--device", self.kvm_device,
            "--shm-size", "2g",
            "--env", f"EMULATOR_DEVICE={self.device_profile}",
            "--env", "WEB_VNC=true",
            "--volume", f"{volume_name}:/home/androidusr",
            self.image,
        ])
        return ProviderInstance(
            provider=self.name,
            external_id=external_id,
            state="created",
            region=region,
            endpoint=f"docker://{external_id}",
            simulated=False,
        )

    def start(self, external_id: str) -> ProviderInstance:
        self._validate_id(external_id)
        self._run(["start", external_id])
        self.wait_for_android_boot(external_id)
        return self.get_instance(external_id)

    def android_status(self, external_id: str) -> dict:
        """Read Android boot and Play Store readiness from inside the container."""
        self._validate_id(external_id)
        boot = self._run([
            "exec", external_id, "adb", "shell", "getprop", "sys.boot_completed"
        ]).stdout.strip()
        play_store = self._run([
            "exec", external_id, "adb", "shell", "pm", "path", "com.android.vending"
        ]).stdout.strip()
        booted = boot == "1"
        store_installed = play_store.startswith("package:")
        return {
            "container_id": external_id,
            "android_boot_completed": booted,
            "play_store_installed": store_installed,
            "ready": booted,
            "play_store_ready": booted and store_installed,
            "game_ready": False,
            "note": (
                "Android is booted; Play Store presence is not proof of certification, "
                "sign-in, game installation, or game compatibility. Game readiness "
                "remains false until the game itself is installed and verified."
            ),
        }

    def wait_for_android_boot(self, external_id: str) -> dict:
        """Wait for Android framework boot, not merely Docker container startup."""
        self._validate_id(external_id)
        deadline = time.monotonic() + self.boot_timeout_seconds
        last_error = "Android boot has not completed"
        while True:
            try:
                status = self.android_status(external_id)
                if status["android_boot_completed"]:
                    return status
                last_error = "Android property sys.boot_completed is not 1"
            except ProviderError as exc:
                last_error = str(exc)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProviderError(
                    f"Android did not finish booting within {self.boot_timeout_seconds} seconds: {last_error}"
                )
            time.sleep(min(self.boot_poll_interval_seconds, remaining))

    def restart(self, external_id: str) -> ProviderInstance:
        """Restart a stopped or unresponsive container without deleting its data volume."""
        self._validate_id(external_id)
        self._run(["restart", "--time", "30", external_id])
        self.wait_for_android_boot(external_id)
        return self.get_instance(external_id)

    def stop(self, external_id: str) -> ProviderInstance:
        self._validate_id(external_id)
        self._run(["stop", external_id])
        return self.get_instance(external_id)

    def _ensure_managed_volume(self, volume_name: str, instance_id: str | None) -> None:
        """Create or verify deterministic storage before attaching it to an emulator."""
        self._run([
            "volume", "create",
            "--label", "com.monkey-bot.managed=true",
            *(["--label", f"com.monkey-bot.instance-id={instance_id}"] if instance_id else []),
            volume_name,
        ])
        # Docker volume create is idempotent: an existing volume is returned
        # unchanged, including its labels. Verify ownership before mounting it.
        labels = self._run([
            "volume", "inspect", "--format",
            '{{index .Labels "com.monkey-bot.managed"}}|{{index .Labels "com.monkey-bot.instance-id"}}',
            volume_name,
        ]).stdout.strip()
        expected = f"true|{instance_id or '<no value>'}"
        if labels != expected:
            raise ProviderError(
                "Docker volume ownership labels failed verification before attachment; "
                "manual reconciliation required"
            )

    def _find_managed_instance(self, instance_id: str) -> ProviderInstance | None:
        """Find an existing container by stable Monkey Bot instance identity."""
        result = self._run([
            "ps", "--all", "--filter", "label=com.monkey-bot.managed=true",
            "--filter", f"label=com.monkey-bot.instance-id={instance_id}",
            "--format", "{{.Names}}",
        ])
        matches = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        if len(matches) > 1:
            raise ProviderError(
                f"Multiple Docker containers claim Monkey Bot instance '{instance_id}'; manual reconciliation required"
            )
        if not matches:
            return None
        external_id = matches[0]
        self._validate_id(external_id)
        expected_volume = f"{external_id}-data"
        verified = self._run([
            "inspect", "--format",
            "{{.Name}}|{{index .Config.Labels \"com.monkey-bot.instance-id\"}}|{{index .Config.Labels \"com.monkey-bot.managed\"}}|{{index .Config.Labels \"com.monkey-bot.volume\"}}",
            external_id,
        ]).stdout.strip().lstrip("/")
        expected = f"{external_id}|{instance_id}|true|{expected_volume}"
        if verified != expected:
            raise ProviderError(
                "Docker container name or ownership labels failed verification; manual reconciliation required"
            )
        mounts = self._run([
            "inspect", "--format",
            "{{range .Mounts}}{{.Name}}:{{.Destination}} {{end}}",
            external_id,
        ]).stdout.strip().split()
        if f"{expected_volume}:/home/androidusr" not in mounts:
            raise ProviderError(
                "Docker persistent data volume failed verification; manual reconciliation required"
            )
        volume_labels = self._run([
            "volume", "inspect", "--format",
            '{{index .Labels "com.monkey-bot.managed"}}|{{index .Labels "com.monkey-bot.instance-id"}}',
            expected_volume,
        ]).stdout.strip()
        if volume_labels != f"true|{instance_id}":
            raise ProviderError(
                "Docker volume ownership labels failed verification; manual reconciliation required"
            )
        return self.get_instance(external_id)

    def find_instance(self, instance_id: str) -> ProviderInstance | None:
        """Public, read-only recovery lookup for an instance's managed container."""
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", instance_id):
            raise ValueError("instance_id must be a valid stable identifier")
        return self._find_managed_instance(instance_id)

    def get_instance(self, external_id: str) -> ProviderInstance:
        self._validate_id(external_id)
        result = self._run([
            "inspect", "--format", "{{.State.Status}}", external_id
        ])
        state = result.stdout.strip().lower()
        if not state:
            raise ProviderError(f"Docker returned no state for '{external_id}'")
        return ProviderInstance(
            provider=self.name,
            external_id=external_id,
            state=state,
            endpoint=f"docker://{external_id}",
            simulated=False,
        )

    def tap(self, external_id: str, x: int, y: int) -> None:
        self._validate_coordinate(x)
        self._validate_coordinate(y)
        self._adb(external_id, ["shell", "input", "tap", str(x), str(y)])

    def swipe(
        self, external_id: str, x1: int, y1: int, x2: int, y2: int,
        duration_ms: int = 400,
    ) -> None:
        for coordinate in (x1, y1, x2, y2):
            self._validate_coordinate(coordinate)
        if not 50 <= duration_ms <= 60000:
            raise ValueError("Swipe duration must be between 50 and 60000 ms")
        self._adb(external_id, [
            "shell", "input", "swipe", str(x1), str(y1), str(x2), str(y2),
            str(duration_ms),
        ])

    def press_key(self, external_id: str, keycode: int) -> None:
        if not isinstance(keycode, int) or not 0 <= keycode <= 300:
            raise ValueError("Android keycode must be an integer between 0 and 300")
        self._adb(external_id, ["shell", "input", "keyevent", str(keycode)])

    def type_text(self, external_id: str, value: str) -> None:
        # Base64 keeps shell metacharacters in operator-entered text from
        # becoming remote shell syntax. Android input uses %s for spaces.
        if (
            not isinstance(value, str) or not value or len(value) > 256
            or any(ord(character) < 32 or ord(character) == 127 for character in value)
        ):
            raise ValueError("Text must be 1–256 printable characters")
        encoded = base64.b64encode(
            value.replace(" ", "%s").encode("utf-8")
        ).decode("ascii")
        command = (
            "input text \"$(printf '%s' '" + encoded + "' | base64 -d)\""
        )
        self._adb(external_id, ["shell", "sh", "-c", command])

    def install_apk(self, external_id: str, apk_path: str | Path) -> dict:
        """Install an operator-supplied APK through the selected Docker context."""
        self._validate_id(external_id)
        source = Path(apk_path)
        if not source.is_file() or source.suffix.lower() != ".apk":
            raise ValueError("APK installation requires an existing .apk file")
        size = source.stat().st_size
        if size <= 0 or size > 200 * 1024 * 1024:
            raise ValueError("APK must be between 1 byte and 200 MiB")
        remote_path = f"/tmp/monkey-bot-{uuid.uuid4().hex}.apk"
        try:
            self._run(["cp", str(source), f"{external_id}:{remote_path}"])
            result = self._run(["exec", external_id, "adb", "install", "-r", remote_path])
            return {"installed": True, "output": result.stdout.strip()[:1000]}
        finally:
            try:
                self._run(["exec", external_id, "rm", "-f", remote_path])
            except ProviderError:
                pass

    def verify_app_installed(self, external_id: str, package_name: str) -> dict:
        """Verify an installed Android package via Package Manager.

        This checks package presence only; it does not prove sign-in, licensing,
        game launch success, or account readiness.
        """
        self._validate_id(external_id)
        if not re.fullmatch(r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+", package_name):
            raise ValueError("Invalid Android package name")
        result = self._run([
            "exec", external_id, "adb", "shell", "pm", "path", package_name
        ])
        installed = any(
            line.strip().startswith("package:")
            for line in result.stdout.splitlines()
        )
        return {
            "package_name": package_name,
            "installed": installed,
            "verified": installed,
            "note": (
                "Package Manager confirmed the package is present."
                if installed else
                "Package Manager did not report this package as installed."
            ),
        }

    def launch_app(self, external_id: str, package_name: str) -> None:
        """Launch only after Package Manager confirms the exact package exists."""
        self._validate_id(external_id)
        parts = package_name.split(".") if isinstance(package_name, str) else []
        if len(parts) < 2 or any(
            not re.fullmatch(r"[A-Za-z0-9_]+", part) for part in parts
        ):
            raise ValueError("Invalid Android package name")
        verification = self.verify_app_installed(external_id, package_name)
        if not verification["installed"]:
            raise ProviderError(
                f"Cannot launch {package_name}: Android Package Manager does not report it installed"
            )
        self._adb(external_id, ["shell", "monkey", "-p", package_name, "1"])

    def display_metrics(self, external_id: str) -> dict[str, int]:
        """Read the active Android display size and density for UI calibration."""
        self._validate_id(external_id)
        size_result = self._run([
            "exec", external_id, "adb", "shell", "wm", "size"
        ])
        density_result = self._run([
            "exec", external_id, "adb", "shell", "wm", "density"
        ])
        size_match = re.search(r"(?:Override size|Physical size):\s*(\d+)x(\d+)", size_result.stdout)
        density_match = re.search(r"(?:Override density|Physical density):\s*(\d+)", density_result.stdout)
        if not size_match or not density_match:
            raise ProviderError("Android returned unrecognized display metrics")
        width, height = (int(value) for value in size_match.groups())
        density = int(density_match.group(1))
        if not 1 <= width <= 10000 or not 1 <= height <= 10000 or not 1 <= density <= 2000:
            raise ProviderError("Android returned display metrics outside safe bounds")
        return {"width": width, "height": height, "density_dpi": density}

    def read_ui_text(self, external_id: str) -> list[dict[str, str]]:
        """Read visible accessibility text, omitting editable/password fields.

        Some games render their interface outside Android's accessibility tree.
        An empty result is valid and must not be treated as proof of a screen.
        """
        self._validate_id(external_id)
        self._adb(external_id, [
            "shell", "uiautomator", "dump", "/sdcard/monkey-window.xml"
        ])
        result = self._run([
            "exec", external_id, "adb", "exec-out", "cat",
            "/sdcard/monkey-window.xml",
        ])
        xml_text = result.stdout
        if not xml_text or len(xml_text) > 4 * 1024 * 1024:
            raise ProviderError("Android UI hierarchy is empty or exceeds 4 MiB")
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError as exc:
            raise ProviderError("Android returned malformed UI hierarchy XML") from exc

        entries: list[dict[str, str]] = []
        for node in root.iter("node"):
            if node.attrib.get("password", "false").lower() == "true":
                continue
            class_name = node.attrib.get("class", "")
            if "edittext" in class_name.casefold():
                continue
            value = (node.attrib.get("text") or node.attrib.get("content-desc") or "").strip()
            if not value:
                continue
            bounds = node.attrib.get("bounds", "")
            if len(value) > 500 or len(bounds) > 80:
                continue
            entries.append({"text": value, "bounds": bounds})
            if len(entries) >= 500:
                break
        return entries

    def screenshot(self, external_id: str) -> bytes:
        self._validate_id(external_id)
        try:
            result = self._run([
                "exec", external_id, "adb", "exec-out", "screencap", "-p"
            ], text=False)
        except FileNotFoundError as exc:
            raise ProviderError("Docker CLI is not installed on this host") from exc
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or b"").decode("utf-8", errors="replace").strip()
            raise ProviderError(f"Android screenshot failed: {detail[:500]}") from exc
        except subprocess.TimeoutExpired as exc:
            raise ProviderError("Android screenshot timed out") from exc
        image = result.stdout
        if not image:
            raise ProviderError("Android screenshot returned no image data")
        if len(image) > 32 * 1024 * 1024:
            raise ProviderError("Android screenshot exceeds the 32 MiB safety limit")
        if len(image) < 24 or image[:8] != b"\x89PNG\r\n\x1a\n" or image[12:16] != b"IHDR":
            raise ProviderError("Android screenshot is not a valid PNG image")
        width, height = struct.unpack(">II", image[16:24])
        if not 1 <= width <= 10000 or not 1 <= height <= 10000:
            raise ProviderError("Android screenshot dimensions are outside safe bounds")
        return image

    def _adb(self, external_id: str, arguments: list[str]) -> None:
        self._validate_id(external_id)
        self._run(["exec", external_id, "adb", *arguments])

    @staticmethod
    def _validate_coordinate(value: int) -> None:
        if not isinstance(value, int) or not 0 <= value <= 10000:
            raise ValueError("Screen coordinates must be integers between 0 and 10000")

    def _managed_container_count(self) -> int:
        """Count all managed containers, including stopped ones, to protect host capacity."""
        result = self._run([
            "ps", "--all", "--filter", "label=com.monkey-bot.managed=true",
            "--format", "{{.ID}}",
        ])
        return sum(1 for line in result.stdout.splitlines() if line.strip())

    def _run(self, arguments: list[str], *, text: bool = True):
        try:
            command = [self.docker_binary]
            if self.docker_context:
                command.extend(["--context", self.docker_context])
            command.extend(arguments)
            result = self.runner(
                command,
                check=True,
                capture_output=True,
                text=text,
                timeout=120,
            )
        except FileNotFoundError as exc:
            raise ProviderError("Docker CLI is not installed on this host") from exc
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or exc.stdout or "unknown Docker error").strip()
            raise ProviderError(f"Docker command failed: {detail[:500]}") from exc
        except subprocess.TimeoutExpired as exc:
            raise ProviderError("Docker command timed out") from exc
        return result

    @staticmethod
    def _validate_id(external_id: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", external_id):
            raise ProviderError("Invalid Docker container identifier")
