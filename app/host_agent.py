"""Long-running host agent for registration, heartbeats, and guest dispatch."""
from __future__ import annotations

import threading
import time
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
        screen_capture_service=None,
        screen_poll_seconds: float = 5.0,
        android_device_controller=None,
    ) -> None:
        if poll_seconds <= 0 or max_backoff_seconds <= 0 or screen_poll_seconds <= 0:
            raise ValueError("poll and backoff intervals must be positive")
        self.worker = worker
        self.capacity_provider = capacity_provider
        self.poll_seconds = poll_seconds
        self.max_backoff_seconds = max_backoff_seconds
        self.on_error = on_error
        self.screen_capture_service = screen_capture_service
        self.screen_poll_seconds = screen_poll_seconds
        self._next_screen_poll = 0.0
        self.android_device_controller = android_device_controller
        self._game_pending: dict[str, int] = {}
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
        game_result = {"state": "disabled"}
        if self.android_device_controller is not None and dispatch.get("state") == "running":
            self._game_pending[str(dispatch["instance_id"])] = 0
        for guest in list(self._game_pending):
            if not self.worker.is_active(guest):
                self._game_pending.pop(guest, None)
        if self.android_device_controller is not None and self._game_pending:
            instance_id = next(iter(self._game_pending))
            attempts = self._game_pending.pop(instance_id) + 1
            try:
                game_result = self.worker.prepare_android_game(instance_id, self.android_device_controller)
            except Exception as exc:
                game_result = {"state": "error", "instance_id": instance_id,
                               "error": type(exc).__name__}
            if game_result["state"] == "game_launch_requested" and attempts < 3:
                self._game_pending[instance_id] = attempts
            elif game_result["state"] == "game_launch_requested":
                game_result["state"] = "game_startup_unconfirmed"
        screen_result = {"state": "deferred"}
        now = time.monotonic()
        if self.screen_capture_service is not None and now >= self._next_screen_poll:
            self._next_screen_poll = now + self.screen_poll_seconds
            try:
                screen_result = self.process_screen_request()
            except Exception as exc:
                # Screenshot transport must never prevent the next scheduler tick.
                screen_result = {"state": "error", "error": type(exc).__name__}
        return {"host_id": self.worker.host_id, "renewals": renewals,
                "screen": screen_result, "dispatch": dispatch, "game": game_result}

    def process_screen_request(self) -> dict[str, str]:
        """Handle at most one host-scoped screenshot request per poll cycle."""
        if self.screen_capture_service is None:
            return {"state": "disabled"}
        next_request = getattr(self.worker.scheduler, "next_screen_request", None)
        complete = getattr(self.worker.scheduler, "complete_screen_request", None)
        fail = getattr(self.worker.scheduler, "fail_screen_request", None)
        if not callable(next_request) or not callable(complete) or not callable(fail):
            return {"state": "unsupported"}
        request = next_request(self.worker.host_id)
        if not request:
            return {"state": "idle"}
        request_id = str(request.get("request_id", ""))
        instance_id = str(request.get("instance_id", ""))
        try:
            if not request_id or not instance_id:
                raise ValueError("malformed screenshot request")
            if not self.worker.is_active(instance_id):
                raise RuntimeError("guest does not have an active lease on this host")
            capture = self.screen_capture_service.capture(instance_id)
            complete(self.worker.host_id, request_id, capture.png,
                     capture.width, capture.height, capture.captured_at)
            return {"state": "completed", "instance_id": instance_id}
        except Exception as exc:
            if request_id:
                fail(self.worker.host_id, request_id,
                     f"{type(exc).__name__}: {exc}"[:200])
            return {"state": "failed", "instance_id": instance_id}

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
