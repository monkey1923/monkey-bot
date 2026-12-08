#!/usr/bin/env python3
"""Ask the coordinator to reconcile expired runtime leases.

Starting leases may be safely requeued after expiry. Running leases are
quarantined as orphaned and are never automatically reassigned.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


def maintenance_url(base_url: str) -> str:
    parsed = urlparse(base_url)
    if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("remote coordinator URLs must use HTTPS")
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("MONKEY_BOT_URL must be an absolute HTTP(S) URL")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("MONKEY_BOT_URL must not contain credentials, query, or fragment")
    return base_url.rstrip("/") + "/api/runtime/maintenance/reap-expired"


def run(base_url: str, token: str, timeout: float = 15.0) -> dict:
    if not token.strip():
        raise ValueError("MONKEY_BOT_API_TOKEN is required")
    request = Request(
        maintenance_url(base_url),
        data=b"",
        headers={"Authorization": "Bearer " + token.strip(), "Content-Length": "0"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise RuntimeError(f"coordinator returned HTTP {exc.code}") from exc
    except URLError as exc:
        raise RuntimeError(f"coordinator connection failed: {type(exc.reason).__name__}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("requeued"), int):
        raise RuntimeError("coordinator returned an unexpected maintenance response")
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.environ.get("MONKEY_BOT_URL", ""))
    parser.add_argument("--timeout", type=float, default=15.0)
    args = parser.parse_args()
    token = os.environ.get("MONKEY_BOT_API_TOKEN", "")
    try:
        if args.timeout <= 0:
            raise ValueError("--timeout must be positive")
        result = run(args.url, token, args.timeout)
    except (ValueError, RuntimeError) as exc:
        print(f"Runtime maintenance failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({
        "expired_leases_reconciled": result["requeued"],
        "note": "Expired running guests remain quarantined until stop is confirmed.",
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
