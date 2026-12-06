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
        self.assertEqual(self.relay.get(request["request_id"])["state"], "processing")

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
