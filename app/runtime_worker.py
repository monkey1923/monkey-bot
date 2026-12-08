"""Runtime worker that dispatches scheduler leases to a platform adapter."""
from __future__ import annotations

from typing import Protocol, Callable
import time

from .instance_scheduler import InstanceScheduler


class RuntimeAdapter(Protocol):
    def start(self, instance_id: str) -> None: ...
    def stop(self, instance_id: str) -> None: ...


class RuntimeWorker:
    def __init__(self, scheduler: InstanceScheduler, adapter: RuntimeAdapter,
                 host_id: str, platform: str,
                 health_check_interval_seconds: float = 60.0,
                 max_health_checks_per_tick: int = 4,
                 health_check_clock: Callable[[], float] | None = None,
                 max_consecutive_health_failures: int = 3,
                 max_restarts_per_lease: int = 1,
                 startup_timeout_seconds: float = 300.0) -> None:
        if not host_id.strip() or not platform.strip():
            raise ValueError("host_id and platform are required")
        if health_check_interval_seconds <= 0 or max_health_checks_per_tick <= 0:
            raise ValueError("health-check interval and per-tick limit must be positive")
        if max_consecutive_health_failures < 1:
            raise ValueError("max_consecutive_health_failures must be positive")
        if max_restarts_per_lease < 0:
            raise ValueError("max_restarts_per_lease cannot be negative")
        if startup_timeout_seconds <= 0:
            raise ValueError("startup_timeout_seconds must be positive")
        self.scheduler = scheduler
        self.adapter = adapter
        self.host_id = host_id
        self.platform = platform
        self.health_check_interval_seconds = float(health_check_interval_seconds)
        self.max_health_checks_per_tick = int(max_health_checks_per_tick)
        self.max_consecutive_health_failures = int(max_consecutive_health_failures)
        self.max_restarts_per_lease = int(max_restarts_per_lease)
        self.startup_timeout_seconds = float(startup_timeout_seconds)
        self._startup_started_at: dict[str, float] = {}
        self._restart_attempts: dict[str, int] = {}
        self._consecutive_health_failures: dict[str, int] = {}
        self._health_check_clock = health_check_clock or time.monotonic
        self._next_health_check_at: dict[str, float] = {}
        self._health_check_cursor = 0
        self._starting_leases: dict[str, str] = {}
        self._running_leases: dict[str, str] = {}

    def _stop_and_resolve(
        self, instance_id: str, token: str, reason: str,
        success_state: str,
    ) -> str:
        """Release a guest only after stop succeeds; otherwise reserve it as orphaned.

        Revalidate the coordinator lease immediately before touching the emulator.
        A timeout or probe may have outlived the lease, in which case a replacement
        agent—not this worker—must reconcile the guest.
        """
        if not self.scheduler.renew_lease(instance_id, token, host_id=self.host_id):
            self._starting_leases.pop(instance_id, None)
            self._running_leases.pop(instance_id, None)
            self._startup_started_at.pop(instance_id, None)
            self._next_health_check_at.pop(instance_id, None)
            self._consecutive_health_failures.pop(instance_id, None)
            return "lease_lost_unmanaged"
        try:
            self.adapter.stop(instance_id)
        except Exception as exc:
            if not self.scheduler.renew_lease(instance_id, token, host_id=self.host_id):
                self._starting_leases.pop(instance_id, None)
                self._running_leases.pop(instance_id, None)
                self._startup_started_at.pop(instance_id, None)
                self._next_health_check_at.pop(instance_id, None)
                self._consecutive_health_failures.pop(instance_id, None)
                return "lease_lost_unmanaged"
            self.scheduler.quarantine_lease(
                instance_id, token, self.host_id,
                f"{reason}; guest stop failed: {type(exc).__name__}",
            )
            return "stop_failed_quarantined"
        if not self.scheduler.renew_lease(instance_id, token, host_id=self.host_id):
            self._starting_leases.pop(instance_id, None)
            self._running_leases.pop(instance_id, None)
            self._startup_started_at.pop(instance_id, None)
            self._next_health_check_at.pop(instance_id, None)
            self._consecutive_health_failures.pop(instance_id, None)
            return "lease_lost_unmanaged"
        # A clean shutdown is terminal; startup/health failures that were
        # successfully stopped may be retried from the queue.
        release_error = None if success_state == "stopped" else reason
        self.scheduler.release(
            instance_id, token, release_error, host_id=self.host_id,
        )
        return success_state

    def _finish_startup(self, instance_id: str, token: str) -> dict[str, str]:
        """Check readiness once per tick so startup never blocks lease renewal."""
        recovery = getattr(self.scheduler, "lease_recovery_state", None)
        state = recovery(instance_id, token) if callable(recovery) else {}
        persisted_started = state.get("startup_started_at")
        started_at = self._startup_started_at.setdefault(
            instance_id, float(persisted_started) if persisted_started is not None
            else float(self.scheduler.clock())
        )
        persist_start = getattr(self.scheduler, "set_lease_startup_time", None)
        if callable(persist_start):
            persist_start(instance_id, token, started_at)
        if float(self.scheduler.clock()) - started_at >= self.startup_timeout_seconds:
            state = self._stop_and_resolve(
                instance_id, token, "Android startup timed out", "startup_timeout",
            )
            self._starting_leases.pop(instance_id, None)
            self._startup_started_at.pop(instance_id, None)
            return {"instance_id": instance_id, "state": state}
        is_booted = getattr(self.adapter, "is_booted", None)
        try:
            ready = not callable(is_booted) or bool(is_booted(instance_id))
        except Exception as exc:
            state = self._stop_and_resolve(
                instance_id, token, f"boot probe failed: {type(exc).__name__}",
                "boot_probe_failed",
            )
            self._starting_leases.pop(instance_id, None)
            self._startup_started_at.pop(instance_id, None)
            return {"instance_id": instance_id, "state": state}
        if not ready:
            if self.scheduler.renew_lease(instance_id, token, host_id=self.host_id):
                return {"instance_id": instance_id, "state": "booting"}
            self._starting_leases.pop(instance_id, None)
            self._startup_started_at.pop(instance_id, None)
            return {"instance_id": instance_id, "state": "lease_lost_unmanaged"}

        if not self.scheduler.acknowledge_started(instance_id, token, host_id=self.host_id):
            # The coordinator may have transferred this lease to another agent.
            # Never stop a guest after acknowledgement fails; leave it to the
            # current owner to inspect and reconcile.
            self._starting_leases.pop(instance_id, None)
            self._startup_started_at.pop(instance_id, None)
            return {"instance_id": instance_id, "state": "lease_lost_unmanaged"}
        self._starting_leases.pop(instance_id, None)
        self._startup_started_at.pop(instance_id, None)
        self._running_leases[instance_id] = token
        return {"instance_id": instance_id, "state": "running"}

    def recover_owned_leases(self) -> list[dict[str, str]]:
        """Reattach to live host leases after a worker restart without relaunching guests.

        Recovery fails closed when the adapter cannot inspect process state. A
        guest is never adopted merely because a lease exists in the coordinator.
        """
        lookup = getattr(self.scheduler, "leases_for_host", None)
        if not callable(lookup):
            return [{"state": "unsupported"}]
        is_running = getattr(self.adapter, "is_process_running", None)
        if not callable(is_running):
            return [{"state": "blocked", "reason": "adapter cannot inspect process state"}]
        outcomes = []
        for lease in lookup(self.host_id):
            instance_id = str(lease.get("instance_id", ""))
            token = str(lease.get("lease_token", ""))
            state = str(lease.get("state", ""))
            platform = str(lease.get("platform", ""))
            if not instance_id or not token or platform != self.platform:
                outcomes.append({"instance_id": instance_id, "state": "invalid_lease"})
                continue
            if instance_id in self._starting_leases or instance_id in self._running_leases:
                continue
            if not self.scheduler.renew_lease(instance_id, token, host_id=self.host_id):
                outcomes.append({
                    "instance_id": instance_id,
                    "state": "lease_lost_unmanaged",
                })
                continue
            try:
                process_running = bool(is_running(instance_id))
            except Exception as exc:
                # An inspection failure is not evidence that the guest is gone.
                # Revalidate after the probe before changing coordinator state.
                if not self.scheduler.renew_lease(
                    instance_id, token, host_id=self.host_id
                ):
                    outcomes.append({
                        "instance_id": instance_id,
                        "state": "lease_lost_unmanaged",
                    })
                    continue
                # Quarantine this profile so unrelated profiles can use remaining capacity.
                quarantined = self.scheduler.quarantine_lease(
                    instance_id, token, self.host_id,
                    f"process inspection failed during recovery: {type(exc).__name__}",
                )
                outcomes.append({
                    "instance_id": instance_id,
                    "state": "quarantined" if quarantined else "blocked",
                    "reason": f"process inspection failed: {type(exc).__name__}",
                })
                continue
            if not process_running:
                recovery_state = self.scheduler.lease_recovery_state(instance_id, token)
                if recovery_state.get("restart_pending"):
                    # A prior worker may have died between stop/start. Confirm a
                    # clean stop before releasing the lease; a failed stop is
                    # quarantined rather than allowing a duplicate guest launch.
                    if not self.scheduler.renew_lease(
                        instance_id, token, host_id=self.host_id
                    ):
                        outcomes.append({
                            "instance_id": instance_id,
                            "state": "lease_lost_unmanaged",
                        })
                        continue
                    try:
                        self.adapter.stop(instance_id)
                    except Exception as exc:
                        if not self.scheduler.renew_lease(
                            instance_id, token, host_id=self.host_id
                        ):
                            outcomes.append({
                                "instance_id": instance_id,
                                "state": "lease_lost_unmanaged",
                            })
                            continue
                        quarantined = self.scheduler.quarantine_lease(
                            instance_id, token, self.host_id,
                            f"interrupted restart recovery stop failed: {type(exc).__name__}",
                        )
                        outcomes.append({
                            "instance_id": instance_id,
                            "state": "quarantined" if quarantined else "blocked",
                        })
                        continue
                    if not self.scheduler.renew_lease(
                        instance_id, token, host_id=self.host_id
                    ):
                        outcomes.append({
                            "instance_id": instance_id,
                            "state": "lease_lost_unmanaged",
                        })
                        continue
                elif not self.scheduler.renew_lease(
                    instance_id, token, host_id=self.host_id
                ):
                    outcomes.append({
                        "instance_id": instance_id,
                        "state": "lease_lost_unmanaged",
                    })
                    continue
                released = self.scheduler.release(
                    instance_id, token, "guest process absent during host-agent recovery",
                    host_id=self.host_id,
                )
                outcomes.append({
                    "instance_id": instance_id,
                    "state": "process_absent_requeued" if released else "blocked",
                    "reason": None if released else "lease could not be safely released",
                })
                continue
            if state == "starting":
                self._starting_leases[instance_id] = token
                state_data = self.scheduler.lease_recovery_state(instance_id, token)
                self._startup_started_at[instance_id] = (
                    float(state_data["startup_started_at"])
                    if state_data.get("startup_started_at") is not None
                    else float(self.scheduler.clock())
                )
                outcome = self._finish_startup(instance_id, token)
                outcomes.append({"instance_id": instance_id, "state": outcome["state"]})
            elif state == "running":
                self._running_leases[instance_id] = token
                # Restore the per-lease restart budget before any health probe can
                # trigger another controlled restart in this replacement worker.
                recovery_state = self.scheduler.lease_recovery_state(instance_id, token)
                self._restart_attempts[instance_id] = int(
                    recovery_state.get("restart_attempts", 0)
                )
                self._consecutive_health_failures[instance_id] = int(
                    recovery_state.get("health_failures", 0)
                )
                outcomes.append({"instance_id": instance_id, "state": "reattached"})
            else:
                outcomes.append({"instance_id": instance_id, "state": "unsupported_state"})
        return outcomes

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
        # Scheduling grants a lease, but host-agent ownership can change before
        # the adapter call. Revalidate immediately before starting the guest.
        if not self.scheduler.renew_lease(instance_id, token, host_id=self.host_id):
            return {"state": "lease_lost_unmanaged", "instance_id": instance_id}
        try:
            self.adapter.start(instance_id)
        except Exception as exc:
            # start() can fail after creating a process. Never free the lease
            # until the adapter confirms that any partial guest was stopped.
            state = self._stop_and_resolve(
                instance_id, token, f"launch failed: {type(exc).__name__}",
                "launch_failed",
            )
            return {"state": state, "instance_id": instance_id}

        # A slow start may outlive the lease or host-agent ownership. Do not
        # adopt or probe the guest unless the coordinator still recognizes us.
        if not self.scheduler.renew_lease(instance_id, token, host_id=self.host_id):
            return {"state": "lease_lost_unmanaged", "instance_id": instance_id}
        is_booted = getattr(self.adapter, "is_booted", None)
        if callable(is_booted):
            self._starting_leases[instance_id] = token
            self._startup_started_at[instance_id] = float(self.scheduler.clock())
            persist_start = getattr(self.scheduler, "set_lease_startup_time", None)
            if callable(persist_start):
                persist_start(instance_id, token, self._startup_started_at[instance_id])
            return self._finish_startup(instance_id, token)

        # Adapters without a readiness probe retain the legacy start/ack contract.
        if not self.scheduler.acknowledge_started(instance_id, token, host_id=self.host_id):
            # A failed acknowledgement means this worker cannot prove it
            # still owns the lease. Leave any launched process untouched.
            return {"state": "lease_lost_unmanaged", "instance_id": instance_id}
        self._running_leases[instance_id] = token
        return {"state": "running", "instance_id": instance_id, "host_id": self.host_id}

    def maintain_starting(self) -> list[dict[str, str]]:
        """Renew startup leases without advancing boot probes while readiness is blocked."""
        outcomes = []
        for instance_id, token in list(self._starting_leases.items()):
            recovery = getattr(self.scheduler, "lease_recovery_state", None)
            state_data = recovery(instance_id, token) if callable(recovery) else {}
            started_at = self._startup_started_at.setdefault(
                instance_id, float(state_data.get("startup_started_at")
                    if state_data.get("startup_started_at") is not None
                    else self.scheduler.clock())
            )
            if float(self.scheduler.clock()) - started_at >= self.startup_timeout_seconds:
                state = self._stop_and_resolve(
                    instance_id, token, "Android startup timed out", "startup_timeout",
                )
                self._starting_leases.pop(instance_id, None)
                self._startup_started_at.pop(instance_id, None)
                outcomes.append({"instance_id": instance_id, "state": state})
                continue
            if self.scheduler.renew_lease(instance_id, token, host_id=self.host_id):
                outcomes.append({"instance_id": instance_id, "state": "renewed"})
                continue
            # A failed coordinator renewal may mean another agent has taken
            # ownership. Do not touch the local emulator: that could stop a
            # guest now managed by the replacement agent. Leave reconciliation
            # to the current owner and discard this worker's local lease view.
            self._starting_leases.pop(instance_id, None)
            self._startup_started_at.pop(instance_id, None)
            outcomes.append({"instance_id": instance_id, "state": "lease_lost_unmanaged"})
        return outcomes

    def maintain_running(self) -> list[dict[str, str]]:
        outcomes = []
        running_items = list(self._running_leases.items())
        if not running_items:
            self._health_check_cursor = 0
            return outcomes
        start_index = self._health_check_cursor % len(running_items)
        running_items = running_items[start_index:] + running_items[:start_index]
        now = self._health_check_clock()
        probes_this_tick = 0
        last_index = start_index
        for offset, (instance_id, token) in enumerate(running_items):
            detailed_probe = getattr(self.adapter, "health_status", None)
            health_probe = getattr(self.adapter, "is_healthy", None)
            process_probe = getattr(self.adapter, "is_process_running", None)
            probe = detailed_probe if callable(detailed_probe) else (
                health_probe if callable(health_probe) else process_probe
            )
            probe_name = "health" if callable(detailed_probe) or callable(health_probe) else "process"
            record_health = getattr(self.scheduler, "record_guest_health", None)
            health_record_error = None
            def save_health(status, detail=None):
                nonlocal health_record_error
                if not callable(record_health):
                    return
                try:
                    record_health(instance_id, status, detail)
                except Exception as exc:
                    # Persistence trouble must not be mistaken for a failed Android
                    # probe or prevent lease maintenance for this or later guests.
                    health_record_error = type(exc).__name__
            probe_due = (
                callable(probe)
                and now >= self._next_health_check_at.get(instance_id, 0.0)
                and probes_this_tick < self.max_health_checks_per_tick
            )
            if probe_due:
                probes_this_tick += 1
                last_index = (start_index + offset + 1) % len(self._running_leases)
                self._next_health_check_at[instance_id] = (
                    now + self.health_check_interval_seconds
                )
                try:
                    probe_result = probe(instance_id)
                    if callable(detailed_probe):
                        health_state = str(probe_result)
                        guest_ok = health_state == "healthy"
                    else:
                        guest_ok = bool(probe_result)
                        health_state = "healthy" if guest_ok else (
                            "unresponsive" if probe_name == "health" else "process_absent"
                        )
                    detail = None if guest_ok else {
                        "process_absent": "Emulator process is not running",
                        "adb_unavailable": "ADB executable or serial mapping is unavailable",
                        "adb_unresponsive": "ADB shell command failed or timed out",
                        "android_not_booted": "Android boot-complete property is not set",
                        "unresponsive": "Android shell did not return the expected boot response",
                    }.get(health_state, "Runtime health check failed")
                    save_health(health_state, detail)
                except Exception as exc:
                    save_health("adb_unresponsive", f"{probe_name} probe raised {type(exc).__name__}")
                    record_failure = getattr(self.scheduler, "record_lease_health_failure", None)
                    failures = (record_failure(instance_id, token) if callable(record_failure)
                                else self._consecutive_health_failures.get(instance_id, 0) + 1)
                    self._consecutive_health_failures[instance_id] = failures
                    if failures < self.max_consecutive_health_failures:
                        if self.scheduler.renew_lease(instance_id, token, host_id=self.host_id):
                            outcomes.append({
                                "instance_id": instance_id,
                                "state": "temporarily_unresponsive",
                                "consecutive_failures": failures,
                            })
                            continue
                        # Lease renewal can fail because host-agent ownership
                        # changed. Never stop a guest after losing coordinator
                        # authority; the replacement owner must reconcile it.
                        self._running_leases.pop(instance_id, None)
                        self._next_health_check_at.pop(instance_id, None)
                        self._consecutive_health_failures.pop(instance_id, None)
                        outcomes.append({
                            "instance_id": instance_id,
                            "state": "lease_lost_unmanaged",
                        })
                        continue
                    if not self.scheduler.renew_lease(instance_id, token, host_id=self.host_id):
                        self._running_leases.pop(instance_id, None)
                        self._next_health_check_at.pop(instance_id, None)
                        self._consecutive_health_failures.pop(instance_id, None)
                        outcomes.append({"instance_id": instance_id, "state": "lease_lost_unmanaged"})
                        continue
                    stop_error = None
                    try:
                        self.adapter.stop(instance_id)
                    except Exception as stop_exc:
                        stop_error = stop_exc
                    if not self.scheduler.renew_lease(
                        instance_id, token, host_id=self.host_id
                    ):
                        self._running_leases.pop(instance_id, None)
                        self._next_health_check_at.pop(instance_id, None)
                        self._consecutive_health_failures.pop(instance_id, None)
                        outcomes.append({
                            "instance_id": instance_id,
                            "state": "lease_lost_unmanaged",
                        })
                        continue
                    if stop_error is None:
                        self.scheduler.release(
                            instance_id, token,
                            f"runtime {probe_name} probe failed {failures} consecutive times: {type(exc).__name__}",
                            host_id=self.host_id,
                        )
                        state = f"{probe_name}_probe_failed"
                    else:
                        self.scheduler.quarantine_lease(
                            instance_id, token, self.host_id,
                            f"{probe_name} probe failed and guest stop failed: {type(stop_error).__name__}",
                        )
                        state = "stop_failed_quarantined"
                    self._running_leases.pop(instance_id, None)
                    self._next_health_check_at.pop(instance_id, None)
                    self._consecutive_health_failures.pop(instance_id, None)
                    outcomes.append({"instance_id": instance_id, "state": state})
                    continue
                if guest_ok:
                    self._consecutive_health_failures.pop(instance_id, None)
                    reset_failures = getattr(self.scheduler, "reset_lease_health_failures", None)
                    if callable(reset_failures):
                        reset_failures(instance_id, token)
                    complete_restart = getattr(self.scheduler, "complete_lease_restart", None)
                    if callable(complete_restart):
                        complete_restart(instance_id, token)
                elif health_state != "process_absent" and probe_name != "process":
                    record_failure = getattr(self.scheduler, "record_lease_health_failure", None)
                    failures = (record_failure(instance_id, token) if callable(record_failure)
                                else self._consecutive_health_failures.get(instance_id, 0) + 1)
                    self._consecutive_health_failures[instance_id] = failures
                    if failures < self.max_consecutive_health_failures:
                        if self.scheduler.renew_lease(instance_id, token, host_id=self.host_id):
                            outcomes.append({
                                "instance_id": instance_id,
                                "state": "temporarily_unresponsive",
                                "consecutive_failures": failures,
                            })
                            continue
                if (not guest_ok and health_state == "android_not_booted"
                        and failures >= self.max_consecutive_health_failures
                        and self._restart_attempts.get(instance_id, 0)
                            < self.max_restarts_per_lease):
                    # A live emulator whose Android framework never reaches boot-complete
                    # gets one controlled in-place restart per lease. Keep the same lease
                    # and profile assignment; never start until stop has completed.
                    if not self.scheduler.renew_lease(instance_id, token, host_id=self.host_id):
                        # Ownership may have moved while this health check ran.
                        # Do not stop a guest that a replacement agent may own.
                        self._running_leases.pop(instance_id, None)
                        self._next_health_check_at.pop(instance_id, None)
                        self._consecutive_health_failures.pop(instance_id, None)
                        outcomes.append({
                            "instance_id": instance_id,
                            "state": "lease_lost_unmanaged",
                        })
                        continue
                    # Count before touching the process so an interrupted restart
                    # cannot create an unbounded retry loop in this worker.
                    record_restart = getattr(self.scheduler, "record_lease_restart", None)
                    if callable(record_restart):
                        attempts = record_restart(instance_id, token)
                        if attempts < 1:
                            outcomes.append({"instance_id": instance_id, "state": "lease_lost"})
                            continue
                        self._restart_attempts[instance_id] = attempts
                    else:
                        self._restart_attempts[instance_id] = (
                            self._restart_attempts.get(instance_id, 0) + 1
                        )
                    try:
                        self.adapter.stop(instance_id)
                        # Stopping can take long enough for the lease to expire.
                        # Do not relaunch unless this worker still owns the guest.
                        if not self.scheduler.renew_lease(
                            instance_id, token, host_id=self.host_id
                        ):
                            self._running_leases.pop(instance_id, None)
                            self._next_health_check_at.pop(instance_id, None)
                            self._consecutive_health_failures.pop(instance_id, None)
                            outcomes.append({
                                "instance_id": instance_id,
                                "state": "lease_lost_unmanaged",
                            })
                            continue
                        self.adapter.start(instance_id)
                    except Exception as restart_exc:
                        # The stop/start attempt may have outlived this lease.
                        # Revalidate before any cleanup stop or coordinator mutation.
                        if not self.scheduler.renew_lease(
                            instance_id, token, host_id=self.host_id
                        ):
                            self._running_leases.pop(instance_id, None)
                            self._next_health_check_at.pop(instance_id, None)
                            self._consecutive_health_failures.pop(instance_id, None)
                            outcomes.append({
                                "instance_id": instance_id,
                                "state": "lease_lost_unmanaged",
                            })
                            continue
                        stop_error = None
                        try:
                            self.adapter.stop(instance_id)
                        except Exception as stop_exc:
                            stop_error = stop_exc
                        if stop_error is None:
                            self.scheduler.release(
                                instance_id, token,
                                f"controlled Android restart failed: {type(restart_exc).__name__}",
                                host_id=self.host_id,
                            )
                            state = "restart_failed"
                        else:
                            self.scheduler.quarantine_lease(
                                instance_id, token, self.host_id,
                                f"controlled restart failed and guest stop failed: {type(stop_error).__name__}",
                            )
                            state = "stop_failed_quarantined"
                        self._running_leases.pop(instance_id, None)
                        self._next_health_check_at.pop(instance_id, None)
                        self._consecutive_health_failures.pop(instance_id, None)
                        outcomes.append({"instance_id": instance_id, "state": state})
                        continue
                    if not self.scheduler.renew_lease(instance_id, token, host_id=self.host_id):
                        # The restart completed, but lease authority did not
                        # survive the operation. Do not issue another stop.
                        self._running_leases.pop(instance_id, None)
                        self._next_health_check_at.pop(instance_id, None)
                        self._consecutive_health_failures.pop(instance_id, None)
                        outcomes.append({
                            "instance_id": instance_id,
                            "state": "lease_lost_unmanaged",
                        })
                        continue
                    self._consecutive_health_failures.pop(instance_id, None)
                    reset_failures = getattr(self.scheduler, "reset_lease_health_failures", None)
                    if callable(reset_failures):
                        reset_failures(instance_id, token)
                    self._next_health_check_at[instance_id] = (
                        self._health_check_clock() + self.health_check_interval_seconds
                    )
                    outcomes.append({"instance_id": instance_id, "state": "restarted"})
                    continue
                if not guest_ok:
                    if health_state == "process_absent" or probe_name == "process":
                        if not self.scheduler.renew_lease(
                            instance_id, token, host_id=self.host_id
                        ):
                            self._running_leases.pop(instance_id, None)
                            self._next_health_check_at.pop(instance_id, None)
                            self._consecutive_health_failures.pop(instance_id, None)
                            outcomes.append({
                                "instance_id": instance_id,
                                "state": "lease_lost_unmanaged",
                            })
                            continue
                        self.scheduler.release(
                            instance_id, token, "runtime process exited",
                            host_id=self.host_id,
                        )
                        state = "process_exited"
                    else:
                        if not self.scheduler.renew_lease(instance_id, token, host_id=self.host_id):
                            self._running_leases.pop(instance_id, None)
                            self._next_health_check_at.pop(instance_id, None)
                            self._consecutive_health_failures.pop(instance_id, None)
                            outcomes.append({
                                "instance_id": instance_id,
                                "state": "lease_lost_unmanaged",
                            })
                            continue
                        stop_error = None
                        try:
                            self.adapter.stop(instance_id)
                        except Exception as stop_exc:
                            stop_error = stop_exc
                        if stop_error is None:
                            self.scheduler.release(
                                instance_id, token, "Android shell health check failed",
                                host_id=self.host_id,
                            )
                            state = "health_probe_failed"
                        else:
                            self.scheduler.quarantine_lease(
                                instance_id, token, self.host_id,
                                f"Android health check failed and guest stop failed: {type(stop_error).__name__}",
                            )
                            state = "stop_failed_quarantined"
                    self._running_leases.pop(instance_id, None)
                    self._next_health_check_at.pop(instance_id, None)
                    self._consecutive_health_failures.pop(instance_id, None)
                    outcomes.append({"instance_id": instance_id, "state": state})
                    continue
            if self.scheduler.renew_lease(instance_id, token, host_id=self.host_id):
                renewed = {"instance_id": instance_id, "state": "renewed"}
                if health_record_error:
                    renewed["health_record_error"] = health_record_error
                outcomes.append(renewed)
                continue
            # Renewal failure means this worker no longer has authority to
            # control the guest. Do not stop or release it: a replacement agent
            # may already be managing the same emulator process.
            self._running_leases.pop(instance_id, None)
            self._next_health_check_at.pop(instance_id, None)
            self._consecutive_health_failures.pop(instance_id, None)
            outcomes.append({"instance_id": instance_id, "state": "lease_lost_unmanaged"})
        if self._running_leases:
            self._health_check_cursor = last_index % len(self._running_leases)
        else:
            self._health_check_cursor = 0
        return outcomes

    def is_active(self, instance_id: str) -> bool:
        """Return whether this worker currently owns an acknowledged guest lease."""
        return instance_id in self._running_leases

    def renew_active_lease(self, instance_id: str) -> bool:
        """Fence a guest operation against expiry or transfer of its running lease."""
        token = self._running_leases.get(instance_id)
        if token is None:
            return False
        return bool(self.scheduler.renew_lease(
            instance_id, token, host_id=self.host_id,
        ))

    def android_session(self, device_controller):
        """Create a control facade that rejects input to guests without live leases."""
        from .android_session import AndroidAutomationSession
        return AndroidAutomationSession(device_controller, self.is_active)

    def stop_all(self) -> list[str]:
        """Stop every guest this worker launched and release its scheduler lease."""
        stopped = []
        for leases in (self._starting_leases, self._running_leases):
            for instance_id, token in list(leases.items()):
                state = self._stop_and_resolve(
                    instance_id, token, "worker shutdown", "stopped",
                )
                leases.pop(instance_id, None)
                self._startup_started_at.pop(instance_id, None)
                if state == "stop_failed_quarantined":
                    continue
                stopped.append(instance_id)
        return stopped
