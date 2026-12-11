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
        self._starting_leases: dict[str, str] = {}
        self._running_leases: dict[str, str] = {}

    def _finish_startup(self, instance_id: str, token: str) -> dict[str, str]:
        """Check readiness once per tick so startup never blocks lease renewal."""
        is_booted = getattr(self.adapter, "is_booted", None)
        try:
            ready = not callable(is_booted) or bool(is_booted(instance_id))
        except Exception as exc:
            try:
                self.adapter.stop(instance_id)
            finally:
                self.scheduler.release(instance_id, token,
                                       f"boot probe failed: {type(exc).__name__}",
                                       host_id=self.host_id)
                self._starting_leases.pop(instance_id, None)
            return {"instance_id": instance_id, "state": "boot_probe_failed"}
        if not ready:
            if self.scheduler.renew_lease(instance_id, token, host_id=self.host_id):
                return {"instance_id": instance_id, "state": "booting"}
            try:
                self.adapter.stop(instance_id)
            finally:
                self.scheduler.release(instance_id, token, "startup lease renewal failed",
                                       host_id=self.host_id)
                self._starting_leases.pop(instance_id, None)
            return {"instance_id": instance_id, "state": "lease_lost"}

        if not self.scheduler.acknowledge_started(instance_id, token, host_id=self.host_id):
            try:
                self.adapter.stop(instance_id)
            finally:
                self.scheduler.release(instance_id, token, "lease expired before startup acknowledgement",
                                       host_id=self.host_id)
                self._starting_leases.pop(instance_id, None)
            return {"instance_id": instance_id, "state": "lease_lost"}
        self._starting_leases.pop(instance_id, None)
        self._running_leases[instance_id] = token
        return {"instance_id": instance_id, "state": "running"}

    def run_once(self) -> dict[str, object]:
        # Advance existing boots before claiming another profile.
        for instance_id, token in list(self._starting_leases.items()):
            outcome = self._finish_startup(instance_id, token)
            if outcome["state"] != "booting":
                return outcome

        assignments = self.scheduler.schedule(limit=1, host_id=self.host_id)
        if not assignments:
            if self._starting_leases:
                return {"state": "booting", "host_id": self.host_id,
                        "instances": list(self._starting_leases)}
            return {"state": "idle", "host_id": self.host_id}
        assignment = assignments[0]
        instance_id = str(assignment["instance_id"])
        token = str(assignment["lease_token"])
        if (str(assignment["host_id"]) != self.host_id
                or str(assignment["platform"]) != self.platform):
            self.scheduler.release(instance_id, token, "assignment belongs to another host",
                                   host_id=self.host_id)
            return {"state": "skipped", "instance_id": instance_id}
        try:
            self.adapter.start(instance_id)
        except Exception as exc:
            self.scheduler.release(instance_id, token, f"launch failed: {type(exc).__name__}",
                                   host_id=self.host_id)
            return {"state": "launch_failed", "instance_id": instance_id}

        is_booted = getattr(self.adapter, "is_booted", None)
        if callable(is_booted):
            self._starting_leases[instance_id] = token
            return self._finish_startup(instance_id, token)

        # Adapters without a readiness probe retain the legacy start/ack contract.
        if not self.scheduler.acknowledge_started(instance_id, token, host_id=self.host_id):
            try:
                self.adapter.stop(instance_id)
            finally:
                self.scheduler.release(instance_id, token, "lease expired during launch",
                                       host_id=self.host_id)
            return {"state": "lease_lost", "instance_id": instance_id}
        self._running_leases[instance_id] = token
        return {"state": "running", "instance_id": instance_id, "host_id": self.host_id}

    def maintain_running(self) -> list[dict[str, str]]:
        outcomes = []
        for instance_id, token in list(self._running_leases.items()):
            is_running = getattr(self.adapter, "is_process_running", None)
            if callable(is_running) and not is_running(instance_id):
                self.scheduler.release(instance_id, token, "runtime process exited",
                                        host_id=self.host_id)
                self._running_leases.pop(instance_id, None)
                outcomes.append({"instance_id": instance_id, "state": "process_exited"})
                continue
            if self.scheduler.renew_lease(instance_id, token, host_id=self.host_id):
                outcomes.append({"instance_id": instance_id, "state": "renewed"})
                continue
            try:
                self.adapter.stop(instance_id)
            finally:
                self.scheduler.release(instance_id, token, "runtime lease renewal failed",
                                       host_id=self.host_id)
                self._running_leases.pop(instance_id, None)
            outcomes.append({"instance_id": instance_id, "state": "lease_lost"})
        return outcomes

    def is_active(self, instance_id: str) -> bool:
        """Return whether this worker currently owns an acknowledged guest lease."""
        return instance_id in self._running_leases

    def android_session(self, device_controller):
        """Create a control facade that rejects input to guests without live leases."""
        from .android_session import AndroidAutomationSession
        return AndroidAutomationSession(device_controller, self.is_active)

    def prepare_android_game(self, instance_id: str, device_controller) -> dict[str, str]:
        """Advance game startup for an acknowledged Android guest.

        Installation remains an explicit operator operation. A foreground
        activity is not proof of login or gameplay readiness.
        """
        session = self.android_session(device_controller)
        session._require_active(instance_id)
        token = self._running_leases[instance_id]
        if not self.scheduler.renew_lease(instance_id, token, host_id=self.host_id):
            raise RuntimeError("Cannot prepare game: runtime lease renewal failed")
        if not device_controller.ant_legion_installed(instance_id):
            return {"instance_id": instance_id, "state": "game_missing"}
        if session.ant_legion_ready(instance_id):
            return {"instance_id": instance_id, "state": "game_foreground"}
        session.launch_ant_legion(instance_id)
        return {"instance_id": instance_id, "state": "game_launch_requested"}

    def stop_all(self) -> list[str]:
        """Stop every guest this worker launched and release its scheduler lease."""
        stopped = []
        for leases in (self._starting_leases, self._running_leases):
            for instance_id, token in list(leases.items()):
                try:
                    self.adapter.stop(instance_id)
                finally:
                    self.scheduler.release(instance_id, token, host_id=self.host_id)
                    leases.pop(instance_id, None)
                stopped.append(instance_id)
        return stopped

    def pause_instance(self, instance_id: str) -> bool:
        """Stop a locally owned guest without releasing its persistent AVD mapping.

        The scheduler remains responsible for whether and when it is eligible
        for another rotation. Failed stops retain the local lease for recovery.
        """
        leases = (self._running_leases if instance_id in self._running_leases
                  else self._starting_leases)
        token = leases.get(instance_id)
        if token is None:
            return False
        self.adapter.stop(instance_id)
        self.scheduler.release(instance_id, token, "rotation pause",
                               host_id=self.host_id)
        leases.pop(instance_id, None)
        return True
