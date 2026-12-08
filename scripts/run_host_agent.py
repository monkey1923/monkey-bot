"""Run a configured Linux Android host agent."""
from __future__ import annotations

import argparse
import json
import os
import signal
import shutil
import sys
import subprocess
from dataclasses import replace
from pathlib import Path

from app.android_emulator_adapter import AndroidEmulatorAdapter
from app.avd_provisioner import AvdProvisioner
from app.avd_registry import AvdRegistry
from app.emulator_port_registry import EmulatorPortRegistry
from app.host_agent import HostAgent
from app.android_device import AndroidDeviceController
from app.local_screen_api import LocalScreenServer
from app.host_capabilities import probe_host
from app.host_capacity import capacity_from_probe
from app.instance_scheduler import InstanceScheduler
from app.runtime_worker import RuntimeWorker
from app.remote_scheduler import RemoteScheduler


def load_config(path: str) -> dict:
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    required = ("host_id", "scheduler_db")
    missing = [key for key in required if not config.get(key)]
    if missing:
        raise ValueError("Missing configuration fields: " + ", ".join(missing))
    mapping = config.get("avd_for_instance", {})
    if not isinstance(mapping, dict):
        raise ValueError("avd_for_instance must be a JSON object when supplied")
    return config


def find_avdmanager(sdk_root: str | Path | None) -> str | None:
    sdk = Path(sdk_root or Path.home() / "Android" / "Sdk").expanduser()
    candidates = [
        sdk / "cmdline-tools" / "latest" / "bin" / "avdmanager",
        sdk / "tools" / "bin" / "avdmanager",
    ]
    return next((str(path) for path in candidates if path.is_file()), shutil.which("avdmanager"))

def system_image_is_installed(sdkmanager: str, package: str,
                              runner=subprocess.run) -> bool:
    """Check the local SDK package inventory without downloading anything."""
    if not package or not package.strip():
        raise ValueError("system image package is required")
    result = runner(
        [sdkmanager, "--list_installed"],
        capture_output=True, text=True, timeout=30, check=True,
    )
    installed = {
        line.split("|", 1)[0].strip()
        for line in result.stdout.splitlines()
        if "|" in line
    }
    return package.strip() in installed


def load_host_token(config: dict) -> str:
    """Load a host credential from the environment or a private token file."""
    token = os.environ.get("MONKEY_BOT_HOST_TOKEN", "").strip()
    if token:
        return token
    configured = os.environ.get("MONKEY_BOT_HOST_TOKEN_FILE") or config.get("host_token_file")
    if not configured:
        return ""
    path = Path(configured).expanduser()
    try:
        if path.is_symlink():
            raise ValueError("host token file must not be a symbolic link")
        info = path.stat()
        if not path.is_file():
            raise ValueError("host token path is not a regular file")
        if info.st_mode & 0o077:
            raise ValueError("host token file permissions are too broad; run chmod 600")
        values = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                raise ValueError("host token file contains an invalid line")
            key, value = line.split("=", 1)
            if key.strip() in values:
                raise ValueError("host token file contains duplicate keys")
            values[key.strip()] = value.strip().strip('"').strip("'")
        token = values.get("MONKEY_BOT_HOST_TOKEN", "")
    except OSError as exc:
        raise ValueError(f"could not read host token file: {type(exc).__name__}") from exc
    if not token:
        raise ValueError("host token file does not contain MONKEY_BOT_HOST_TOKEN")
    return token


def runtime_capacity_is_schedulable(capacity) -> bool:
    """Require a fully ready probe and at least one schedulable guest slot."""
    return capacity.readiness_status == "ready" and capacity.max_instances > 0

def managed_avd_capacity_ceiling(resource_capacity: int, managed_avd_count: int) -> int:
    """Limit scheduling to writable AVDs owned by this host agent."""
    if resource_capacity < 0 or managed_avd_count < 0:
        raise ValueError("capacity and managed AVD count cannot be negative")
    return min(resource_capacity, managed_avd_count)

