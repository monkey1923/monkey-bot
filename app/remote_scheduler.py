"""HTTP client implementing the scheduler interface for remote runtime hosts."""
from __future__ import annotations

import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from .instance_scheduler import HostCapacity


class RemoteSchedulerError(RuntimeError):
    pass


class RemoteScheduler:
    """Talk to one central Monkey Bot API; never opens a local scheduler database."""

    def __init__(self, base_url: str, api_token: str, timeout: float = 15.0,
                 opener=urlopen) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_token = api_token
        self.timeout = timeout
        self.opener = opener
        self.agent_ownership_token: str | None = None
        parsed = urlsplit(self.base_url)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname:
            raise ValueError("base_url must be an absolute HTTP(S) URL")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("base_url must not contain embedded credentials")
        if parsed.query or parsed.fragment:
            raise ValueError("base_url must not contain a query string or fragment")
        loopback_hosts = {"localhost", "127.0.0.1", "::1"}
        if parsed.scheme == "http" and parsed.hostname.lower() not in loopback_hosts:
            raise ValueError("remote coordinator URLs must use HTTPS; HTTP is allowed only for loopback development")
        if not api_token:
            raise ValueError("api_token is required")

    def _request(self, method: str, path: str, payload: dict | None = None,
                 extra_headers: dict | None = None, timeout: float | None = None):
        url = self.base_url + path
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self.api_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            **({"X-Monkey-Agent-Ownership": self.agent_ownership_token}
               if self.agent_ownership_token else {}),
            **(extra_headers or {}),
        })
        try:
            with self.opener(request, timeout=self.timeout if timeout is None else timeout) as response:
                raw = response.read()
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RemoteSchedulerError(f"Coordinator returned HTTP {exc.code}: {detail}") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise RemoteSchedulerError(f"Coordinator request failed: {type(exc).__name__}") from exc
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RemoteSchedulerError("Coordinator returned invalid JSON") from exc

    def register_host(self, capacity: HostCapacity) -> None:
        self._request("POST", f"/api/runtime/hosts/{capacity.host_id}/register", {
            "host_id": capacity.host_id, "platform": capacity.platform,
            "cpu_slots": capacity.cpu_slots, "memory_mb": capacity.memory_mb,
            "storage_mb": capacity.storage_mb, "max_instances": capacity.max_instances,
            "readiness_status": capacity.readiness_status,
            "readiness_blockers": list(capacity.readiness_blockers),
        })

    def heartbeat(self, host_id: str) -> bool:
        self._request("POST", f"/api/runtime/hosts/{host_id}/heartbeat")
        return True

    def set_agent_ownership_token(self, owner_token: str | None) -> None:
        """Fence all subsequent host-control requests with the current owner token."""
        self.agent_ownership_token = owner_token or None

    def acquire_host_agent_ownership(self, host_id: str, owner_token: str,
                                    ttl_seconds: int = 30) -> bool:
        result = self._request(
            "POST", f"/api/runtime/hosts/{host_id}/ownership/acquire",
            {"owner_token": owner_token, "ttl_seconds": ttl_seconds},
        )
        return bool(result.get("acquired"))

    def release_host_agent_ownership(self, host_id: str, owner_token: str) -> bool:
        result = self._request(
            "POST", f"/api/runtime/hosts/{host_id}/ownership/release",
            {"owner_token": owner_token},
        )
        return bool(result.get("released"))

    def enqueue(self, instance_id: str, platform: str, cpu_slots: int = 1,
                memory_mb: int = 1024, storage_mb: int = 0) -> None:
        self._request("POST", "/api/runtime/instances/queue", {
            "instance_id": instance_id, "platform": platform,
            "cpu_slots": cpu_slots, "memory_mb": memory_mb, "storage_mb": storage_mb,
        })

    def schedule(self, limit: int = 1, host_id: str | None = None):
        if not host_id:
            raise ValueError("host_id is required for host-scoped work claiming")
        query = urlencode({"limit": limit})
        result = self._request("POST", f"/api/runtime/hosts/{host_id}/claim?{query}")
        return result.get("assignments", [])

    def acknowledge_started(self, instance_id: str, lease_token: str, host_id: str | None = None) -> bool:
        self._request("POST", f"/api/runtime/instances/{instance_id}/started",
                      extra_headers={"X-Monkey-Lease": lease_token})
        return True

    def renew_lease(self, instance_id: str, lease_token: str, host_id: str | None = None) -> bool:
        self._request("POST", f"/api/runtime/instances/{instance_id}/heartbeat",
                      extra_headers={"X-Monkey-Lease": lease_token})
        return True


    def leases_for_host(self, host_id: str):
        """Fetch live leases scoped to the authenticated host for restart recovery."""
        result = self._request("GET", f"/api/runtime/hosts/{host_id}/leases")
        return result.get("leases", [])

    def next_screen_request(self, host_id: str):
        result = self._request("GET", f"/api/runtime/hosts/{host_id}/screen-requests/next", timeout=3.0)
        return result.get("request")

    def complete_screen_request(self, host_id: str, request_id: str, png: bytes,
                                width: int, height: int, captured_at: str) -> bool:
        import base64
        self._request("POST",
            f"/api/runtime/hosts/{host_id}/screen-requests/{request_id}/complete",
            {"png_base64": base64.b64encode(png).decode("ascii"),
             "width": width, "height": height, "captured_at": captured_at}, timeout=5.0)
        return True

    def fail_screen_request(self, host_id: str, request_id: str, error: str) -> bool:
        self._request("POST",
            f"/api/runtime/hosts/{host_id}/screen-requests/{request_id}/fail",
            {"error": (error or "capture failed")[:200]}, timeout=3.0)
        return True

    def release(self, instance_id: str, lease_token: str, error: str | None = None,
                host_id: str | None = None) -> bool:
        query = urlencode({"error": error}) if error else ""
        suffix = f"?{query}" if query else ""
        self._request("POST", f"/api/runtime/instances/{instance_id}/release{suffix}",
                      extra_headers={"X-Monkey-Lease": lease_token})
        return True
