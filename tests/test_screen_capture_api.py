import os
import struct
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from fastapi import HTTPException

from app.database import initialize_database, connect
from app.providers import ProviderCapabilities, ProviderInstance
from app import provider_api


def png(width=1080, height=1920):
    return (
        b"\x89PNG\r\n\x1a\n"
        + b"\x00\x00\x00\x0dIHDR"
        + struct.pack(">II", width, height)
    )


class ScreenshotProvider:
    name = "screenshot-test"
    capabilities = ProviderCapabilities(True, True, False, 4)

    def get_instance(self, external_id):
        return ProviderInstance(self.name, external_id, "running")

    def screenshot(self, external_id):
        return png()

    def display_metrics(self, external_id):
        return {"width": 1080, "height": 1920, "density_dpi": 420}

    def read_ui_text(self, external_id):
        return [{"text": "Daily Rewards", "bounds": "[10,20][200,60]"}]

    def type_text(self, external_id, value):
        self.typed = (external_id, value)

    def press_key(self, external_id, keycode):
        self.key_pressed = (external_id, keycode)


class ScreenCaptureApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp.name, "monkey.sqlite3")
        self.db_env = patch.dict(os.environ, {"MONKEY_BOT_DB": self.db_path})
        self.db_env.start()
        initialize_database()
        with connect() as db:
            db.execute(
                """INSERT INTO android_instances
                   (id,name,status,created_at,updated_at)
                   VALUES('instance-1','test','offline','now','now')"""
            )
            db.execute(
                """INSERT INTO provider_resources
                   (instance_id,provider_name,external_id,provider_state,
                    simulated,created_at,updated_at)
                   VALUES('instance-1','screenshot-test','android-1','running',
                          0,'now','now')"""
            )
            now = datetime.now(timezone.utc).isoformat()
            db.execute(
                """UPDATE android_instances SET status='online',
                   runtime_seen_at=?,runtime_verified_at=? WHERE id='instance-1'""",
                (now, now),
            )
        self.original = provider_api.provider_registry
        provider_api.provider_registry = type(self.original)()
        provider_api.provider_registry.register(ScreenshotProvider())

    def tearDown(self):
        provider_api.provider_registry = self.original
        self.db_env.stop()
        self.temp.cleanup()

    def test_returns_validated_live_capture_and_metadata(self):
        image, observation = provider_api._screen_capture("instance-1")
        self.assertTrue(image.startswith(b"\x89PNG"))
        self.assertEqual((observation.width, observation.height), (1080, 1920))
        self.assertEqual(len(observation.sha256), 64)

    def test_rejects_unknown_instance_and_simulated_instance(self):
        with self.assertRaises(HTTPException) as missing:
            provider_api._screen_capture("missing")
        self.assertEqual(missing.exception.status_code, 404)
        with connect() as db:
            db.execute(
                "UPDATE provider_resources SET simulated=1 WHERE instance_id='instance-1'"
            )
        with self.assertRaises(HTTPException) as simulated:
            provider_api._screen_capture("instance-1")
        self.assertEqual(simulated.exception.status_code, 409)

    def test_returns_accessibility_text_for_real_instance(self):
        result = provider_api._read_instance_ui_text("instance-1")
        self.assertEqual(result["source"], "android_accessibility_hierarchy")
        self.assertTrue(result["text_available"])
        self.assertEqual(result["entries"][0]["text"], "Daily Rewards")

    def test_empty_accessibility_tree_is_not_misreported_as_a_screen(self):
        class EmptyTextProvider(ScreenshotProvider):
            def read_ui_text(self, external_id):
                return []
        provider_api.provider_registry = type(self.original)()
        provider_api.provider_registry.register(EmptyTextProvider())
        result = provider_api._read_instance_ui_text("instance-1")
        self.assertFalse(result["text_available"])
        self.assertIn("graphics-rendered", result["warning"])

    def test_allowlisted_android_navigation_keys_reach_verified_provider(self):
        result = provider_api.press_instance_key(
            "instance-1", provider_api.KeyInputRequest(keycode=66)
        )
        self.assertEqual(result["action"], "key")
        self.assertEqual(
            provider_api.provider_registry.get("screenshot-test").key_pressed,
            ("android-1", 66),
        )

    def test_android_key_input_rejects_non_allowlisted_keycodes(self):
        with self.assertRaises(HTTPException) as failure:
            provider_api.press_instance_key(
                "instance-1", provider_api.KeyInputRequest(keycode=26)
            )
        self.assertEqual(failure.exception.status_code, 422)

    def test_manual_text_input_requires_verified_live_android_and_calls_provider(self):
        request = provider_api.TextInputRequest(text="user@example.com")
        result = provider_api.type_instance_text("instance-1", request)
        self.assertEqual(result["action"], "type_text")
        self.assertEqual(result["characters"], len("user@example.com"))
        self.assertEqual(
            provider_api.provider_registry.get("screenshot-test").typed,
            ("android-1", "user@example.com"),
        )

    def test_manual_text_input_rejects_control_characters(self):
        request = provider_api.TextInputRequest(text="line one\nline two")
        with self.assertRaises(HTTPException) as failure:
            provider_api.type_instance_text("instance-1", request)
        self.assertEqual(failure.exception.status_code, 422)

    def test_rejects_screenshot_when_display_metrics_do_not_match(self):
        class MismatchedProvider(ScreenshotProvider):
            def display_metrics(self, external_id):
                return {"width": 720, "height": 1280, "density_dpi": 320}
        provider_api.provider_registry = type(self.original)()
        provider_api.provider_registry.register(MismatchedProvider())
        with self.assertRaises(HTTPException) as failure:
            provider_api._screen_capture("instance-1")
        self.assertEqual(failure.exception.status_code, 409)


if __name__ == "__main__":
    unittest.main()
