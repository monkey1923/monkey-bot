import unittest
from pathlib import Path


class RotationReviewDashboardTests(unittest.TestCase):
    def test_rotation_dashboard_exposes_operator_review_panel(self):
        html = (Path(__file__).parents[1] / "app" / "static" / "rotation.html").read_text()
        self.assertIn('id="review-panel"', html)
        self.assertIn('id="review-summary"', html)
        self.assertIn('id="review-evidence"', html)
        self.assertIn('data-review=', html)
        self.assertIn("/observations", html)
        self.assertIn("Observed labels:", html)

    def test_review_panel_displays_screenshot_fingerprint_metadata(self):
        html = (Path(__file__).parents[1] / "app" / "static" / "rotation.html").read_text()
        self.assertIn("Visual evidence:", html)
        self.assertIn("Screenshot fingerprint:", html)
        self.assertIn("shot.sha256", html)
        self.assertIn("shot.width", html)
        self.assertIn("shot.height", html)

    def test_review_evidence_is_rendered_as_escaped_text(self):
        html = (Path(__file__).parents[1] / "app" / "static" / "rotation.html").read_text()
        self.assertIn("esc((o.evidence.text_labels||[]).join", html)
        self.assertIn("esc(o.reason)", html)


if __name__ == "__main__":
    unittest.main()
