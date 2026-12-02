import struct
import unittest

from app.screen_observation import (
    ScreenObservationError,
    observe_screenshot,
)


def png_header(width=1080, height=1920):
    return (
        b"\x89PNG\r\n\x1a\n"
        + b"\x00\x00\x00\x0dIHDR"
        + struct.pack(">II", width, height)
    )


class ScreenObservationTests(unittest.TestCase):
    def test_extracts_dimensions_hash_and_timestamp(self):
        image = png_header()
        observed = observe_screenshot(
            image, expected_metrics={"width": 1080, "height": 1920, "density_dpi": 420}
        )
        self.assertEqual((observed.width, observed.height), (1080, 1920))
        self.assertEqual(len(observed.sha256), 64)
        self.assertTrue(observed.captured_at)

    def test_rejects_truncated_or_non_png_data(self):
        for image in (b"", b"not a png", png_header()[:20]):
            with self.subTest(image=image):
                with self.assertRaises(ScreenObservationError):
                    observe_screenshot(image)

    def test_rejects_display_metric_mismatch(self):
        with self.assertRaises(ScreenObservationError):
            observe_screenshot(
                png_header(),
                expected_metrics={"width": 720, "height": 1280},
            )

    def test_rejects_unsafe_dimensions(self):
        with self.assertRaises(ScreenObservationError):
            observe_screenshot(png_header(width=20000))

    def test_same_capture_has_stable_hash(self):
        image = png_header()
        first = observe_screenshot(image)
        second = observe_screenshot(image)
        self.assertEqual(first.sha256, second.sha256)


if __name__ == "__main__":
    unittest.main()
