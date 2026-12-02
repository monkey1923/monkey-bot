import unittest

from app.rotation import plan_rotation_batches


class RotationPlanningTests(unittest.TestCase):
    def test_default_batches_ten_instances_at_a_time(self):
        ids = [f"instance-{number:03}" for number in range(23)]
        batches = plan_rotation_batches(ids)
        self.assertEqual([len(batch["instance_ids"]) for batch in batches], [10, 10, 3])

    def test_operator_can_raise_concurrency_to_twenty(self):
        ids = [f"instance-{number:03}" for number in range(45)]
        batches = plan_rotation_batches(ids, max_concurrent=20)
        self.assertEqual([len(batch["instance_ids"]) for batch in batches], [20, 20, 5])

    def test_fifteen_minute_window(self):
        self.assertEqual(plan_rotation_batches([f"i-{n}" for n in range(10)])[0]["duration_seconds"], 900)

    def test_rejects_invalid_limits_duplicates_and_over_capacity(self):
        for value in (9, 21):
            with self.assertRaises(ValueError):
                plan_rotation_batches([f"i-{n}" for n in range(20)], max_concurrent=value)
        with self.assertRaises(ValueError):
            plan_rotation_batches([f"i-{n}" for n in range(501)])
        with self.assertRaises(ValueError):
            plan_rotation_batches([f"i-{n}" for n in range(10)] + ["i-0"])
        with self.assertRaises(ValueError):
            plan_rotation_batches([f"i-{n}" for n in range(10)], session_minutes=16)


if __name__ == "__main__":
    unittest.main()
