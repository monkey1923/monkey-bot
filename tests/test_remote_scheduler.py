import json
import unittest
from unittest.mock import Mock

from app.instance_scheduler import HostCapacity
from app.remote_scheduler import RemoteScheduler, RemoteSchedulerError


class FakeResponse:
    def __init__(self, body):
        self.body = json.dumps(body).encode()
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def read(self):
        return self.body


class RemoteSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        def opener(request, timeout):
            self.calls.append((request, timeout))
            if request.full_url.endswith("/api/runtime/hosts/host-a/claim?limit=1"):
                return FakeResponse({"assignments": [{"instance_id": "nest-1"}]})
            return FakeResponse({"ok": True})
        self.client = RemoteScheduler("https://bot.example", "secret", opener=opener)

    def test_register_host_sends_capacity_and_bearer_auth(self):
        self.client.register_host(HostCapacity("host-a", "android", 4, 4096, 8000, 2))
        request, _ = self.calls[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer secret")
        self.assertEqual(request.full_url, "https://bot.example/api/runtime/hosts/host-a/register")
        self.assertEqual(json.loads(request.data)["max_instances"], 2)

    def test_schedule_is_scoped_to_host(self):
        assignments = self.client.schedule(limit=1, host_id="host-a")
        self.assertEqual(assignments[0]["instance_id"], "nest-1")
        self.assertEqual(
            self.calls[0][0].full_url,
            "https://bot.example/api/runtime/hosts/host-a/claim?limit=1",
        )

    def test_enqueue_posts_profile(self):
        self.client.enqueue("nest-1", "android", 1, 1024, 200)
        self.assertEqual(json.loads(self.calls[0][0].data)["instance_id"], "nest-1")

    def test_lease_tokens_are_sent_in_headers_not_query_strings(self):
        self.client.acknowledge_started("nest-1", "lease-secret")
        request, _ = self.calls[-1]
        self.assertEqual(request.get_header("X-monkey-lease"), "lease-secret")
        self.assertNotIn("lease_token", request.full_url)

    def test_release_sends_lease_header_and_optional_error(self):
        self.client.release("nest-1", "lease-secret", "runtime exited")
        request, _ = self.calls[-1]
        self.assertEqual(request.get_header("X-monkey-lease"), "lease-secret")
        self.assertIn("error=runtime+exited", request.full_url)
        self.assertNotIn("lease_token", request.full_url)


    def test_claims_screen_request_for_host(self):
        self.client.next_screen_request("host-a")
        request, _ = self.calls[-1]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.full_url, "https://bot.example/api/runtime/hosts/host-a/screen-requests/next")
        self.assertEqual(request.get_header("Authorization"), "Bearer secret")

    def test_completes_screen_request_with_base64_payload(self):
        self.client.complete_screen_request("host-a", "req-1", b"png-bytes", 1080, 2400, "2026-12-06T12:00:00+00:00")
        request, _ = self.calls[-1]
        body = json.loads(request.data)
        self.assertEqual(body["png_base64"], "cG5nLWJ5dGVz")
        self.assertEqual(body["width"], 1080)
        self.assertEqual(request.get_method(), "POST")

    def test_fails_screen_request_with_bounded_error(self):
        self.client.fail_screen_request("host-a", "req-1", "capture failed")
        request, _ = self.calls[-1]
        self.assertEqual(json.loads(request.data)["error"], "capture failed")

    def test_requires_https_or_loopback_http_and_token(self):
        with self.assertRaises(ValueError):
            RemoteScheduler("file:///tmp", "secret")
        with self.assertRaises(ValueError):
            RemoteScheduler("http://bot.example", "secret")
        with self.assertRaises(ValueError):
            RemoteScheduler("https://user:password@bot.example", "secret")
        with self.assertRaises(ValueError):
            RemoteScheduler("https://bot.example/path?token=leak", "secret")
        with self.assertRaises(ValueError):
            RemoteScheduler("https://bot.example", "")
        self.assertIsInstance(RemoteScheduler("http://127.0.0.1:8000", "secret"), RemoteScheduler)
        self.assertIsInstance(RemoteScheduler("http://localhost:8000", "secret"), RemoteScheduler)
        self.assertIsInstance(RemoteScheduler("https://bot.example", "secret"), RemoteScheduler)


if __name__ == "__main__":
    unittest.main()
