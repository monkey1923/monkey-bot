"""Runtime worker that dispatches scheduler leases to a platform adapter."""
from __future__ import annotations

from typing import Protocol

from .instance_scheduler import InstanceScheduler


class RuntimeAdapter(Protocol):
    def start(self, instance_id: str) -> None: ...
    def stop(self, instance_id: str) -> None: ...


class RuntimeWorker:
    def __init__(self, scheduler: InstanceScheduler, adapter: RuntimeAdapter,
                 host_id: str, platform: str) -> None:
        if not host_id.strip() or not platform.strip():
            raise ValueError("host_id and platform are required")
        self.scheduler = scheduler
        self.adapter = adapter
        self.host_id = host_id
        self.platform = platform
        self._running_leases: dict[str, str] = {}

    def run_once(self) -> dict[str, object]:
        assignments = self.scheduler.schedule(limit=1, host_id=self.host_id)
        if not assignments:
            return {"state": "idle", "host_id": self.host_id}
        assignment = assignments[0]
        instance_id = str(assignment["instance_id"])
        token = str(assignment["lease_token"])
        if (str(assignment["host_id"]) != self.host_id
                or str(assignment["platform"]) != self.platform):
            self.scheduler.release(instance_id, token, "assignment belongs to another host", host_id=self.host_id)
            return {"state": "skipped", "instance_id": instance_id}
        started = False
        try:
            self.adapter.start(instance_id)
            started = True
            wait_until_booted = getattr(self.adapter, "wait_until_booted", None)
            if callable(wait_until_booted) and not wait_until_booted(instance_id):
                raise RuntimeError("Android did not report boot complete before timeout")
        except Exception as exc:
            if started:
                try:
                    self.adapter.stop(instance_id)
                except Exception:
                    pass
            self.scheduler.release(instance_id, token, f"launch failed: {type(exc).__name__}", host_id=self.host_id)
            return {"state": "launch_failed", "instance_id": instance_id}
        if not self.scheduler.acknowledge_started(instance_id, token, host_id=self.host_id):
            try:
                self.adapter.stop(instance_id)
            finally:
                self.scheduler.release(instance_id, token, "lease expired during launch", host_id=self.host_id)
            return {"state": "lease_lost", "instance_id": instance_id}
        self._running_leases[instance_id] = token
        return {"state": "running", "instance_id": instance_id, "host_id": self.host_id}

    def maintain_running(self) -> list[dict[str, str]]:
        outcomes = []
        for instance_id, token in list(self._running_leases.items()):
            is_running = getattr(self.adapter, "is_process_running", None)
            if callable(is_running) and not is_running(instance_id):
                self.scheduler.release(instance_id, token, "runtime process exited", host_id=self.host_id)
                self._running_leases.pop(instance_id, None)
                outcomes.append({"instance_id": instance_id, "state": "process_exited"})
                continue
            if self.scheduler.renew_lease(instance_id, token, host_id=self.host_id):
                outcomes.append({"instance_id": instance_id, "state": "renewed"})
                continue
            try:
                self.adapter.stop(instance_id)
            finally:
                self.scheduler.release(instance_id, token, "runtime lease renewal failed", host_id=self.host_id)
                self._running_leases.pop(instance_id, None)
            outcomes.append({"instance_id": instance_id, "state": "lease_lost"})
        return outcomes

    def stop_all(self) -> list[str]:
        """Stop every guest this worker launched and release its scheduler lease."""
        stopped = []
        for instance_id, token in list(self._running_leases.items()):
            try:
                self.adapter.stop(instance_id)
            finally:
                self.scheduler.release(instance_id, token, host_id=self.host_id)
                self._running_leases.pop(instance_id, None)
            stopped.append(instance_id)
        return stopped
