import struct
import unittest

from app.android_session import AndroidAutomationSession


class FakeDevice:
    def __init__(self):
        self.calls = []
        self.png = (
            bytes([137, 80, 78, 71, 13, 10, 26, 10])
            + b"\x00\x00\x00\x0dIHDR"
            + struct.pack(">II", 1080, 2400)
            + b"\x08\x06\x00\x00\x00"
        )

    def tap(self, *args):
        self.calls.append(("tap", args))

    def swipe(self, *args):
        self.calls.append(("swipe", args))

    def keyevent(self, *args):
        self.calls.append(("keyevent", args))

    def text(self, *args):
        self.calls.append(("text", args))

    def screenshot(self, *args):
        self.calls.append(("screenshot", args))
        return self.png


class AndroidAutomationSessionTests(unittest.TestCase):
    def setUp(self):
        self.device = FakeDevice()
        self.active = {"nest-1"}
        self.session = AndroidAutomationSession(
            self.device, lambda instance_id: instance_id in self.active
        )

    def test_controls_route_only_for_active_guest(self):
        self.session.tap("nest-1", 20, 30)
        self.session.swipe("nest-1", 1, 2, 3, 4, 500)
        self.session.keyevent("nest-1", "KEYCODE_BACK")
        self.session.text("nest-1", "hello")
        self.assertEqual([call[0] for call in self.device.calls],
                         ["tap", "swipe", "keyevent", "text"])

    def test_inactive_guest_cannot_receive_input_or_screenshot(self):
        with self.assertRaisesRegex(RuntimeError, "not an active lease"):
            self.session.tap("nest-2", 1, 1)
        with self.assertRaisesRegex(RuntimeError, "not an active lease"):
            self.session.capture("nest-2")
        self.assertEqual(self.device.calls, [])

    def test_capture_returns_dimensions_timestamp_and_png(self):
        capture = self.session.capture("nest-1")
        self.assertEqual((capture.width, capture.height), (1080, 2400))
        self.assertTrue(capture.captured_at.endswith("+00:00"))
        self.assertEqual(capture.png, self.device.png)

    def test_capture_rejects_malformed_png_header(self):
        self.device.png = b"not a png"
        with self.assertRaisesRegex(RuntimeError, "PNG IHDR"):
            self.session.capture("nest-1")


if __name__ == "__main__":
    unittest.main()
