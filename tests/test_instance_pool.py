import unittest

from app.instance_pool import InstancePoolPolicy, PoolSnapshot


class InstancePoolPolicyTests(unittest.TestCase):
    def test_user_capacity_targets_are_defaults(self):
        policy = InstancePoolPolicy()
        self.assertEqual(policy.registered_capacity, 500)
        self.assertEqual(policy.rotation_target, 160)
        self.assertEqual(policy.default_concurrency, 160)
        self.assertEqual(policy.maximum_concurrency, 160)

    def test_rejects_rotation_pool_larger_than_registry(self):
        with self.assertRaises(ValueError):
            InstancePoolPolicy(registered_capacity=100, rotation_target=160)

    def test_rejects_concurrency_outside_policy(self):
        with self.assertRaises(ValueError):
            InstancePoolPolicy(default_concurrency=0)
        with self.assertRaises(ValueError):
            InstancePoolPolicy(default_concurrency=160, maximum_concurrency=161)

    def test_simulated_or_unverified_instances_do_not_count_as_ready(self):
        snapshot = PoolSnapshot.from_instances([
            # A stopped environment that passed its first runtime check-in
            # remains in the persistent rotation pool.
            {"status": "offline", "runtime_seen_at": None,
             "runtime_verified_at": "2026-12-01T12:00:00Z",
             "provider_state": "exited", "provider_instance_id": "cloud-1"},
            # Online but never runtime-verified is not counted as usable.
            {"status": "online", "runtime_seen_at": "2026-12-01T12:00:00Z",
             "runtime_verified_at": None, "provider_state": "running",
             "provider_instance_id": "cloud-2"},
            {"status": "online", "runtime_seen_at": "2026-12-01T12:00:00Z",
             "runtime_verified_at": "2026-12-01T12:00:00Z",
             "provider_state": "running", "provider_instance_id": "sim-1",
             "simulated": True},
            {"status": "planned"},
        ])
        self.assertEqual(snapshot.registered, 4)
        self.assertEqual(snapshot.provider_backed, 2)
        self.assertEqual(snapshot.runtime_verified, 1)
        self.assertEqual(snapshot.rotation_ready, 1)
        self.assertEqual(snapshot.online_now, 0)
        self.assertEqual(snapshot.simulated, 1)
        self.assertEqual(snapshot.rotation_slots_remaining, 159)
        self.assertEqual(snapshot.registered_slots_remaining, 496)


if __name__ == "__main__":
    unittest.main()
