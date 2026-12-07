import io
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from scripts.reconcile_runtime_leases import maintenance_url, run


class RuntimeLeaseMaintenanceCliTests(unittest.TestCase):
    def test_requires_https_for_remote_coordinator(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            maintenance_url("http://coordinator.example")

    def test_allows_loopback_http(self):
        self.assertEqual(
            maintenance_url("http://127.0.0.1:8000/"),
            "http://127.0.0.1:8000/api/runtime/maintenance/reap-expired",
        )

    def test_rejects_url_embedded_credentials(self):
        with self.assertRaisesRegex(ValueError, "credentials"):
            maintenance_url("https://user:pass@example.test")

    def test_requires_admin_token(self):
        with self.assertRaisesRegex(ValueError, "MONKEY_BOT_API_TOKEN"):
            run("https://coordinator.example", "")

    @patch("scripts.reconcile_runtime_leases.urlopen")
    def test_posts_admin_authenticated_maintenance_request(self, mocked):
        response = io.BytesIO(b'{"requeued": 3}')
        response.__enter__ = lambda: response
        response.__exit__ = lambda *args: None
        mocked.return_value = response

        result = run("https://coordinator.example/", "admin-secret")
        self.assertEqual(result, {"requeued": 3})
        request = mocked.call_args.args[0]
        self.assertEqual(request.full_url, "https://coordinator.example/api/runtime/maintenance/reap-expired")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer admin-secret")

    @patch("scripts.reconcile_runtime_leases.urlopen")
    def test_does_not_expose_http_error_body(self, mocked):
        mocked.side_effect = HTTPError(
            "https://coordinator.example/api/runtime/maintenance/reap-expired",
            403, "Forbidden", {}, io.BytesIO(b"private details"),
        )
        with self.assertRaisesRegex(RuntimeError, "HTTP 403"):
            run("https://coordinator.example", "admin-secret")


if __name__ == "__main__":
    unittest.main()
