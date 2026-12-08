import tempfile
import unittest
from pathlib import Path

from app.instance_scheduler import HostCapacity, InstanceScheduler
from app.runtime_worker import RuntimeWorker


class FakeClock:
    def __init__(self):
        self.value = 1_800_000_000.0

    def __call__(self):
        return self.value


class FakeAdapter:
    def __init__(self, fail=False):
        self.started = []
        self.stopped = []
        self.fail = fail
        self.running = set()

    def start(self, instance_id):
        if self.fail:
            raise RuntimeError("simulated launch failure")
        self.started.append(instance_id)
        self.running.add(instance_id)

    def stop(self, instance_id):
        self.stopped.append(instance_id)
        self.running.discard(instance_id)

    def is_process_running(self, instance_id):
        return instance_id in self.running


class RuntimeWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.clock = FakeClock()
        self.scheduler = InstanceScheduler(
            Path(self.tempdir.name) / "runtime.sqlite3",
            active_limit=160,
            lease_seconds=30,
            clock=self.clock,
        )
        self.scheduler.register_host(
            HostCapacity("host-a", "android", 8, 8192, 10000, 8)
        )
        self.scheduler.enqueue("nest-a", "android", 1, 512, 100)


    def test_slow_guest_start_does_not_continue_after_lease_expires(self):
        class SlowStartAdapter(FakeAdapter):
            def start(inner_self, instance_id):
                super(SlowStartAdapter, inner_self).start(instance_id)
                self.clock.value += 31

            def is_booted(inner_self, instance_id):
                raise AssertionError("boot probe must not run after lease loss")

        adapter = SlowStartAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        result = worker.run_once()
        self.assertEqual(result["state"], "lease_lost_unmanaged")
        self.assertEqual(adapter.started, ["nest-a"])
        self.assertEqual(adapter.stopped, [])
        self.assertFalse(worker._starting_leases)
        self.assertEqual(self.scheduler.snapshot()["states"]["starting"], 1)

    def test_agent_restart_reattaches_running_guest_without_relaunch(self):
        adapter = FakeAdapter()
        first_worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        self.assertEqual(first_worker.run_once()["state"], "running")
        self.assertEqual(adapter.started, ["nest-a"])

        replacement_worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        recovered = replacement_worker.recover_owned_leases()
        self.assertEqual(recovered, [{"instance_id": "nest-a", "state": "reattached"}])
        self.assertEqual(adapter.started, ["nest-a"])
        self.assertEqual(self.scheduler.snapshot()["states"]["running"], 1)

    def test_agent_recovery_restores_restart_budget_for_same_lease(self):
        class RestartBudgetAdapter(FakeAdapter):
            def __init__(self):
                super().__init__()
                self.health = iter(["android_not_booted"])
            def health_status(self, instance_id):
                return next(self.health)

        adapter = RestartBudgetAdapter()
        first_worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            health_check_interval_seconds=1,
            health_check_clock=lambda: self.clock.value,
            max_consecutive_health_failures=1,
            max_restarts_per_lease=1,
        )
        self.assertEqual(first_worker.run_once()["state"], "running")
        lease = self.scheduler.leases_for_host("host-a")[0]
        self.assertEqual(
            self.scheduler.record_lease_restart("nest-a", lease["lease_token"]), 1
        )

        replacement_worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            health_check_interval_seconds=1,
            health_check_clock=lambda: self.clock.value,
            max_consecutive_health_failures=1,
            max_restarts_per_lease=1,
        )
        self.assertEqual(
            replacement_worker.recover_owned_leases()[0]["state"], "reattached"
        )
        self.assertEqual(
            replacement_worker.maintain_running()[0]["state"], "health_probe_failed"
        )
        self.assertEqual(adapter.started, ["nest-a"])
        self.assertEqual(adapter.stopped, ["nest-a"])
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)

    def test_agent_restart_preserves_original_startup_deadline(self):
        class NeverBootsAdapter(FakeAdapter):
            def is_booted(self, instance_id):
                return False

        adapter = NeverBootsAdapter()
        first_worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            startup_timeout_seconds=10,
        )
        self.assertEqual(first_worker.run_once()["state"], "booting")
        original = self.scheduler.lease_recovery_state(
            "nest-a", self.scheduler.leases_for_host("host-a")[0]["lease_token"]
        )["startup_started_at"]
        self.clock.value += 6

        replacement_worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            startup_timeout_seconds=10,
        )
        recovered = replacement_worker.recover_owned_leases()
        self.assertEqual(recovered[0]["state"], "booting")
        self.assertEqual(
            self.scheduler.lease_recovery_state(
                "nest-a", self.scheduler.leases_for_host("host-a")[0]["lease_token"]
            )["startup_started_at"],
            original,
        )
        self.clock.value += 4
        outcome = replacement_worker.maintain_starting()
        self.assertEqual(outcome[0]["state"], "startup_timeout")
        self.assertEqual(adapter.started, ["nest-a"])
        self.assertEqual(adapter.stopped, ["nest-a"])
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)

    def test_worker_launches_and_acknowledges_guest(self):
        adapter = FakeAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        result = worker.run_once()
        self.assertEqual(result["state"], "running")
        self.assertEqual(adapter.started, ["nest-a"])
        self.assertEqual(self.scheduler.snapshot()["states"]["running"], 1)

    def test_worker_keeps_booting_guest_leased_until_ready(self):
        class BootingAdapter(FakeAdapter):
            def __init__(self):
                super().__init__()
                self.probes = 0

            def is_booted(self, instance_id):
                self.probes += 1
                return self.probes >= 2

        adapter = BootingAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        first = worker.run_once()
        self.assertEqual(first["state"], "booting")
        self.assertEqual(self.scheduler.snapshot()["states"]["starting"], 1)
        # Startup can exceed the original lease because each worker tick renews it.
        self.clock.value += 25
        second = worker.run_once()
        self.assertEqual(second["state"], "running")
        self.assertEqual(self.scheduler.snapshot()["states"]["running"], 1)
        self.assertEqual(adapter.stopped, [])

    def test_startup_timeout_stops_guest_and_requeues_profile(self):
        class NeverBootsAdapter(FakeAdapter):
            def is_booted(self, instance_id):
                return False

        adapter = NeverBootsAdapter()
        worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            health_check_clock=self.clock,
            startup_timeout_seconds=10,
        )
        self.assertEqual(worker.run_once()["state"], "booting")
        self.clock.value += 10
        outcome = worker.run_once()
        self.assertEqual(outcome["state"], "startup_timeout")
        self.assertEqual(adapter.stopped, ["nest-a"])
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)
        self.assertEqual(self.scheduler.snapshot()["states"].get("starting", 0), 0)

    def test_maintain_starting_enforces_timeout_without_renewing_forever(self):
        class NeverBootsAdapter(FakeAdapter):
            def is_booted(self, instance_id):
                return False

        adapter = NeverBootsAdapter()
        worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            health_check_clock=self.clock,
            startup_timeout_seconds=10,
        )
        self.assertEqual(worker.run_once()["state"], "booting")
        self.clock.value += 10
        outcome = worker.maintain_starting()
        self.assertEqual(outcome[0]["state"], "startup_timeout")
        self.assertEqual(adapter.stopped, ["nest-a"])
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)

    def test_startup_timeout_quarantines_if_guest_cannot_be_stopped(self):
        class UnstoppableNeverBootsAdapter(FakeAdapter):
            def is_booted(self, instance_id):
                return False
            def stop(self, instance_id):
                raise RuntimeError("guest still running")

        adapter = UnstoppableNeverBootsAdapter()
        worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            health_check_clock=self.clock,
            startup_timeout_seconds=10,
        )
        self.assertEqual(worker.run_once()["state"], "booting")
        self.clock.value += 10
        outcome = worker.maintain_starting()
        self.assertEqual(outcome[0]["state"], "stop_failed_quarantined")
        self.assertEqual(self.scheduler.snapshot()["states"]["orphaned"], 1)
        self.assertEqual(self.scheduler.snapshot()["states"].get("queued", 0), 0)

    def test_startup_timeout_must_be_positive(self):
        with self.assertRaisesRegex(ValueError, "startup_timeout_seconds"):
            RuntimeWorker(
                self.scheduler, FakeAdapter(), "host-a", "android",
                startup_timeout_seconds=0,
            )

    def test_maintain_starting_renews_lease_without_boot_probe(self):
        class BootingAdapter(FakeAdapter):
            def __init__(self):
                super().__init__()
                self.probes = 0
            def is_booted(self, instance_id):
                self.probes += 1
                return False

        adapter = BootingAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        self.assertEqual(worker.run_once()["state"], "booting")
        self.clock.value += 25
        renewed = worker.maintain_starting()
        self.assertEqual(renewed[0]["state"], "renewed")
        self.assertEqual(adapter.probes, 1)
        self.assertEqual(adapter.stopped, [])
        self.assertEqual(self.scheduler.snapshot()["states"]["starting"], 1)

    def test_maintain_starting_does_not_stop_guest_after_lease_loss(self):
        class BootingAdapter(FakeAdapter):
            def is_booted(self, instance_id):
                return False

        adapter = BootingAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        self.assertEqual(worker.run_once()["state"], "booting")
        self.clock.value += 31
        lost = worker.maintain_starting()
        self.assertEqual(lost[0]["state"], "lease_lost_unmanaged")
        self.assertEqual(adapter.stopped, [])
        self.assertEqual(self.scheduler.snapshot()["states"]["starting"], 1)
        self.assertFalse(worker._starting_leases)
    def test_boot_probe_failure_releases_starting_guest_safely(self):
        class ProbeErrorAdapter(FakeAdapter):
            def is_booted(self, instance_id):
                raise RuntimeError("adb unavailable")

        adapter = ProbeErrorAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        result = worker.run_once()
        self.assertEqual(result["state"], "boot_probe_failed")
        self.assertEqual(adapter.stopped, ["nest-a"])
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)

    def test_startup_probe_and_stop_failure_quarantines_guest(self):
        class UnstoppableBootProbeAdapter(FakeAdapter):
            def is_booted(self, instance_id):
                raise RuntimeError("adb unavailable")
            def stop(self, instance_id):
                raise RuntimeError("adb stop failed")

        adapter = UnstoppableBootProbeAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        result = worker.run_once()
        self.assertEqual(result["state"], "stop_failed_quarantined")
        snapshot = self.scheduler.snapshot()
        self.assertEqual(snapshot["states"]["orphaned"], 1)
        self.assertEqual(snapshot["states"].get("queued", 0), 0)

    def test_stop_all_quarantines_guest_when_shutdown_fails(self):
        class UnstoppableAdapter(FakeAdapter):
            def stop(self, instance_id):
                raise RuntimeError("adb stop failed")

        adapter = UnstoppableAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android",
                               max_consecutive_health_failures=1)
        self.assertEqual(worker.run_once()["state"], "running")
        self.assertEqual(worker.stop_all(), [])
        snapshot = self.scheduler.snapshot()
        self.assertEqual(snapshot["states"]["orphaned"], 1)
        self.assertEqual(snapshot["states"].get("queued", 0), 0)

    def test_recovery_reattaches_running_guest_without_duplicate_launch(self):
        adapter = FakeAdapter()
        original = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        self.assertEqual(original.run_once()["state"], "running")
        restarted = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        recovered = restarted.recover_owned_leases()
        self.assertEqual(recovered, [{"instance_id": "nest-a", "state": "reattached"}])
        self.assertTrue(restarted.is_active("nest-a"))
        self.assertEqual(adapter.started, ["nest-a"])
        self.assertEqual(restarted.maintain_running()[0]["state"], "renewed")

    def test_recovery_probe_error_keeps_guest_lease_reserved(self):
        adapter = FakeAdapter()
        original = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        self.assertEqual(original.run_once()["state"], "running")

        class UninspectableAdapter(FakeAdapter):
            def is_process_running(self, instance_id):
                raise RuntimeError("adb transport unavailable")

        restarted = RuntimeWorker(self.scheduler, UninspectableAdapter(), "host-a", "android")
        recovered = restarted.recover_owned_leases()
        self.assertEqual(recovered[0]["state"], "quarantined")
        self.assertIn("process inspection failed", recovered[0]["reason"])
        snapshot = self.scheduler.snapshot()
        self.assertEqual(snapshot["states"].get("running", 0), 0)
        self.assertEqual(snapshot["states"].get("queued", 0), 0)
        self.assertEqual(snapshot["states"]["orphaned"], 1)

    def test_recovery_continues_after_one_guest_probe_errors(self):
        self.scheduler.enqueue("nest-b", "android", 1, 512, 100)
        adapter = FakeAdapter()
        original = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        self.assertEqual(original.run_once()["state"], "running")
        self.assertEqual(original.run_once()["state"], "running")

        class PartiallyUninspectableAdapter(FakeAdapter):
            def is_process_running(self, instance_id):
                if instance_id == "nest-a":
                    raise RuntimeError("adb transport unavailable for nest-a")
                return instance_id == "nest-b"

        restarted = RuntimeWorker(
            self.scheduler, PartiallyUninspectableAdapter(), "host-a", "android"
        )
        recovered = restarted.recover_owned_leases()
        by_id = {item["instance_id"]: item["state"] for item in recovered}
        self.assertEqual(by_id, {"nest-a": "quarantined", "nest-b": "reattached"})
        self.assertFalse(restarted.is_active("nest-a"))
        self.assertTrue(restarted.is_active("nest-b"))
        snapshot = self.scheduler.snapshot()
        self.assertEqual(snapshot["states"]["running"], 1)
        self.assertEqual(snapshot["states"]["orphaned"], 1)
        self.assertEqual(snapshot["states"].get("queued", 0), 0)

    def test_recovery_requeues_lease_when_guest_process_is_absent(self):
        adapter = FakeAdapter()
        original = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        self.assertEqual(original.run_once()["state"], "running")
        adapter.started.clear()
        adapter.running.clear()
        restarted = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        recovered = restarted.recover_owned_leases()
        self.assertEqual(recovered[0]["state"], "process_absent_requeued")
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)

    def test_android_health_probe_takes_precedence_over_process_probe(self):
        class AndroidHealthAdapter(FakeAdapter):
            def __init__(self):
                super().__init__()
                self.health_checks = 0
            def is_healthy(self, instance_id):
                self.health_checks += 1
                return False

        adapter = AndroidHealthAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android",
                               max_consecutive_health_failures=1)
        self.assertEqual(worker.run_once()["state"], "running")
        result = worker.maintain_running()
        self.assertEqual(result[0]["state"], "health_probe_failed")
        self.assertEqual(adapter.health_checks, 1)
        self.assertEqual(adapter.stopped, ["nest-a"])
        guest = next(item for item in self.scheduler.snapshot()["guest_statuses"] if item["instance_id"] == "nest-a")
        self.assertEqual(guest["runtime_health"], "unresponsive")
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)

    def test_health_checks_are_throttled_and_rotate_fairly(self):
        self.scheduler.enqueue("nest-b", "android", 1, 512, 100)
        self.scheduler.enqueue("nest-c", "android", 1, 512, 100)

        class CountingAdapter(FakeAdapter):
            def __init__(self):
                super().__init__()
                self.checked = []
            def health_status(self, instance_id):
                self.checked.append(instance_id)
                return "healthy"

        adapter = CountingAdapter()
        worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            health_check_interval_seconds=60,
            max_health_checks_per_tick=1,
            health_check_clock=lambda: self.clock.value,
        )
        for _ in range(3):
            self.assertEqual(worker.run_once()["state"], "running")

        first = worker.maintain_running()
        second = worker.maintain_running()
        third = worker.maintain_running()
        self.assertEqual(adapter.checked, ["nest-a", "nest-b", "nest-c"])
        self.assertEqual(len(first), 3)
        self.assertEqual(len(second), 3)
        self.assertEqual(len(third), 3)

        # A fourth tick renews all leases but does not repeat any probe early.
        fourth = worker.maintain_running()
        self.assertEqual(len(fourth), 3)
        self.assertEqual(adapter.checked, ["nest-a", "nest-b", "nest-c"])

        self.clock.value += 60
        worker.maintain_running()
        self.assertEqual(adapter.checked, ["nest-a", "nest-b", "nest-c", "nest-a"])

    def test_health_record_failure_does_not_interrupt_other_guest_checks(self):
        self.scheduler.enqueue("nest-b", "android", 1, 512, 100)

        class HealthyAdapter(FakeAdapter):
            def __init__(self):
                super().__init__()
                self.checked = []
            def health_status(self, instance_id):
                self.checked.append(instance_id)
                return "healthy"

        adapter = HealthyAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        self.assertEqual(worker.run_once()["state"], "running")
        self.assertEqual(worker.run_once()["state"], "running")

        def broken_record(*args, **kwargs):
            raise RuntimeError("sqlite write temporarily unavailable")

        self.scheduler.record_guest_health = broken_record
        outcomes = worker.maintain_running()
        self.assertEqual(adapter.checked, ["nest-a", "nest-b"])
        self.assertEqual([item["state"] for item in outcomes], ["renewed", "renewed"])
        self.assertEqual(
            [item["health_record_error"] for item in outcomes],
            ["RuntimeError", "RuntimeError"],
        )
        self.assertEqual(self.scheduler.snapshot()["states"]["running"], 2)

    def test_detailed_android_health_status_is_saved_per_guest(self):
        class ClassifiedAdapter(FakeAdapter):
            def health_status(self, instance_id):
                return "android_not_booted"

        adapter = ClassifiedAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android",
                               max_consecutive_health_failures=1)
        self.assertEqual(worker.run_once()["state"], "running")
        result = worker.maintain_running()
        self.assertEqual(result[0]["state"], "restarted")
        guest = next(item for item in self.scheduler.snapshot()["guest_statuses"] if item["instance_id"] == "nest-a")
        self.assertEqual(guest["runtime_health"], "android_not_booted")
        self.assertIn("boot-complete", guest["runtime_health_detail"])

    def test_running_guest_is_stopped_when_process_health_probe_errors(self):
        class ProbeErrorAdapter(FakeAdapter):
            def is_process_running(self, instance_id):
                raise RuntimeError("adb transport unavailable")

        adapter = ProbeErrorAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android",
                               max_consecutive_health_failures=1)
        self.assertEqual(worker.run_once()["state"], "running")
        outcomes = worker.maintain_running()
        self.assertEqual(outcomes[0]["state"], "process_probe_failed")
        self.assertEqual(adapter.stopped, ["nest-a"])
        self.assertFalse(worker.is_active("nest-a"))
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)

    def test_guest_is_quarantined_when_stop_fails_after_health_probe_error(self):
        class UnstoppableAdapter(FakeAdapter):
            def is_process_running(self, instance_id):
                raise RuntimeError("adb transport unavailable")
            def stop(self, instance_id):
                raise RuntimeError("adb stop command failed")

        adapter = UnstoppableAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android",
                               max_consecutive_health_failures=1)
        self.assertEqual(worker.run_once()["state"], "running")
        outcome = worker.maintain_running()
        self.assertEqual(outcome[0]["state"], "stop_failed_quarantined")
        snapshot = self.scheduler.snapshot()
        self.assertEqual(snapshot["states"]["orphaned"], 1)
        self.assertEqual(snapshot["states"].get("queued", 0), 0)
        orphan = snapshot["orphaned_instances"][0]
        self.assertEqual(orphan["instance_id"], "nest-a")
        self.assertTrue(self.scheduler.recover_orphaned(
            "nest-a", "host-a", host_confirmed_stopped=True
        ))
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)

    def test_worker_session_is_available_only_for_acknowledged_guests(self):
        class Device:
            def tap(self, *args):
                self.last = args

        adapter = FakeAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        session = worker.android_session(Device())
        self.assertFalse(worker.is_active("nest-a"))
        with self.assertRaisesRegex(RuntimeError, "not an active lease"):
            session.tap("nest-a", 10, 20)
        worker.run_once()
        self.assertTrue(worker.is_active("nest-a"))
        session.tap("nest-a", 10, 20)
        self.assertEqual(session.device.last, ("nest-a", 10, 20))

    def test_launch_failure_returns_profile_to_queue(self):
        adapter = FakeAdapter(fail=True)
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        result = worker.run_once()
        self.assertEqual(result["state"], "launch_failed")
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)

    def test_partial_launch_failure_quarantines_if_cleanup_fails(self):
        class PartialLaunchAdapter(FakeAdapter):
            def start(self, instance_id):
                self.started.append(instance_id)
                raise RuntimeError("launch failed after process creation")
            def stop(self, instance_id):
                raise RuntimeError("partial guest would not stop")

        adapter = PartialLaunchAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        result = worker.run_once()
        self.assertEqual(result["state"], "stop_failed_quarantined")
        self.assertEqual(adapter.started, ["nest-a"])
        self.assertEqual(self.scheduler.snapshot()["states"]["orphaned"], 1)
        self.assertEqual(self.scheduler.snapshot()["states"].get("queued", 0), 0)

    def test_lease_lost_after_launch_does_not_stop_unowned_guest(self):
        class ExpiringAdapter(FakeAdapter):
            def start(inner_self, instance_id):
                super().start(instance_id)
                self.clock.value += 31

        adapter = ExpiringAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        result = worker.run_once()
        self.assertEqual(result["state"], "lease_lost_unmanaged")
        self.assertEqual(adapter.stopped, [])
        self.assertEqual(adapter.running, {"nest-a"})
        self.assertEqual(self.scheduler.snapshot()["states"]["starting"], 1)



    def test_single_temporary_adb_failure_does_not_stop_guest(self):
        class FlakyAdapter(FakeAdapter):
            def __init__(self):
                super().__init__()
                self.checks = 0
            def health_status(self, instance_id):
                self.checks += 1
                if self.checks == 1:
                    raise RuntimeError("ADB temporarily unavailable")
                return "healthy"

        adapter = FlakyAdapter()
        worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            health_check_interval_seconds=1,
            health_check_clock=lambda: self.clock.value,
            max_consecutive_health_failures=3,
        )
        self.assertEqual(worker.run_once()["state"], "running")
        first = worker.maintain_running()
        self.assertEqual(first[0]["state"], "temporarily_unresponsive")
        self.assertEqual(first[0]["consecutive_failures"], 1)
        self.assertEqual(adapter.stopped, [])
        self.assertTrue(worker.is_active("nest-a"))
        self.clock.value += 1
        second = worker.maintain_running()
        self.assertEqual(second[0]["state"], "renewed")
        self.assertEqual(adapter.stopped, [])
        self.assertEqual(self.scheduler.snapshot()["states"]["running"], 1)

    def test_running_guest_is_not_stopped_after_lease_renewal_fails(self):
        class UnhealthyAdapter(FakeAdapter):
            def health_status(self, instance_id):
                return "android_not_booted"

        adapter = UnhealthyAdapter()
        worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            health_check_interval_seconds=1,
            health_check_clock=lambda: self.clock.value,
            max_consecutive_health_failures=1,
        )
        self.assertEqual(worker.run_once()["state"], "running")
        self.clock.value += 31
        lost = worker.maintain_running()
        self.assertEqual(lost[0]["state"], "lease_lost_unmanaged")
        self.assertEqual(adapter.stopped, [])
        self.assertFalse(worker._running_leases)
        self.assertEqual(self.scheduler.snapshot()["states"]["running"], 1)

    def test_persistent_adb_failures_stop_guest_only_after_threshold(self):
        class BrokenAdbAdapter(FakeAdapter):
            def health_status(self, instance_id):
                raise RuntimeError("ADB transport unavailable")

        adapter = BrokenAdbAdapter()
        worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            health_check_interval_seconds=1,
            health_check_clock=lambda: self.clock.value,
            max_consecutive_health_failures=3,
        )
        self.assertEqual(worker.run_once()["state"], "running")
        for expected in ("temporarily_unresponsive", "temporarily_unresponsive",
                         "health_probe_failed"):
            outcome = worker.maintain_running()[0]
            self.assertEqual(outcome["state"], expected)
            self.clock.value += 1
        self.assertEqual(adapter.stopped, ["nest-a"])
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)

    def test_health_success_resets_consecutive_failure_counter(self):
        class RecoveringAdapter(FakeAdapter):
            def __init__(self):
                super().__init__()
                self.results = iter(["adb_unresponsive", "healthy",
                                     "adb_unresponsive", "healthy"])
            def health_status(self, instance_id):
                return next(self.results)

        adapter = RecoveringAdapter()
        worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            health_check_interval_seconds=1,
            health_check_clock=lambda: self.clock.value,
            max_consecutive_health_failures=2,
        )
        self.assertEqual(worker.run_once()["state"], "running")
        for expected in ("temporarily_unresponsive", "renewed",
                         "temporarily_unresponsive", "renewed"):
            self.assertEqual(worker.maintain_running()[0]["state"], expected)
            self.clock.value += 1
        self.assertTrue(worker.is_active("nest-a"))
        self.assertEqual(adapter.stopped, [])


    def test_restart_does_not_relaunch_after_stop_outlives_lease(self):
        class SlowStopAdapter(FakeAdapter):
            def __init__(self, clock):
                super().__init__()
                self.clock = clock
                self.health = iter(["android_not_booted", "android_not_booted"])
            def health_status(self, instance_id):
                return next(self.health)
            def stop(self, instance_id):
                super().stop(instance_id)
                self.clock.value += 31

        adapter = SlowStopAdapter(self.clock)
        worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            health_check_interval_seconds=1,
            health_check_clock=lambda: self.clock.value,
            max_consecutive_health_failures=1,
        )
        self.assertEqual(worker.run_once()["state"], "running")
        outcome = worker.maintain_running()
        self.assertEqual(outcome[0]["state"], "lease_lost_unmanaged")
        self.assertEqual(adapter.started, ["nest-a"])
        self.assertEqual(adapter.stopped, ["nest-a"])
        self.assertFalse(worker.is_active("nest-a"))
        self.assertEqual(self.scheduler.snapshot()["states"]["running"], 1)

    def test_android_not_booted_restarts_same_lease_after_failure_threshold(self):
        class RestartingAdapter(FakeAdapter):
            def __init__(self):
                super().__init__()
                self.health = iter(["android_not_booted", "android_not_booted", "healthy"])
            def health_status(self, instance_id):
                return next(self.health)

        adapter = RestartingAdapter()
        worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            health_check_interval_seconds=1,
            health_check_clock=lambda: self.clock.value,
            max_consecutive_health_failures=2,
        )
        self.assertEqual(worker.run_once()["state"], "running")
        self.assertEqual(worker.maintain_running()[0]["state"], "temporarily_unresponsive")
        self.clock.value += 1
        restarted = worker.maintain_running()
        self.assertEqual(restarted[0]["state"], "restarted")
        self.assertEqual(adapter.started, ["nest-a", "nest-a"])
        self.assertEqual(adapter.stopped, ["nest-a"])
        self.assertTrue(worker.is_active("nest-a"))
        self.assertEqual(self.scheduler.snapshot()["states"]["running"], 1)
        self.clock.value += 1
        self.assertEqual(worker.maintain_running()[0]["state"], "renewed")
        self.assertEqual(adapter.stopped, ["nest-a"])

    def test_android_restart_is_limited_per_lease_then_guest_is_stopped(self):
        class NeverBootsAdapter(FakeAdapter):
            def __init__(self):
                super().__init__()
                self.checks = 0
            def health_status(self, instance_id):
                self.checks += 1
                return "android_not_booted"

        adapter = NeverBootsAdapter()
        worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            health_check_interval_seconds=1,
            health_check_clock=lambda: self.clock.value,
            max_consecutive_health_failures=1,
            max_restarts_per_lease=1,
        )
        self.assertEqual(worker.run_once()["state"], "running")
        first = worker.maintain_running()
        self.assertEqual(first[0]["state"], "restarted")
        self.assertEqual(adapter.started, ["nest-a", "nest-a"])
        self.clock.value += 1
        second = worker.maintain_running()
        self.assertEqual(second[0]["state"], "health_probe_failed")
        self.assertEqual(adapter.started, ["nest-a", "nest-a"])
        self.assertEqual(adapter.stopped, ["nest-a", "nest-a"])
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)


    def test_interrupted_restart_stop_failure_quarantines_without_requeue(self):
        class UnstoppableAbsentAdapter(FakeAdapter):
            def is_process_running(self, instance_id):
                return False
            def stop(self, instance_id):
                raise RuntimeError("stop could not be confirmed")

        adapter = UnstoppableAbsentAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        self.assertEqual(worker.run_once()["state"], "running")
        lease = self.scheduler.leases_for_host("host-a")[0]
        self.assertEqual(self.scheduler.record_lease_restart(
            "nest-a", lease["lease_token"]), 1)

        replacement = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        result = replacement.recover_owned_leases()
        self.assertEqual(result[0]["state"], "quarantined")
        snapshot = self.scheduler.snapshot()
        self.assertEqual(snapshot["states"]["orphaned"], 1)
        self.assertEqual(snapshot["states"].get("queued", 0), 0)

    def test_interrupted_restart_with_absent_process_is_stopped_before_requeue(self):
        class AbsentRestartAdapter(FakeAdapter):
            def is_process_running(self, instance_id):
                return False

        adapter = AbsentRestartAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        self.assertEqual(worker.run_once()["state"], "running")
        lease = self.scheduler.leases_for_host("host-a")[0]
        self.assertEqual(self.scheduler.record_lease_restart(
            "nest-a", lease["lease_token"]), 1)

        replacement = RuntimeWorker(self.scheduler, adapter, "host-a", "android")
        result = replacement.recover_owned_leases()
        self.assertEqual(result[0]["state"], "process_absent_requeued")
        self.assertEqual(adapter.stopped, ["nest-a"])
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)

    def test_agent_restart_does_not_reset_android_restart_budget(self):
        class NeverBootsAdapter(FakeAdapter):
            def health_status(self, instance_id):
                return "android_not_booted"

        adapter = NeverBootsAdapter()
        first_worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            health_check_interval_seconds=1,
            health_check_clock=lambda: self.clock.value,
            max_consecutive_health_failures=1,
            max_restarts_per_lease=1,
        )
        self.assertEqual(first_worker.run_once()["state"], "running")
        self.assertEqual(first_worker.maintain_running()[0]["state"], "restarted")
        self.assertEqual(adapter.started, ["nest-a", "nest-a"])

        replacement_worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            health_check_interval_seconds=1,
            health_check_clock=lambda: self.clock.value,
            max_consecutive_health_failures=1,
            max_restarts_per_lease=1,
        )
        self.assertEqual(
            replacement_worker.recover_owned_leases(),
            [{"instance_id": "nest-a", "state": "reattached"}],
        )
        self.clock.value += 1
        terminal = replacement_worker.maintain_running()
        self.assertEqual(terminal[0]["state"], "health_probe_failed")
        self.assertEqual(adapter.started, ["nest-a", "nest-a"])
        self.assertEqual(adapter.stopped, ["nest-a", "nest-a"])
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)

    def test_restart_limit_must_not_be_negative(self):
        with self.assertRaisesRegex(ValueError, "max_restarts_per_lease"):
            RuntimeWorker(
                self.scheduler, FakeAdapter(), "host-a", "android",
                max_restarts_per_lease=-1,
            )

    def test_android_restart_failure_releases_only_after_confirmed_stop(self):
        class RestartFailureAdapter(FakeAdapter):
            def __init__(self):
                super().__init__()
                self.health_checks = 0
                self.start_calls = 0
            def health_status(self, instance_id):
                return "android_not_booted"
            def start(self, instance_id):
                self.start_calls += 1
                if self.start_calls > 1:
                    raise RuntimeError("restart launch failed")
                super().start(instance_id)

        adapter = RestartFailureAdapter()
        worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            health_check_interval_seconds=1,
            health_check_clock=lambda: self.clock.value,
            max_consecutive_health_failures=1,
        )
        self.assertEqual(worker.run_once()["state"], "running")
        outcome = worker.maintain_running()
        self.assertEqual(outcome[0]["state"], "restart_failed")
        self.assertEqual(adapter.stopped, ["nest-a", "nest-a"])
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)
        self.assertEqual(self.scheduler.snapshot()["states"].get("orphaned", 0), 0)

    def test_android_restart_stop_failure_quarantines_lease(self):
        class UnstoppableRestartAdapter(FakeAdapter):
            def health_status(self, instance_id):
                return "android_not_booted"
            def stop(self, instance_id):
                raise RuntimeError("emulator would not stop")

        adapter = UnstoppableRestartAdapter()
        worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            health_check_interval_seconds=1,
            health_check_clock=lambda: self.clock.value,
            max_consecutive_health_failures=1,
        )
        self.assertEqual(worker.run_once()["state"], "running")
        outcome = worker.maintain_running()
        self.assertEqual(outcome[0]["state"], "stop_failed_quarantined")
        snapshot = self.scheduler.snapshot()
        self.assertEqual(snapshot["states"]["orphaned"], 1)
        self.assertEqual(snapshot["states"].get("queued", 0), 0)
        self.assertEqual(adapter.started, ["nest-a"])
        self.assertEqual(adapter.stopped, [])

    def test_reported_adb_unresponsive_uses_same_grace_threshold(self):
        class UnresponsiveAdapter(FakeAdapter):
            def health_status(self, instance_id):
                return "adb_unresponsive"

        adapter = UnresponsiveAdapter()
        worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            health_check_interval_seconds=1,
            health_check_clock=lambda: self.clock.value,
            max_consecutive_health_failures=3,
        )
        self.assertEqual(worker.run_once()["state"], "running")
        for expected in ("temporarily_unresponsive", "temporarily_unresponsive",
                         "health_probe_failed"):
            self.assertEqual(worker.maintain_running()[0]["state"], expected)
            self.clock.value += 1
        self.assertEqual(adapter.stopped, ["nest-a"])
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)


    def test_health_failure_budget_survives_host_agent_replacement(self):
        class UnbootedAdapter(FakeAdapter):
            def health_status(self, instance_id):
                return "android_not_booted"

        adapter = UnbootedAdapter()
        first_worker = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            health_check_interval_seconds=1,
            health_check_clock=lambda: self.clock.value,
            max_consecutive_health_failures=2,
            max_restarts_per_lease=1,
        )
        self.assertEqual(first_worker.run_once()["state"], "running")
        first = first_worker.maintain_running()
        self.assertEqual(first[0]["state"], "temporarily_unresponsive")
        self.assertEqual(
            self.scheduler.lease_recovery_state("nest-a",
                self.scheduler.leases_for_host("host-a")[0]["lease_token"])["health_failures"],
            1,
        )

        replacement = RuntimeWorker(
            self.scheduler, adapter, "host-a", "android",
            health_check_interval_seconds=1,
            health_check_clock=lambda: self.clock.value,
            max_consecutive_health_failures=2,
            max_restarts_per_lease=1,
        )
        self.assertEqual(replacement.recover_owned_leases()[0]["state"], "reattached")
        self.clock.value += 1
        second = replacement.maintain_running()
        self.assertEqual(second[0]["state"], "restarted")
        self.assertEqual(adapter.started, ["nest-a", "nest-a"])
        self.assertEqual(adapter.stopped, ["nest-a"])

if __name__ == "__main__":
    unittest.main()
