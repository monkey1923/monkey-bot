"""Long-running host agent for registration, heartbeats, and guest dispatch."""
from __future__ import annotations

import threading
import time
from typing import Callable
from uuid import uuid4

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
        self._stop = threading.Event()
        self._recovery_complete = False
        self._ownership_token = uuid4().hex
        self._ownership_ttl_seconds = max(90, int(poll_seconds * 3))
        self._ownership_supported = callable(
            getattr(self.worker.scheduler, "acquire_host_agent_ownership", None)
        )

    @staticmethod
    def _recovery_incomplete(outcomes: list[dict[str, str]]) -> bool:
        # Only explicit, fully reconciled outcomes permit new dispatch.
        safe_states = {"reattached", "process_absent_requeued", "running", "booting"}
        return any(item.get("state") not in safe_states for item in outcomes)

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
        if self._ownership_supported:
            acquire = self.worker.scheduler.acquire_host_agent_ownership
            if not acquire(
                self.worker.host_id, self._ownership_token,
                self._ownership_ttl_seconds,
            ):
                set_owner = getattr(self.worker.scheduler, "set_agent_ownership_token", None)
                if callable(set_owner):
                    set_owner(None)
                return {
                    "host_id": self.worker.host_id,
                    "state": "ownership_held_elsewhere",
                    "recovery": [],
                    "renewals": [],
                    "dispatch": {"state": "skipped", "reason": "another host agent owns this host"},
                }
            # The coordinator checks this token on every subsequent
            # guest-control request, preventing a stale process from acting
            # after its ownership lease expires or is taken over.
            set_owner = getattr(self.worker.scheduler, "set_agent_ownership_token", None)
            if callable(set_owner):
                set_owner(self._ownership_token)
        # A fresh probe can discover that a previously healthy host has become
        # blocked. Keep the heartbeat visible, renew already-owned guests, but
        # never recover or dispatch additional work on a blocked host.
        if capacity.readiness_status == "blocked" or capacity.max_instances <= 0:
            # Even a blocked host must reconcile leases left by a previous
            # agent process. Otherwise a restart during a readiness outage
            # leaves live guests unrenewed until their leases expire.
            recovery = []
            if not self._recovery_complete:
                recovery = self.worker.recover_owned_leases()
                self._recovery_complete = not self._recovery_incomplete(recovery)
            starting_renewals = self.worker.maintain_starting()
            renewals = self.worker.maintain_running()
            return {
                "host_id": self.worker.host_id,
                "state": "readiness_blocked",
                "readiness_blockers": list(capacity.readiness_blockers),
                "recovery": recovery,
                "recovery_incomplete": self._recovery_incomplete(recovery),
                "starting_renewals": starting_renewals,
                "renewals": renewals,
                "dispatch": {"state": "skipped", "reason": "host readiness blocked"},
            }
        recovery = []
        if not self._recovery_complete:
            recovery = self.worker.recover_owned_leases()
            # Retry a blocked recovery on the next tick; never silently mark a
            # guest as reconciled when the adapter could not inspect its process.
            self._recovery_complete = not self._recovery_incomplete(recovery)
        renewals = self.worker.maintain_running()
        recovery_blocked = self._recovery_incomplete(recovery)
        if recovery_blocked:
            # Unknown pre-existing guests may still consume host resources.
            # Do not allocate another guest until recovery can reconcile them.
            dispatch = {
                "state": "skipped",
                "reason": "host lease recovery is incomplete",
            }
        else:
            dispatch = self.worker.run_once()
        screen_result = {"state": "deferred"}
        now = time.monotonic()
        if self.screen_capture_service is not None and now >= self._next_screen_poll:
            self._next_screen_poll = now + self.screen_poll_seconds
            try:
                screen_result = self.process_screen_request()
            except Exception as exc:
                # Screenshot transport must never prevent the next scheduler tick.
                screen_result = {"state": "error", "error": type(exc).__name__}
        return {"host_id": self.worker.host_id, "recovery": recovery,
                "renewals": renewals, "screen": screen_result, "dispatch": dispatch}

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
            renew = getattr(self.worker, "renew_active_lease", None)
            if not self.worker.is_active(instance_id) or not callable(renew):
                raise RuntimeError("guest does not have a renewable active lease on this host")
            if not renew(instance_id):
                raise RuntimeError("guest lease expired or ownership was transferred before capture")
            capture = self.screen_capture_service.capture(instance_id)
            # Captures can be slow. Revalidate the same guest lease before
            # publishing the image so an expired agent cannot return stale work.
            if not renew(instance_id):
                return {"state": "lease_lost_unmanaged", "instance_id": instance_id}
            if not complete(self.worker.host_id, request_id, capture.png,
                            capture.width, capture.height, capture.captured_at):
                raise RuntimeError("screenshot request expired or was no longer claimable")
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
        release = getattr(self.worker.scheduler, "release_host_agent_ownership", None)
        if callable(release):
            try:
                release(self.worker.host_id, self._ownership_token)
            except Exception:
                # Expiry permits safe failover if the coordinator is unavailable.
                pass
