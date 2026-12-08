import tempfile
import unittest
from pathlib import Path

from app.host_agent import HostAgent
from app.instance_scheduler import HostCapacity, InstanceScheduler
from app.runtime_worker import RuntimeWorker


class FakeAdapter:
    def __init__(self):
        self.running = set()
        self.stopped = []

    def start(self, instance_id):
        self.running.add(instance_id)

    def stop(self, instance_id):
        self.running.discard(instance_id)
        self.stopped.append(instance_id)

    def is_process_running(self, instance_id):
        return instance_id in self.running


class HostAgentTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.scheduler = InstanceScheduler(
            Path(self.tempdir.name) / "agent.sqlite3", active_limit=160, lease_seconds=30
        )
        self.scheduler.enqueue("nest-1", "android", 1, 512, 100)
        self.capacity = HostCapacity("host-1", "android", 8, 8192, 10000, 4)
        self.adapter = FakeAdapter()
        self.worker = RuntimeWorker(self.scheduler, self.adapter, "host-1", "android")
        self.agent = HostAgent(self.worker, lambda: self.capacity, poll_seconds=0.1)

    def test_agent_registers_host_and_dispatches_one_guest(self):
        result = self.agent.run_once()
        self.assertEqual(result["dispatch"]["state"], "running")
        snapshot = self.scheduler.snapshot()
        self.assertEqual(snapshot["hosts"][0]["host_id"], "host-1")
        self.assertEqual(snapshot["states"]["running"], 1)


    def test_blocked_readiness_prevents_new_dispatch(self):
        self.agent.capacity_provider = lambda: HostCapacity(
            "host-1", "android", 0, 0, 0, 0,
            readiness_status="blocked",
            readiness_blockers=("KVM is unavailable",),
        )
        result = self.agent.run_once()
        self.assertEqual(result["state"], "readiness_blocked")
        self.assertEqual(result["dispatch"]["state"], "skipped")
        self.assertEqual(result["readiness_blockers"], ["KVM is unavailable"])
        snapshot = self.scheduler.snapshot()
        self.assertEqual(snapshot["states"]["queued"], 1)
        self.assertEqual(snapshot["states"].get("running", 0), 0)
        self.assertEqual(snapshot["hosts"][0]["max_instances"], 0)

    def test_blocked_readiness_still_renews_existing_guest_lease(self):
        self.agent.run_once()
        self.agent.capacity_provider = lambda: HostCapacity(
            "host-1", "android", 0, 0, 0, 0,
            readiness_status="blocked",
            readiness_blockers=("KVM became unavailable",),
        )
        result = self.agent.run_once()
        self.assertEqual(result["state"], "readiness_blocked")
        self.assertEqual(result["renewals"][0]["state"], "renewed")
        self.assertEqual(result["dispatch"]["state"], "skipped")
        self.assertEqual(self.adapter.running, {"nest-1"})

    def test_dispatch_resumes_after_readiness_is_restored(self):
        self.agent.run_once()
        self.scheduler.enqueue("nest-2", "android", 1, 512, 100)
        self.agent.capacity_provider = lambda: HostCapacity(
            "host-1", "android", 0, 0, 0, 0,
            readiness_status="blocked",
            readiness_blockers=("KVM is unavailable",),
        )
        blocked = self.agent.run_once()
        self.assertEqual(blocked["dispatch"]["state"], "skipped")
        self.agent.capacity_provider = lambda: self.capacity
        restored = self.agent.run_once()
        self.assertEqual(restored["dispatch"]["state"], "running")
        self.assertEqual(self.adapter.running, {"nest-1", "nest-2"})

    def test_blocked_readiness_renews_guest_that_is_still_booting(self):
        class BootingAdapter(FakeAdapter):
            def is_booted(self, instance_id):
                return False

        adapter = BootingAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-1", "android")
        agent = HostAgent(worker, lambda: self.capacity, poll_seconds=0.1)
        first = agent.run_once()
        self.assertEqual(first["dispatch"]["state"], "booting")
        agent.capacity_provider = lambda: HostCapacity(
            "host-1", "android", 0, 0, 0, 0,
            readiness_status="blocked",
            readiness_blockers=("RAM below minimum",),
        )
        blocked = agent.run_once()
        self.assertEqual(blocked["state"], "readiness_blocked")
        self.assertEqual(blocked["starting_renewals"][0]["state"], "renewed")
        self.assertEqual(blocked["dispatch"]["state"], "skipped")
        self.assertIn("nest-1", worker._starting_leases)
    def test_incomplete_recovery_blocks_new_guest_dispatch(self):
        class CannotInspectAdapter(FakeAdapter):
            def is_process_running(self, instance_id):
                raise AssertionError("probe must not be called for unsupported adapter")

        adapter = CannotInspectAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-1", "android")
        # Simulate a coordinator lease left by a previous worker, while this
        # adapter cannot inspect process state to determine whether it is live.
        class UnsupportedRecoveryWorker(RuntimeWorker):
            def recover_owned_leases(self):
                return [{"state": "blocked", "reason": "process inspection unavailable"}]

        worker = UnsupportedRecoveryWorker(self.scheduler, adapter, "host-1", "android")
        agent = HostAgent(worker, lambda: self.capacity, poll_seconds=0.1)
        result = agent.run_once()
        self.assertEqual(result["dispatch"]["state"], "skipped")
        self.assertIn("recovery", result)
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)
        self.assertEqual(self.scheduler.snapshot()["states"].get("running", 0), 0)
        # A subsequent successful recovery permits dispatch again.
        worker.recover_owned_leases = lambda: []
        resumed = agent.run_once()
        self.assertEqual(resumed["dispatch"]["state"], "running")

    def test_quarantined_recovery_guest_does_not_block_other_profiles(self):
        self.scheduler.register_host(self.capacity)
        self.scheduler.heartbeat("host-1")
        first = RuntimeWorker(self.scheduler, self.adapter, "host-1", "android")
        self.assertEqual(first.run_once()["state"], "running")
        self.scheduler.enqueue("nest-2", "android", 1, 512, 100)

        class PartiallyUninspectableAdapter(FakeAdapter):
            def __init__(self):
                super().__init__()
                self.running.add("nest-1")
            def is_process_running(self, instance_id):
                if instance_id == "nest-1":
                    raise RuntimeError("ADB transport unavailable")
                return instance_id in self.running

        adapter = PartiallyUninspectableAdapter()
        worker = RuntimeWorker(self.scheduler, adapter, "host-1", "android")
        agent = HostAgent(worker, lambda: self.capacity, poll_seconds=0.1)
        result = agent.run_once()

        self.assertEqual(result["recovery"][0]["state"], "quarantined")
        # A quarantined guest is deliberately not treated as reconciled:
        # its process state is unknown, so this host must not start another.
        self.assertEqual(result["dispatch"]["state"], "skipped")
        snapshot = self.scheduler.snapshot()
        self.assertEqual(snapshot["states"]["orphaned"], 1)
        self.assertEqual(snapshot["states"].get("queued", 0), 1)
        self.assertEqual(adapter.running, {"nest-1"})

    def test_agent_restart_recovers_existing_guest_before_dispatch(self):
        first_worker = RuntimeWorker(self.scheduler, self.adapter, "host-1", "android")
        first_agent = HostAgent(first_worker, lambda: self.capacity, poll_seconds=0.1)
        self.assertEqual(first_agent.run_once()["dispatch"]["state"], "running")
        first_agent.stop()
        restarted_worker = RuntimeWorker(self.scheduler, self.adapter, "host-1", "android")
        restarted_agent = HostAgent(restarted_worker, lambda: self.capacity, poll_seconds=0.1)
        result = restarted_agent.run_once()
        self.assertEqual(result["recovery"][0]["state"], "reattached")
        self.assertEqual(result["renewals"][0]["state"], "renewed")
        self.assertEqual(result["dispatch"]["state"], "idle")
        self.assertEqual(self.adapter.running, {"nest-1"})

    def test_second_agent_cannot_recover_or_dispatch_while_owner_is_live(self):
        first = self.agent.run_once()
        self.assertEqual(first["dispatch"]["state"], "running")
        second_worker = RuntimeWorker(self.scheduler, self.adapter, "host-1", "android")
        second = HostAgent(second_worker, lambda: self.capacity, poll_seconds=0.1)
        result = second.run_once()
        self.assertEqual(result["state"], "ownership_held_elsewhere")
        self.assertEqual(result["dispatch"]["state"], "skipped")
        self.assertFalse(second_worker._running_leases)
        self.assertEqual(self.adapter.running, {"nest-1"})
        self.agent.stop()
        self.assertEqual(second.run_once()["dispatch"]["state"], "idle")

    def test_replacement_agent_takes_over_expired_owner_without_old_agent_stopping_guest(self):
        first = self.agent.run_once()
        self.assertEqual(first["dispatch"]["state"], "running")

        with self.scheduler._connect() as db:
            db.execute(
                "UPDATE runtime_host_agent_ownership SET lease_expires=? WHERE host_id=?",
                (self.scheduler.clock() - 1, "host-1"),
            )

        replacement_worker = RuntimeWorker(
            self.scheduler, self.adapter, "host-1", "android"
        )
        replacement = HostAgent(
            replacement_worker, lambda: self.capacity, poll_seconds=0.1
        )
        takeover = replacement.run_once()
        self.assertEqual(takeover["recovery"][0]["state"], "reattached")
        self.assertEqual(takeover["renewals"][0]["state"], "renewed")
        self.assertEqual(self.adapter.running, {"nest-1"})

        stale = self.agent.run_once()
        self.assertEqual(stale["state"], "ownership_held_elsewhere")
        self.assertEqual(self.adapter.stopped, [])
        self.assertEqual(self.adapter.running, {"nest-1"})

    def test_agent_processes_one_screenshot_for_active_guest(self):
        class FakeCapture:
            def __init__(self):
                self.instances = []
            def capture(self, instance_id):
                self.instances.append(instance_id)
                class Capture:
                    png = b"png"
                    width = 100
                    height = 200
                    captured_at = "2026-12-06T12:00:00+00:00"
                return Capture()

        self.agent.run_once()
        captured = FakeCapture()
        requests = [{"request_id": "request-1", "instance_id": "nest-1"}]
        completed = []
        failed = []
        self.scheduler.next_screen_request = lambda host_id: requests.pop(0) if requests else None
        self.scheduler.complete_screen_request = lambda *args: completed.append(args) or True
        self.scheduler.fail_screen_request = lambda *args: failed.append(args) or True
        self.agent.screen_capture_service = captured
        result = self.agent.process_screen_request()
        self.assertEqual(result["state"], "completed")
        self.assertEqual(captured.instances, ["nest-1"])
        self.assertEqual(completed[0][0:2], ("host-1", "request-1"))
        self.assertEqual(failed, [])

    def test_slow_screenshot_is_not_published_after_guest_lease_expires(self):
        self.agent.run_once()
        now = [self.scheduler.clock()]
        self.scheduler.clock = lambda: now[0]

        class SlowCapture:
            def capture(inner_self, instance_id):
                now[0] += 31
                class Capture:
                    png = b"png"
                    width = 100
                    height = 200
                    captured_at = "2026-12-06T12:00:00+00:00"
                return Capture()

        requests = [{"request_id": "slow-request", "instance_id": "nest-1"}]
        completed = []
        failed = []
        self.scheduler.next_screen_request = lambda host_id: requests.pop(0) if requests else None
        self.scheduler.complete_screen_request = lambda *args: completed.append(args) or True
        self.scheduler.fail_screen_request = lambda *args: failed.append(args) or True
        self.agent.screen_capture_service = SlowCapture()

        result = self.agent.process_screen_request()
        self.assertEqual(result["state"], "lease_lost_unmanaged")
        self.assertEqual(completed, [])
        self.assertEqual(failed, [])
        self.assertEqual(self.scheduler.snapshot()["states"]["running"], 1)

    def test_agent_refuses_screenshot_for_guest_without_active_lease(self):
        class FakeCapture:
            def capture(self, instance_id):
                raise AssertionError("capture must not be attempted")
        requests = [{"request_id": "request-2", "instance_id": "not-running"}]
        failed = []
        self.scheduler.next_screen_request = lambda host_id: requests.pop(0) if requests else None
        self.scheduler.complete_screen_request = lambda *args: True
        self.scheduler.fail_screen_request = lambda *args: failed.append(args) or True
        self.agent.screen_capture_service = FakeCapture()
        result = self.agent.process_screen_request()
        self.assertEqual(result["state"], "failed")
        self.assertEqual(failed[0][0:2], ("host-1", "request-2"))


    def test_screenshot_poll_failure_does_not_block_dispatch_or_next_tick(self):
        self.agent.screen_capture_service = object()
        calls = []
        self.scheduler.next_screen_request = lambda host_id: (_ for _ in ()).throw(
            RuntimeError("screen endpoint unavailable")
        )
        self.scheduler.complete_screen_request = lambda *args: True
        self.scheduler.fail_screen_request = lambda *args: True
        result = self.agent.run_once()
        self.assertEqual(result["screen"]["state"], "error")
        self.assertEqual(result["dispatch"]["state"], "running")
        # The failed screen poll is rate-limited; the scheduler tick still runs.
        result = self.agent.run_once()
        self.assertEqual(result["screen"]["state"], "deferred")
        self.assertEqual(result["renewals"][0]["state"], "renewed")

    def test_screenshot_poll_is_deferred_when_not_due(self):
        self.agent.screen_capture_service = object()
        polls = []
        self.scheduler.next_screen_request = lambda host_id: polls.append(host_id) or None
        self.scheduler.complete_screen_request = lambda *args: True
        self.scheduler.fail_screen_request = lambda *args: True
        first = self.agent.run_once()
        second = self.agent.run_once()
        self.assertEqual(first["screen"]["state"], "idle")
        self.assertEqual(second["screen"]["state"], "deferred")
        self.assertEqual(polls, ["host-1"])

    def test_agent_rejects_capacity_for_another_host(self):
        self.agent.capacity_provider = lambda: HostCapacity(
            "wrong-host", "android", 8, 8192, 10000, 4
        )
        with self.assertRaises(ValueError):
            self.agent.run_once()

    def test_worker_renews_active_guest_lease(self):
        self.agent.run_once()
        self.assertEqual(self.worker.maintain_running()[0]["state"], "renewed")

    def test_worker_releases_guest_if_process_exits(self):
        self.agent.run_once()
        self.adapter.running.clear()
        self.assertEqual(self.worker.maintain_running()[0]["state"], "process_exited")
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)

    def test_shutdown_stops_guest_and_releases_capacity(self):
        self.agent.run_once()
        self.assertEqual(self.worker.stop_all(), ["nest-1"])
        self.assertEqual(self.adapter.stopped, ["nest-1"])
        self.assertEqual(self.scheduler.snapshot()["states"]["stopped"], 1)

    def test_run_forever_retries_errors_with_bounded_exponential_backoff(self):
        delays = []
        errors = []
        class StopAfterThreeWaits:
            def __init__(self):
                self.calls = 0
            def clear(self):
                self.calls = 0
            def is_set(self):
                return self.calls >= 3
            def set(self):
                self.calls = 3
            def wait(self, delay):
                delays.append(delay)
                self.calls += 1
                return False

        self.agent._stop = StopAfterThreeWaits()
        outcomes = iter([RuntimeError("coordinator offline"), RuntimeError("still offline"), None])
        def attempt():
            outcome = next(outcomes)
            if outcome:
                raise outcome
            self.agent.stop()
        self.agent.run_once = attempt
        self.agent.max_backoff_seconds = 0.4
        self.agent.on_error = lambda exc, delay: errors.append((str(exc), delay))
        self.agent.run_forever()
        self.assertEqual(delays, [0.1, 0.2, 0.1])
        self.assertEqual([item[0] for item in errors], ["coordinator offline", "still offline"])



    def test_restarted_agent_recovers_and_renews_guest_while_readiness_blocked(self):
        first_worker = RuntimeWorker(self.scheduler, self.adapter, "host-1", "android")
        first_agent = HostAgent(first_worker, lambda: self.capacity, poll_seconds=0.1)
        self.assertEqual(first_agent.run_once()["dispatch"]["state"], "running")
        first_agent.stop()

        blocked_capacity = HostCapacity(
            "host-1", "android", 0, 0, 0, 0,
            readiness_status="blocked",
            readiness_blockers=("KVM temporarily unavailable",),
        )
        replacement_worker = RuntimeWorker(self.scheduler, self.adapter, "host-1", "android")
        replacement_agent = HostAgent(
            replacement_worker, lambda: blocked_capacity, poll_seconds=0.1
        )
        result = replacement_agent.run_once()

        self.assertEqual(result["state"], "readiness_blocked")
        self.assertEqual(result["recovery"][0]["state"], "reattached")
        self.assertEqual(result["renewals"][0]["state"], "renewed")
        self.assertEqual(result["dispatch"]["state"], "skipped")
        self.assertTrue(replacement_worker.is_active("nest-1"))
        self.assertEqual(self.adapter.running, {"nest-1"})
        self.assertEqual(self.scheduler.snapshot()["states"]["running"], 1)


    def test_unknown_recovery_state_blocks_new_dispatch(self):
        self.worker.recover_owned_leases = lambda: [
            {"instance_id": "mystery", "state": "unsupported_state"}
        ]
        result = self.agent.run_once()
        self.assertEqual(result["dispatch"]["state"], "skipped")
        self.assertEqual(result["dispatch"]["reason"], "host lease recovery is incomplete")
        self.assertFalse(self.agent._recovery_complete)
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)

    def test_invalid_lease_recovery_state_is_not_treated_as_safe(self):
        self.assertTrue(HostAgent._recovery_incomplete([
            {"instance_id": "bad-lease", "state": "invalid_lease"}
        ]))
        self.assertFalse(HostAgent._recovery_incomplete([
            {"instance_id": "live", "state": "reattached"},
            {"instance_id": "gone", "state": "process_absent_requeued"},
        ]))

if __name__ == "__main__":
    unittest.main()
