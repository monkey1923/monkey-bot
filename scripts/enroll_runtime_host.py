"""Enroll one runtime host and store its bearer token in a private env file.

The enrollment code is single-use and should be obtained from a fleet administrator.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import stat
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


def coordinator_url(value: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname:
        raise ValueError("coordinator must be an absolute HTTP(S) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("coordinator URL must not contain credentials")
    if parsed.query or parsed.fragment or parsed.path not in {"", "/"}:
        raise ValueError("coordinator URL must not contain a path, query, or fragment")
    if parsed.scheme == "http" and parsed.hostname.lower() not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("remote coordinator URLs must use HTTPS")
    return value.rstrip("/")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--coordinator", required=True, help="Monkey Bot API base URL")
    parser.add_argument("--host-id", required=True, help="Host ID named by the administrator")
    parser.add_argument(
        "--secret-file",
        default=str(Path.home() / ".config" / "monkey-bot" / "host-token.env"),
        help="destination for the host token (created with owner-only permissions)",
    )
    args = parser.parse_args()

    try:
        base = coordinator_url(args.coordinator)
    except ValueError as exc:
        parser.error(str(exc))

    destination = Path(args.secret_file).expanduser()
    if destination.exists() or destination.is_symlink():
        print(f"Refusing to overwrite existing secret file: {destination}", file=sys.stderr)
        return 1
    try:
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(destination.parent, 0o700)
    except OSError as exc:
        print(f"Could not prepare private secret directory: {type(exc).__name__}", file=sys.stderr)
        return 1

    code = getpass.getpass("One-time enrollment code: ").strip()
    if len(code) < 20:
        print("Enrollment code is too short.", file=sys.stderr)
        return 2

    request = Request(
        base + "/api/runtime/hosts/enroll",
        data=json.dumps({"host_id": args.host_id, "enrollment_code": code}).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urlopen(request, timeout=15) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        print(f"Enrollment rejected (HTTP {exc.code}). Check the host ID and code.", file=sys.stderr)
        return 1
    except (URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Enrollment request failed: {type(exc).__name__}", file=sys.stderr)
        return 1

    token = result.get("host_token")
    if result.get("host_id") != args.host_id or not isinstance(token, str) or len(token) < 32:
        print("Coordinator returned an invalid enrollment response.", file=sys.stderr)
        return 1

    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(destination, flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("MONKEY_BOT_HOST_TOKEN=" + token + "\n")
        os.chmod(destination, stat.S_IRUSR | stat.S_IWUSR)
    except FileExistsError:
        print(f"Refusing to overwrite existing secret file: {destination}", file=sys.stderr)
        print("The enrollment code has already been consumed; ask an administrator to issue a replacement.", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Could not securely save host token: {type(exc).__name__}", file=sys.stderr)
        return 1

    print(f"Host {args.host_id} enrolled. Token saved to {destination} with owner-only permissions.")
    print("Load this file into the host agent environment before starting the agent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
