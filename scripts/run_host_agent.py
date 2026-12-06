"""Run a configured Linux Android host agent."""
from __future__ import annotations

import argparse
import json
import signal
import sys
from dataclasses import replace
from pathlib import Path

from app.android_emulator_adapter import AndroidEmulatorAdapter
from app.avd_registry import AvdRegistry
from app.host_agent import HostAgent
from app.host_capabilities import probe_host
from app.host_capacity import capacity_from_probe
from app.instance_scheduler import InstanceScheduler
from app.runtime_worker import RuntimeWorker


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
        return 0 if report.get("emulator_path") and report.get("avds") else 2

    host_id = str(config["host_id"])
    runtime_platform = str(config.get("platform", "android"))
    adapter = AndroidEmulatorAdapter(
        lambda instance_id: avd_registry.assign(
            instance_id,
            adapter_status["avds"],
            config.get("avd_for_instance", {}).get(instance_id),
        ),
        emulator_path=report.get("emulator_path"),
        avd_home=config.get("avd_home"),
    )
    adapter_status = adapter.check()
    if not adapter_status.get("available"):
        print(f"Android runtime is not ready: {adapter_status.get('reason')}", file=sys.stderr)
        return 2

    registry_path = config.get(
        "avd_registry_db", str(Path(config["scheduler_db"]).with_name("avd-registry.sqlite3"))
    )
    avd_registry = AvdRegistry(registry_path)
    scheduler = InstanceScheduler(
        config["scheduler_db"],
        active_limit=int(config.get("active_limit", 160)),
        lease_seconds=int(config.get("lease_seconds", 90)),
        heartbeat_timeout=int(config.get("heartbeat_timeout", 60)),
    )

    def capacity_provider():
        fresh_report = probe_host(
            workspace=workspace,
            sdk_root=config.get("sdk_root"),
            memory_per_guest_gb=float(config.get("memory_per_guest_gb", 1.5)),
            disk_per_guest_gb=float(config.get("disk_per_guest_gb", 4.0)),
        )
        capacity = capacity_from_probe(host_id, runtime_platform, fresh_report)
        # Each existing AVD is a single writable guest profile. Never schedule
        # more guests than this host has distinct AVDs provisioned for it.
        avd_count = len(fresh_report.get("avds", []))
        ceiling = min(capacity.max_instances, avd_count)
        return replace(
            capacity,
            max_instances=ceiling,
            memory_mb=min(capacity.memory_mb, ceiling * int(float(config.get("memory_per_guest_gb", 1.5)) * 1024)),
            storage_mb=min(capacity.storage_mb, ceiling * int(float(config.get("disk_per_guest_gb", 4.0)) * 1024)),
        )

    worker = RuntimeWorker(scheduler, adapter, host_id, runtime_platform)
    agent = HostAgent(worker, capacity_provider, float(config.get("poll_seconds", 5)))

    def request_stop(_signum, _frame):
        agent.stop()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    try:
        agent.run_forever()
    finally:
        stopped = worker.stop_all()
        print(json.dumps({
            "shutdown_stopped_instances": stopped,
            "avd_assignments": avd_registry.snapshot(),
        }), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
