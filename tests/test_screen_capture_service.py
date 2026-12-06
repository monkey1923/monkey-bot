import struct
import unittest

from app.screen_capture_service import CapturePolicy, ScreenCaptureService


class FakeSession:
    def __init__(self):
        self.active = {"nest-1"}
        self.calls = []
        self.png = (
            bytes([137, 80, 78, 71, 13, 10, 26, 10])
            + b"\x00\x00\x00\x0dIHDR"
            + struct.pack(">II", 1080, 2400)
            + b"\x08\x06\x00\x00\x00"
        )

    def capture(self, instance_id):
        self.calls.append(instance_id)
        if instance_id not in self.active:
            raise RuntimeError("Android guest is not an active lease")
        from app.android_session import ScreenCapture
        from datetime import datetime, timezone
        return ScreenCapture(instance_id, datetime.now(timezone.utc).isoformat(),
                             1080, 2400, self.png)


class ScreenCaptureServiceTests(unittest.TestCase):
    def setUp(self):
        self.clock_value = 10.0
        self.session = FakeSession()
        self.service = ScreenCaptureService(
            self.session,
            CapturePolicy(min_interval_seconds=1, max_png_bytes=4096, max_dimension=3000),
            clock=lambda: self.clock_value,
        )

    def test_capture_returns_screen_for_active_guest(self):
        capture = self.service.capture("nest-1")
        self.assertEqual((capture.width, capture.height), (1080, 2400))
        self.assertEqual(self.session.calls, ["nest-1"])

    def test_rate_limit_is_per_instance(self):
        self.service.capture("nest-1")
        with self.assertRaisesRegex(RuntimeError, "rate limit"):
            self.service.capture("nest-1")
        self.assertEqual(self.session.calls, ["nest-1"])

    def test_another_instance_has_independent_rate_limit(self):
        self.session.active.add("nest-2")
        self.service.capture("nest-1")
        self.service.capture("nest-2")
        self.assertEqual(self.session.calls, ["nest-1", "nest-2"])

    def test_released_guest_is_rejected_by_session(self):
        self.session.active.clear()
        with self.assertRaisesRegex(RuntimeError, "active lease"):
            self.service.capture("nest-1")

    def test_oversized_capture_is_rejected_and_not_rate_limited(self):
        self.session.png = b"x" * 4097
        with self.assertRaisesRegex(RuntimeError, "size limit"):
            self.service.capture("nest-1")
        self.session.png = self.session.png[:24]
        self.clock_value += 1
        # Invalid dimensions are rejected by the session in production; this
        # fake demonstrates that a rejected size check did not consume quota.
        self.assertEqual(self.service._last_capture, {})

    def test_forget_clears_rate_limit(self):
        self.service.capture("nest-1")
        self.service.forget("nest-1")
        self.service.capture("nest-1")
        self.assertEqual(self.session.calls, ["nest-1", "nest-1"])


if __name__ == "__main__":
    unittest.main()
