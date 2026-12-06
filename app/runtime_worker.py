"""Runtime worker that dispatches scheduler leases to a platform adapter.

The adapter is responsible for launching a real guest on its host. This module
never pretends that a queued profile is a running emulator.
"""
from __future__ import annotations

from typing import Protocol

from .instance_scheduler import InstanceScheduler


class RuntimeAdapter(Protocol):
    def start(self, instance_id: str) -> None:
        """Start the guest or raise an exception if launch fails."""

    def stop(self, instance_id: str) -> None:
        """Stop a guest that was launched but could not be committed as running."""


class RuntimeWorker:
    def __init__(
        self,
        scheduler: InstanceScheduler,
        adapter: RuntimeAdapter,
        host_id: str,
        platform: str,
    ) -> None:
        if not host_id.strip() or not platform.strip():
            raise ValueError("host_id and platform are required")
        self.scheduler = scheduler
        self.adapter = adapter
        self.host_id = host_id
        self.platform = platform

    def run_once(self) -> dict[str, object]:
        """Launch at most one guest assigned to this worker's host."""
        assignments = self.scheduler.schedule(limit=1, host_id=self.host_id)
        if not assignments:
            return {"state": "idle", "host_id": self.host_id}

        assignment = assignments[0]
        instance_id = str(assignment["instance_id"])
        token = str(assignment["lease_token"])
        assigned_host = str(assignment["host_id"])
        assigned_platform = str(assignment["platform"])

        # A shared scheduler may return work for another registered host.
        # Never launch it locally; return the lease to the queue.
        if assigned_host != self.host_id or assigned_platform != self.platform:
            self.scheduler.release(instance_id, token, "assignment belongs to another host")
            return {"state": "skipped", "instance_id": instance_id}

        try:
            self.adapter.start(instance_id)
        except Exception as exc:
            self.scheduler.release(instance_id, token, f"launch failed: {type(exc).__name__}")
            return {"state": "launch_failed", "instance_id": instance_id}

        if not self.scheduler.acknowledge_started(instance_id, token):
            # The lease expired while launch was in progress. Undo the guest
            # launch so the scheduler cannot accidentally double-run it.
            try:
                self.adapter.stop(instance_id)
            finally:
                self.scheduler.release(instance_id, token, "lease expired during launch")
            return {"state": "lease_lost", "instance_id": instance_id}

        return {"state": "running", "instance_id": instance_id, "host_id": self.host_id}
