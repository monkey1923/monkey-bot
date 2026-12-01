import unittest

from app.rotation import plan_rotation_batches


class RotationPlanningTests(unittest.TestCase):
    def test_batches_ten_instances_at_a_time(self):
        ids = [f"instance-{number:03}" for number in range(23)]
        batches = plan_rotation_batches(ids)
        self.assertEqual([len(batch["instance_ids"]) for batch in batches], [10, 10, 3])
        self.assertEqual(batches[0]["instance_ids"], ids[:10])
        self.assertEqual(batches[1]["instance_ids"], ids[10:20])
        self.assertEqual(batches[2]["instance_ids"], ids[20:])

    def test_each_batch_has_fifteen_minute_window(self):
        batch = plan_rotation_batches(["a", "b"])[0]
        self.assertEqual(batch["duration_seconds"], 900)

    def test_empty_queue_returns_no_batches(self):
        self.assertEqual(plan_rotation_batches([]), [])

    def test_rejects_more_than_ten_concurrent_instances(self):
        with self.assertRaises(ValueError):
            plan_rotation_batches(["a"], max_concurrent=11)

    def test_rejects_sessions_longer_than_fifteen_minutes(self):
        with self.assertRaises(ValueError):
            plan_rotation_batches(["a"], session_minutes=16)

    def test_rejects_duplicate_instance_ids(self):
        with self.assertRaises(ValueError):
            plan_rotation_batches(["a", "a"])

    def test_rejects_more_than_five_hundred_saved_instances(self):
        with self.assertRaises(ValueError):
            plan_rotation_batches([f"i-{number}" for number in range(501)])


if __name__ == "__main__":
    unittest.main()
