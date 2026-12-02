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

    def test_dashboard_has_authenticated_live_screenshot_inspector(self):
        html = (Path(__file__).parents[1] / "app" / "static" / "rotation.html").read_text()
        self.assertIn('id="screen-instance"', html)
        self.assertIn('id="capture-screen"', html)
        self.assertIn('id="live-screen"', html)
        self.assertIn("'/screenshot'", html)
        self.assertIn("'Authorization':'Bearer '+token", html)
        self.assertIn("URL.createObjectURL(blob)", html)
        self.assertIn("No game actions were sent.", html)

    def test_dashboard_can_read_and_safely_display_live_accessibility_text(self):
        html = (Path(__file__).parents[1] / "app" / "static" / "rotation.html").read_text()
        self.assertIn('id="read-screen-text"', html)
        self.assertIn('id="ui-text-content"', html)
        self.assertIn("'/api/instances/'+encodeURIComponent(instanceId)+'/ui-text'", html)
        self.assertIn("$('ui-text-content').textContent=", html)
        self.assertIn("No accessibility labels were exposed", html)

    def test_review_panel_displays_screenshot_fingerprint_metadata(self):
        html = (Path(__file__).parents[1] / "app" / "static" / "rotation.html").read_text()
        self.assertIn("Visual evidence:", html)
        self.assertIn("Screenshot fingerprint:", html)
        self.assertIn("shot.sha256", html)
        self.assertIn("shot.width", html)
        self.assertIn("shot.height", html)

    def test_android_emulator_controls_support_refresh_and_letterbox_aware_taps(self):
        html = (Path(__file__).parents[1] / "app" / "static" / "index.html").read_text()
        self.assertIn('id="refresh-android-screen"', html)
        self.assertIn("async function refreshAndroidScreen(id)", html)
        self.assertIn("const renderedWidth=image.naturalWidth*scale", html)
        self.assertIn("const offsetX=(rect.width-renderedWidth)/2", html)
        self.assertIn("const offsetY=(rect.height-renderedHeight)/2", html)
        self.assertIn("/input/tap", html)
        self.assertIn('id="android-launch-form"', html)
        self.assertIn("/launch-app", html)
        self.assertIn("Enter a valid Android package name", html)

    def test_review_evidence_is_rendered_as_escaped_text(self):
        html = (Path(__file__).parents[1] / "app" / "static" / "rotation.html").read_text()
        self.assertIn("esc((o.evidence.text_labels||[]).join", html)
        self.assertIn("esc(o.reason)", html)


if __name__ == "__main__":
    unittest.main()
