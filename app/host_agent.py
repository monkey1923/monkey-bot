"""Long-running host agent for registration, heartbeats, and guest dispatch."""
from __future__ import annotations

import threading
from typing import Callable

from .instance_scheduler import HostCapacity
from .runtime_worker import RuntimeWorker


class HostAgent:
    """Polling host agent with bounded retry backoff for coordinator outages."""

    def __init__(
        self,
        worker: RuntimeWorker,
        capacity_provider: Callable[[], HostCapacity],
        poll_seconds: float = 5.0,
        max_backoff_seconds: float = 60.0,
        on_error: Callable[[Exception, float], None] | None = None,
    ) -> None:
        if poll_seconds <= 0 or max_backoff_seconds <= 0:
            raise ValueError("poll_seconds and max_backoff_seconds must be positive")
        self.worker = worker
        self.capacity_provider = capacity_provider
        self.poll_seconds = poll_seconds
        self.max_backoff_seconds = max_backoff_seconds
        self.on_error = on_error
        self._stop = threading.Event()

    def run_once(self) -> dict[str, object]:
        """Refresh host capacity, renew running guests, then claim one queued guest."""
        capacity = self.capacity_provider()
        if capacity.host_id != self.worker.host_id:
            raise ValueError("capacity provider returned a different host_id")
        if capacity.platform != self.worker.platform:
            raise ValueError("capacity provider returned a different platform")
        self.worker.scheduler.register_host(capacity)
        if not self.worker.scheduler.heartbeat(self.worker.host_id):
            raise RuntimeError("scheduler did not acknowledge host heartbeat")
        renewals = self.worker.maintain_running()
        dispatch = self.worker.run_once()
        return {"host_id": self.worker.host_id, "renewals": renewals, "dispatch": dispatch}

    def run_forever(self) -> None:
        """Retry transient failures with exponential backoff until stop() is called.

        A failed coordinator check never proceeds to dispatch new work. Running
        guests remain governed by their last lease and are stopped by the worker
        if a subsequent successful check finds that lease expired.
        """
        self._stop.clear()
        backoff = self.poll_seconds
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception as exc:
                delay = min(backoff, self.max_backoff_seconds)
                if self.on_error is not None:
                    self.on_error(exc, delay)
                self._stop.wait(delay)
                backoff = min(max(self.poll_seconds, backoff * 2), self.max_backoff_seconds)
            else:
                backoff = self.poll_seconds
                self._stop.wait(self.poll_seconds)

    def stop(self) -> None:
        self._stop.set()
