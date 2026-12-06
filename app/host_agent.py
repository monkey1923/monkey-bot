"""Long-running host agent for registration, heartbeats, and guest dispatch."""
from __future__ import annotations

import threading
from typing import Callable

from .instance_scheduler import HostCapacity
from .runtime_worker import RuntimeWorker


class HostAgent:
    """Small polling loop; caller supplies fresh capacity and owns process lifetime."""

    def __init__(
        self,
        worker: RuntimeWorker,
        capacity_provider: Callable[[], HostCapacity],
        poll_seconds: float = 5.0,
    ) -> None:
        if poll_seconds <= 0:
            raise ValueError("poll_seconds must be positive")
        self.worker = worker
        self.capacity_provider = capacity_provider
        self.poll_seconds = poll_seconds
        self._stop = threading.Event()

    def run_once(self) -> dict[str, object]:
        """Refresh host capacity, renew running guests, then claim one queued guest."""
        capacity = self.capacity_provider()
        if capacity.host_id != self.worker.host_id:
            raise ValueError("capacity provider returned a different host_id")
        if capacity.platform != self.worker.platform:
            raise ValueError("capacity provider returned a different platform")
        self.worker.scheduler.register_host(capacity)
        self.worker.scheduler.heartbeat(self.worker.host_id)
        renewals = self.worker.maintain_running()
        dispatch = self.worker.run_once()
        return {"host_id": self.worker.host_id, "renewals": renewals, "dispatch": dispatch}

    def run_forever(self) -> None:
        """Poll until stop() is called; errors are allowed to surface to supervisor."""
        self._stop.clear()
        while not self._stop.is_set():
            self.run_once()
            self._stop.wait(self.poll_seconds)

    def stop(self) -> None:
        self._stop.set()
