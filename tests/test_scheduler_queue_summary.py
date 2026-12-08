"""Regression tests for queue-level operator visibility."""
import tempfile
import unittest
from pathlib import Path

from app.instance_scheduler import HostCapacity, InstanceScheduler


class QueueSummaryTests(unittest.TestCase):
    def test_snapshot_counts_paused_and_cooling_down_profiles(self):
        with tempfile.TemporaryDirectory() as directory:
            now = [1_000.0]
            scheduler = InstanceScheduler(
                Path(directory) / "queue.sqlite3",
                clock=lambda: now[0],
            )
            scheduler.register_host(
                HostCapacity("queue-host", "android", 8, 8192, 10000, 4,
                             readiness_status="ready")
            )
            scheduler.enqueue("paused-profile", "android")
            scheduler.enqueue("retry-profile", "android")
            self.assertTrue(scheduler.set_profile_paused("paused-profile", True))

            assignment = scheduler.schedule(limit=1, host_id="queue-host")[0]
            self.assertEqual(assignment["instance_id"], "retry-profile")
            self.assertTrue(scheduler.release(
                "retry-profile", assignment["lease_token"],
                "simulated startup failure", host_id="queue-host",
            ))

            snapshot = scheduler.snapshot()
            self.assertEqual(snapshot["queued_profiles"], 2)
            self.assertEqual(snapshot["paused_profiles"], 1)
            self.assertEqual(snapshot["cooldown_profiles"], 1)

            now[0] += 31
            refreshed = scheduler.snapshot()
            self.assertEqual(refreshed["paused_profiles"], 1)
            self.assertEqual(refreshed["cooldown_profiles"], 0)


if __name__ == "__main__":
    unittest.main()
