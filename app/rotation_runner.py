"""Opt-in background scheduler for the bounded rotation worker."""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any

from .rotation_worker import RotationWorker


class RotationWorkerScheduler:
    """Run worker ticks on one daemon thread with bounded polling and shutdown."""

    def __init__(self, worker: RotationWorker, *, interval_seconds: int = 15) -> None:
        if not 5 <= interval_seconds <= 300:
            raise ValueError("interval_seconds must be between 5 and 300")
        self.worker = worker
        self.interval_seconds = interval_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._last_run_at: str | None = None
        self._last_result: dict[str, Any] | None = None
        self._last_error: str | None = None
        self._runs = 0

    def start(self) -> bool:
        """Start once; return False if this scheduler is already running."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name="monkey-bot-rotation-worker",
                daemon=True,
            )
            self._thread.start()
            return True

    def stop(self, *, timeout_seconds: float = 10.0) -> bool:
        """Signal shutdown and wait briefly; report whether the thread exited."""
        with self._lock:
            thread = self._thread
            self._stop.set()
        if thread is None:
            return True
        thread.join(timeout=max(0.0, timeout_seconds))
        return not thread.is_alive()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            running = self._thread is not None and self._thread.is_alive()
            return {
                "enabled": True,
                "running": running,
                "interval_seconds": self.interval_seconds,
                "runs": self._runs,
                "last_run_at": self._last_run_at,
                "last_result": self._last_result,
                "last_error": self._last_error,
                "handlers_enabled": sorted(self.worker.handlers),
            }

    def _run_loop(self) -> None:
        # Run once immediately on startup so queued work and recovery do not
        # wait for an entire polling interval after the service becomes ready.
        while not self._stop.is_set():
            try:
                result = self.worker.run_once()
            except Exception as exc:  # keep the supervisor alive after a bad tick
                with self._lock:
                    self._last_error = f"{type(exc).__name__}: {exc}"
                    self._last_run_at = datetime.now(timezone.utc).isoformat()
                    self._runs += 1
            else:
                with self._lock:
                    self._last_result = result
                    self._last_error = None
                    self._last_run_at = datetime.now(timezone.utc).isoformat()
                    self._runs += 1
            if self._stop.wait(self.interval_seconds):
                break
