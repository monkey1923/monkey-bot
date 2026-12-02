import threading
import time
import unittest

from app.rotation_runner import RotationWorkerScheduler


class FakeWorker:
    handlers = {}

    def __init__(self):
        self.calls = 0
        self.fail = False
        self.called = threading.Event()

    def run_once(self):
        self.calls += 1
        self.called.set()
        if self.fail:
            raise RuntimeError("tick failed")
        return {"started": [], "completed": [], "failed": []}


class RotationWorkerSchedulerTests(unittest.TestCase):
    def test_rejects_unsafe_poll_intervals(self):
        worker = FakeWorker()
        for interval in (0, 4, 301):
            with self.assertRaises(ValueError):
                RotationWorkerScheduler(worker, interval_seconds=interval)

    def test_starts_only_one_thread_and_stops_cleanly(self):
        worker = FakeWorker()
        scheduler = RotationWorkerScheduler(worker, interval_seconds=5)
        self.assertTrue(scheduler.start())
        self.assertFalse(scheduler.start())
        self.assertTrue(scheduler.snapshot()["running"])
        self.assertTrue(worker.called.wait(1), "first tick should run immediately")
        self.assertTrue(scheduler.stop(timeout_seconds=1))
        self.assertFalse(scheduler.snapshot()["running"])
        self.assertGreaterEqual(worker.calls, 1)

    def test_runs_ticks_and_reports_status(self):
        worker = FakeWorker()
        scheduler = RotationWorkerScheduler(worker, interval_seconds=5)
        scheduler.interval_seconds = 0.05
        self.assertTrue(scheduler.start())
        self.assertTrue(worker.called.wait(1))
        self.assertTrue(scheduler.stop(timeout_seconds=1))
        snapshot = scheduler.snapshot()
        self.assertGreaterEqual(snapshot["runs"], 1)
        self.assertIsNotNone(snapshot["last_run_at"])
        self.assertEqual(snapshot["last_result"]["started"], [])

    def test_tick_exception_does_not_kill_scheduler(self):
        worker = FakeWorker()
        worker.fail = True
        scheduler = RotationWorkerScheduler(worker, interval_seconds=5)
        scheduler.interval_seconds = 0.05
        self.assertTrue(scheduler.start())
        deadline = time.monotonic() + 1
        while scheduler.snapshot()["last_error"] is None and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertIn("tick failed", scheduler.snapshot()["last_error"])
        self.assertTrue(scheduler.stop(timeout_seconds=1))


if __name__ == "__main__":
    unittest.main()