def assigned_avd_names(registry) -> set[str]:
    """Return every AVD reserved by a persistent instance."""
    assignments = registry.snapshot()
    names = set()
    for item in assignments:
        name = item.get("avd_name") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name.strip():
            raise ValueError("AVD registry contains an invalid assignment")
        names.add(name.strip())
    return names

def select_managed_avds(installed_avds: list[str], assigned: set[str],
                        target_count: int, name_prefix: str = "monkeybot") -> list[str]:
    """Select a bot-owned pool without hiding persistent assignments."""
    if target_count < 0:
        raise ValueError("avd_pool_size cannot be negative")
    if not name_prefix or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for ch in name_prefix):
        raise ValueError("AVD name prefix contains unsafe characters")
    managed = sorted({name for name in installed_avds
                      if isinstance(name, str) and name.startswith(name_prefix + "_")})
    missing = assigned.difference(managed)
    if missing:
        raise ValueError("assigned AVDs are missing or unmanaged: " + ", ".join(sorted(missing)))
    effective_target = max(target_count, len(assigned))
    selected = sorted(assigned)
    selected.extend(name for name in managed if name not in assigned)
    return selected[:effective_target]


def register_blocked_host(scheduler, capacity, reason: str) -> None:
    """Publish a zero-capacity readiness failure without losing probe blockers."""
    blockers = list(capacity.readiness_blockers)
    if reason and reason not in blockers:
        blockers.append(reason)
    scheduler.register_host(replace(
        capacity,
        cpu_slots=0,
        memory_mb=0,
        storage_mb=0,
        max_instances=0,
        readiness_status="blocked",
        readiness_blockers=tuple(blockers[:30]),
    ))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config/host-agent.example.json")
    parser.add_argument("--check", action="store_true", help="print preflight report and exit")
    args = parser.parse_args()
    config = load_config(args.config)
    workspace = config.get("workspace", ".")
    report = probe_host(
        workspace=workspace,
        sdk_root=config.get("sdk_root"),
        memory_per_guest_gb=float(config.get("memory_per_guest_gb", 1.5)),
        disk_per_guest_gb=float(config.get("disk_per_guest_gb", 4.0)),
    )
    print(json.dumps(report, indent=2), flush=True)
    if args.check:
        return 0 if report.get("runtime_ready") is True else 2

    host_id = str(config["host_id"])
    runtime_platform = str(config.get("platform", "android"))
    registry_path = config.get(
        "avd_registry_db", str(Path(config["scheduler_db"]).with_name("avd-registry.sqlite3"))
    )
    avd_registry = AvdRegistry(registry_path)
    port_registry_path = config.get(
        "emulator_port_registry_db", str(Path(config["scheduler_db"]).with_name("emulator-ports.sqlite3"))
    )
    port_registry = EmulatorPortRegistry(
        port_registry_path,
        first_port=int(config.get("emulator_first_console_port", 5554)),
        last_port=int(config.get("emulator_last_console_port", 65534)),
    )
    avd_names = list(report.get("avds", []))

    # Optional provisioning is opt-in. Only bot-prefixed AVDs enter the
    # managed pool; personal AVDs are never auto-assigned to user instances.
    target_pool = int(config.get("avd_pool_size", 0))
    if target_pool < 0:
        raise ValueError("avd_pool_size cannot be negative")
    avd_prefix = str(config.get("avd_name_prefix", "monkeybot"))
    try:
        assigned_avds = assigned_avd_names(avd_registry)
        managed_count = len([name for name in avd_names if name.startswith(avd_prefix + "_")])
        required_count = max(target_pool, len(assigned_avds))
        if target_pool > 0 and managed_count < required_count:
            disk_bound = int(report.get("planning_assumptions", {}).get("disk_bound", 0))
            if required_count > disk_bound:
                print(
                    f"Requested AVD pool ({required_count}) exceeds the current free-disk planning bound ({disk_bound}).",
                    file=sys.stderr,
                )
                return 2
            avdmanager = find_avdmanager(config.get("sdk_root") or report.get("android_sdk_root"))
            system_image = config.get("system_image_package")
            device_id = config.get("device_id")
            sdkmanager = report.get("sdkmanager_path")
            if not avdmanager or not sdkmanager or not system_image or not device_id:
                print(
                    "AVD pool expansion requested, but avdmanager, sdkmanager, "
                    "system_image_package, and device_id must be configured.",
                    file=sys.stderr,
                )
                return 2
            if not system_image_is_installed(str(sdkmanager), str(system_image)):
                print(
                    f"Android system image is not installed: {system_image}. "
                    "Install it with sdkmanager before requesting AVD pool expansion; "
                    "Monkey Bot will not download SDK packages automatically.",
                    file=sys.stderr,
                )
                return 2
            provisioner = AvdProvisioner(
                avdmanager, system_image, device_id, name_prefix=avd_prefix,
            )
            provisioner.ensure_pool(required_count, avd_names, assigned_avds=assigned_avds)
            report = probe_host(
                workspace=workspace, sdk_root=config.get("sdk_root"),
                memory_per_guest_gb=float(config.get("memory_per_guest_gb", 1.5)),
                disk_per_guest_gb=float(config.get("disk_per_guest_gb", 4.0)),
            )
            avd_names = list(report.get("avds", []))
        # A zero pool size means "use installed bot-managed AVDs", not
        # "allow the adapter to consume personal emulator profiles".
        selection_count = target_pool if target_pool > 0 else managed_count
        avd_names = select_managed_avds(
            avd_names, assigned_avds, selection_count, avd_prefix
        )
    except (OSError, subprocess.SubprocessError, RuntimeError, ValueError, KeyError) as exc:
        print(f"AVD pool configuration failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    adb_path = config.get("adb_path") or report.get("adb_path")
    # Register the probe result before adapter validation. A host missing its
    # emulator, ADB, AVDs, or KVM must still report why it is blocked centrally.
    coordinator_url = config.get("coordinator_url")
    if coordinator_url:
        try:
            api_token = load_host_token(config)
        except ValueError as exc:
            print(f"Host credential error: {exc}", file=sys.stderr)
            return 2
        if not api_token:
            print("Set MONKEY_BOT_HOST_TOKEN or MONKEY_BOT_HOST_TOKEN_FILE (or host_token_file in config). Enroll this host first.", file=sys.stderr)
            return 2
        scheduler = RemoteScheduler(coordinator_url, api_token)
    else:
        scheduler = InstanceScheduler(
            config["scheduler_db"],
            active_limit=int(config.get("active_limit", 160)),
            lease_seconds=int(config.get("lease_seconds", 90)),
            heartbeat_timeout=int(config.get("heartbeat_timeout", 60)),
        )
    initial_capacity = capacity_from_probe(host_id, runtime_platform, report)
    initial_ceiling = min(initial_capacity.max_instances, len(avd_names))
    initial_capacity = replace(
        initial_capacity,
        max_instances=initial_ceiling,
        memory_mb=min(initial_capacity.memory_mb, initial_ceiling * int(float(config.get("memory_per_guest_gb", 1.5)) * 1024)),
        storage_mb=min(initial_capacity.storage_mb, initial_ceiling * int(float(config.get("disk_per_guest_gb", 4.0)) * 1024)),
    )
    scheduler.register_host(initial_capacity)

    # Do not attempt to launch guests on a host that failed any hard readiness
    # gate (including KVM, architecture, RAM, or disk), even if binaries exist.
    if not runtime_capacity_is_schedulable(initial_capacity):
        reason = "; ".join(initial_capacity.readiness_blockers) or "Host readiness requirements are not satisfied"
        register_blocked_host(scheduler, initial_capacity, reason)
        print(f"Android runtime is blocked: {reason}", file=sys.stderr)
        return 2

    adapter_status = {
        "available": bool(report.get("emulator_path") and adb_path
                          and Path(adb_path).is_file() and avd_names),
        "avds": avd_names,
        "reason": "Emulator, ADB executable, or configured AVDs are missing",
    }
    if not adapter_status["available"]:
        reason = adapter_status["reason"]
        register_blocked_host(scheduler, initial_capacity, reason)
        print(f"Android runtime is not ready: {reason}", file=sys.stderr)
        return 2
    adapter = AndroidEmulatorAdapter(
        lambda instance_id: avd_registry.assign(
            instance_id, adapter_status["avds"],
            config.get("avd_for_instance", {}).get(instance_id),
        ),
        emulator_path=report.get("emulator_path"),
        avd_home=config.get("avd_home"),
        adb_path=adb_path,
        serial_for_instance=lambda instance_id: "emulator-" + str(port_registry.assign(
            instance_id, config.get("emulator_console_port_for_instance", {}).get(instance_id)
        )),
        port_for_instance=lambda instance_id: port_registry.assign(
            instance_id, config.get("emulator_console_port_for_instance", {}).get(instance_id),
        ),
        adb_probe_timeout_seconds=float(config.get("adb_probe_timeout_seconds", 5)),
    )
    actual_status = adapter.check()
    if not actual_status.get("available"):
        reason = str(actual_status.get("reason") or "Android adapter self-check failed")
        register_blocked_host(scheduler, initial_capacity, reason)
        print(f"Android runtime is not ready: {reason}", file=sys.stderr)
        return 2


    def capacity_provider():
        fresh_report = probe_host(
            workspace=workspace, sdk_root=config.get("sdk_root"),
            memory_per_guest_gb=float(config.get("memory_per_guest_gb", 1.5)),
            disk_per_guest_gb=float(config.get("disk_per_guest_gb", 4.0)),
        )
        capacity = capacity_from_probe(host_id, runtime_platform, fresh_report)
        # Capacity must be capped by this agent's selected bot-managed pool,
        # never by every AVD installed on the machine (which may include
        # personal devices deliberately excluded from assignment).
        ceiling = managed_avd_capacity_ceiling(capacity.max_instances, len(avd_names))
        return replace(
            capacity,
            max_instances=ceiling,
            memory_mb=min(capacity.memory_mb, ceiling * int(float(config.get("memory_per_guest_gb", 1.5)) * 1024)),
            storage_mb=min(capacity.storage_mb, ceiling * int(float(config.get("disk_per_guest_gb", 4.0)) * 1024)),
        )

    worker = RuntimeWorker(
        scheduler, adapter, host_id, runtime_platform,
        health_check_interval_seconds=float(config.get("health_check_interval_seconds", 60)),
        max_health_checks_per_tick=int(config.get("max_health_checks_per_tick", 4)),
        max_consecutive_health_failures=int(config.get("max_consecutive_health_failures", 3)),
        startup_timeout_seconds=float(config.get("startup_timeout_seconds", 300)),
    )

    # A single lease-guarded capture service feeds the remote relay and, when
    # separately enabled, the localhost-only preview endpoint.
    screen_server = None
    screen_token = os.environ.get("MONKEY_BOT_LOCAL_SCREEN_TOKEN", "")
    capture_service = None
    if coordinator_url or screen_token:
        device_controller = AndroidDeviceController(
            serial_for_instance=lambda instance_id: f"emulator-{port_registry.assign(instance_id)}",
            adb_path=config.get("adb_path") or report.get("adb_path"),
        )
        from app.screen_capture_service import ScreenCaptureService
        capture_service = ScreenCaptureService(worker.android_session(device_controller))

    agent = HostAgent(
        worker, capacity_provider, float(config.get("poll_seconds", 5)),
        screen_capture_service=capture_service if coordinator_url else None,
    )

    if screen_token and capture_service is not None:
        screen_server = LocalScreenServer(
            capture_service,
            screen_token=screen_token,
            host=str(config.get("screen_api_host", "127.0.0.1")),
            port=int(config.get("screen_api_port", 8765)),
        )
        screen_server.start()

    def request_stop(_signum, _frame):
        agent.stop()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    try:
        agent.run_forever()
    finally:
        if screen_server is not None:
            screen_server.stop()
        stopped = worker.stop_all()
        print(json.dumps({
            "shutdown_stopped_instances": stopped,
            "avd_assignments": avd_registry.snapshot(),
            "emulator_port_assignments": port_registry.snapshot(),
        }), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
