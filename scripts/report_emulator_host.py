#!/usr/bin/env python3
"""Report Linux Docker/KVM emulator-host health to the Monkey Bot control plane.

Run on each Linux emulator host, not on the Chromebook/mobile dashboard client.
The API bearer token is sent only to an HTTPS control-plane URL (localhost is
allowed for development). No game/account credentials are collected.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def _command(args: list[str], timeout: int = 8) -> tuple[bool, str]:
    try:
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return False, ""
    return result.returncode == 0, result.stdout.strip()


def collect_metrics(provider_name: str) -> dict:
    """Collect host facts without modifying Docker or emulator state."""
    cpu_count = os.cpu_count()
    memory_total = memory_available = None
    try:
        values = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, value = line.split(":", 1)
            values[key] = int(value.strip().split()[0])
        memory_total = values.get("MemTotal")
        memory_available = values.get("MemAvailable")
    except (OSError, ValueError, IndexError):
        pass

    disk_total = disk_available = None
    try:
        usage = shutil.disk_usage(Path.home())
        disk_total = usage.total // (1024 * 1024)
        disk_available = usage.free // (1024 * 1024)
    except OSError:
        pass

    docker_ok, docker_version = _command(["docker", "info", "--format", "{{.ServerVersion}}"])
    count_ok, container_ids = _command([
        "docker", "ps", "-aq", "--filter", "label=com.monkey-bot.managed=true"
    ])
    active_containers = len([line for line in container_ids.splitlines() if line]) if count_ok else 0
    kvm_path = Path("/dev/kvm")
    kvm_available = kvm_path.exists() and os.access(kvm_path, os.R_OK | os.W_OK)
    status = "online" if docker_ok and count_ok and kvm_available else "degraded"
    return {
        "provider_name": provider_name,
        "status": status,
        "cpu_count": cpu_count,
        "memory_total_mb": memory_total // 1024 if memory_total is not None else None,
        "memory_available_mb": memory_available // 1024 if memory_available is not None else None,
        "disk_total_mb": disk_total,
        "disk_available_mb": disk_available,
        "kvm_available": bool(kvm_available),
        "docker_available": bool(docker_ok and count_ok),
        "active_containers": active_containers,
        "details": {
            "architecture": platform.machine(),
            "platform": platform.platform(),
            "docker_server_version": docker_version if docker_ok else None,
            "container_count_verified": bool(count_ok),
            "host_agent": "monkey-bot-host-agent-v1",
        },
    }


def send_heartbeat(control_plane: str, token: str, payload: dict, timeout: int = 10) -> dict:
    base = control_plane.rstrip("/")
    if not base.startswith("https://") and not base.startswith("http://127.0.0.1") and not base.startswith("http://localhost"):
        raise ValueError("Control-plane URL must use HTTPS (HTTP is allowed only for localhost)")
    request = Request(
        base + "/api/provider-hosts/heartbeat",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError) as exc:
        raise RuntimeError(f"Host heartbeat failed: {exc}") from exc


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="send one heartbeat and exit")
    parser.add_argument("--interval", type=int, default=30, help="heartbeat interval in seconds (minimum 10)")
    args = parser.parse_args()
    if args.interval < 10:
        parser.error("--interval must be at least 10 seconds")
    control_plane = os.getenv("MONKEY_BOT_CONTROL_PLANE_URL", "").strip()
    token = os.getenv("MONKEY_BOT_API_TOKEN", "")
    provider_name = os.getenv("MONKEY_BOT_PROVIDER_NAME", "").strip()
    if not control_plane or not token or not provider_name:
        parser.error("Set MONKEY_BOT_CONTROL_PLANE_URL, MONKEY_BOT_API_TOKEN, and MONKEY_BOT_PROVIDER_NAME")
    while True:
        payload = collect_metrics(provider_name)
        result = send_heartbeat(control_plane, token, payload)
        print(json.dumps(result), flush=True)
        if args.once:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
