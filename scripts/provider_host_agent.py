#!/usr/bin/env python3
"""Read-only Linux Docker/KVM host reporter for Monkey Bot.

Sends one resource heartbeat to the API. It does not provision, start, stop,
or control Android containers. Run periodically with a service manager/cron.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


def _meminfo_mb() -> tuple[int | None, int | None]:
    try:
        values = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            if key in {"MemTotal", "MemAvailable"}:
                values[key] = int(rest.strip().split()[0]) // 1024
        return values.get("MemTotal"), values.get("MemAvailable")
    except (OSError, ValueError, IndexError):
        return None, None


def _docker_state() -> tuple[bool, int | None, str | None]:
    try:
        info = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True, text=True, timeout=8, check=False,
        )
        if info.returncode:
            return False, None, (info.stderr or "Docker daemon unavailable")[:500]
        count = subprocess.run(
            ["docker", "ps", "-q", "--filter", "label=com.monkey-bot.managed=true"],
            capture_output=True, text=True, timeout=8, check=False,
        )
        if count.returncode:
            return True, None, (count.stderr or "Unable to count managed containers")[:500]
        active = len([line for line in count.stdout.splitlines() if line.strip()])
        return True, active, None
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, None, str(exc)[:500]


def build_report(provider_name: str) -> dict:
    total_mb, available_mb = _meminfo_mb()
    disk = shutil.disk_usage(Path.home())
    docker_ok, active, docker_error = _docker_state()
    kvm = Path("/dev/kvm")
    kvm_ok = kvm.exists() and os.access(kvm, os.R_OK | os.W_OK)
    metrics_ok = total_mb is not None and available_mb is not None
    disk_ok = disk.total > 0
    online = docker_ok and active is not None and kvm_ok and metrics_ok and disk_ok
    return {
        "provider_name": provider_name,
        "status": "online" if online else "degraded",
        "cpu_count": os.cpu_count() or 1,
        "memory_total_mb": total_mb,
        "memory_available_mb": available_mb,
        "disk_total_mb": disk.total // (1024 * 1024),
        "disk_available_mb": disk.free // (1024 * 1024),
        "kvm_available": kvm_ok,
        "docker_available": docker_ok,
        "active_containers": active or 0,
        "details": {
            "reporter": "monkey-bot-host-agent",
            "docker_error": docker_error,
            "home_path": str(Path.home()),
            "metrics_complete": metrics_ok and disk_ok,
        },
    }


def send_report(api_url: str, token: str, report: dict) -> dict:
    url = api_url.rstrip("/") + "/api/provider-hosts/heartbeat"
    request = urllib.request.Request(
        url,
        data=json.dumps(report).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + token,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:1000]
        raise RuntimeError(f"Heartbeat rejected (HTTP {exc.code}): {body}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError(f"Unable to reach Monkey Bot API: {exc}") from exc


def main() -> int:
    api_url = os.getenv("MONKEY_BOT_API_URL", "").strip()
    token = os.getenv("MONKEY_BOT_API_TOKEN", "").strip()
    provider_name = os.getenv("MONKEY_BOT_PROVIDER_NAME", "docker-android").strip()
    if not api_url or not token or not provider_name:
        print(
            "Set MONKEY_BOT_API_URL, MONKEY_BOT_API_TOKEN, and "
            "MONKEY_BOT_PROVIDER_NAME.",
            file=sys.stderr,
        )
        return 2
    interval = int(os.getenv("MONKEY_BOT_HOST_AGENT_INTERVAL_SECONDS", "30"))
    if not 10 <= interval <= 3600:
        print("Heartbeat interval must be 10–3600 seconds.", file=sys.stderr)
        return 2
    once = os.getenv("MONKEY_BOT_HOST_AGENT_ONCE", "").lower() in {"1", "true", "yes"}
    while True:
        report = build_report(provider_name)
        try:
            result = send_report(api_url, token, report)
            print(json.dumps({"report": report, "api_result": result}), flush=True)
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr, flush=True)
            if once:
                return 1
        if once:
            return 0
        time.sleep(interval)


if __name__ == "__main__":
    raise SystemExit(main())
