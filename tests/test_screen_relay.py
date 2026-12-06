import tempfile
import unittest
from pathlib import Path

from app.screen_relay import ScreenRelay


class ScreenRelayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.clock_value = 100.0
        self.relay = ScreenRelay(Path(self.temp.name) / "relay.sqlite3",
                                 clock=lambda: self.clock_value,
                                 max_result_bytes=1024)

    def tearDown(self):
        self.temp.cleanup()

    def test_host_can_claim_only_its_own_request(self):
        request = self.relay.create("host-a", "nest-1")
        self.assertIsNone(self.relay.claim_next("host-b"))
        claimed = self.relay.claim_next("host-a")
        self.assertEqual(claimed["request_id"], request["request_id"])
        self.assertEqual(claimed["instance_id"], "nest-1")
        self.assertIsNone(self.relay.claim_next("host-a"))

    def test_duplicate_active_request_reuses_existing_request(self):
        first = self.relay.create("host-a", "nest-1")
        claimed = self.relay.claim_next("host-a")
        duplicate = self.relay.create("host-a", "nest-1")
        self.assertEqual(duplicate["request_id"], first["request_id"])
        self.assertTrue(duplicate["reused"])
        self.assertEqual(duplicate["state"], "processing")
        self.assertEqual(claimed["request_id"], duplicate["request_id"])

    def test_host_queue_is_bounded(self):
        for index in range(20):
            self.relay.create("host-a", f"nest-{index}")
        with self.assertRaisesRegex(ValueError, "queue is full"):
            self.relay.create("host-a", "nest-overflow")
        # A different host has an independent queue budget.
        self.assertFalse(self.relay.create("host-b", "nest-1")["reused"])

    def test_get_marks_expired_processing_request(self):
        request = self.relay.create("host-a", "nest-1", ttl_seconds=1)
        self.relay.claim_next("host-a")
        self.clock_value += 2
        self.assertEqual(self.relay.get(request["request_id"])["state"], "expired")

    def test_result_is_returned_only_after_matching_host_completes(self):
        request = self.relay.create("host-a", "nest-1")
        self.relay.claim_next("host-a")
        self.assertFalse(self.relay.complete("host-b", request["request_id"],
                                             b"png", 100, 200, "now"))
        self.assertTrue(self.relay.complete("host-a", request["request_id"],
                                            b"png", 100, 200, "now"))
        result = self.relay.get(request["request_id"])
        self.assertEqual(result["state"], "completed")
        self.assertEqual(result["png"], b"png")
        self.assertEqual((result["width"], result["height"]), (100, 200))

    def test_expired_request_cannot_be_claimed_or_completed(self):
        request = self.relay.create("host-a", "nest-1", ttl_seconds=1)
        self.relay.claim_next("host-a")
        self.clock_value += 2
        self.assertFalse(self.relay.complete("host-a", request["request_id"],
                                             b"png", 10, 10, "now"))
        self.assertEqual(self.relay.get(request["request_id"])["state"], "expired")

    def test_result_size_and_dimensions_are_bounded(self):
        request = self.relay.create("host-a", "nest-1")
        self.relay.claim_next("host-a")
        with self.assertRaisesRegex(ValueError, "size limit"):
            self.relay.complete("host-a", request["request_id"], b"x" * 1025,
                                10, 10, "now")
        with self.assertRaisesRegex(ValueError, "dimensions"):
            self.relay.complete("host-a", request["request_id"], b"x", 9000, 10, "now")

    def test_invalid_ttl_rejected(self):
        with self.assertRaises(ValueError):
            self.relay.create("host-a", "nest-1", ttl_seconds=0)


if __name__ == "__main__":
    unittest.main()
