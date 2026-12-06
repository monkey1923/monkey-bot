import unittest

from fastapi import HTTPException

from app.local_screen_api import LocalScreenServer


class FakeCapture:
    def __init__(self):
        self.calls = []

    def capture(self, instance_id):
        self.calls.append(instance_id)
        if instance_id != "nest-1":
            raise RuntimeError("Android guest is not an active lease")
        from app.android_session import ScreenCapture
        return ScreenCapture("nest-1", "2026-12-06T12:00:00+00:00", 1080, 2400,
                             b"\x89PNG\r\n\x1a\n" + b"test")


class LocalScreenApiTests(unittest.TestCase):
    def setUp(self):
        self.capture = FakeCapture()
        self.server = LocalScreenServer(self.capture, "a" * 32)
        self.endpoint = next(
            route.endpoint for route in self.server.app.routes
            if getattr(route, "path", None) == "/screen/{instance_id}"
        )

    def test_non_loopback_bind_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "loopback"):
            LocalScreenServer(self.capture, "a" * 32, host="0.0.0.0")

    def test_short_token_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "at least 24"):
            LocalScreenServer(self.capture, "short")

    def test_authentication_required_before_capture(self):
        with self.assertRaises(HTTPException) as error:
            self.endpoint("nest-1", "")
        self.assertEqual(error.exception.status_code, 401)
        self.assertEqual(self.capture.calls, [])

    def test_valid_token_returns_png_with_no_store_headers(self):
        response = self.endpoint("nest-1", "Bearer " + "a" * 32)
        self.assertEqual(response.media_type, "image/png")
        self.assertEqual(response.body, b"\x89PNG\r\n\x1a\n" + b"test")
        self.assertEqual(response.headers["cache-control"], "no-store, private")
        self.assertEqual(response.headers["x-screen-width"], "1080")
        self.assertEqual(self.capture.calls, ["nest-1"])

    def test_inactive_guest_is_conflict(self):
        with self.assertRaises(HTTPException) as error:
            self.endpoint("nest-2", "Bearer " + "a" * 32)
        self.assertEqual(error.exception.status_code, 409)


if __name__ == "__main__":
    unittest.main()
