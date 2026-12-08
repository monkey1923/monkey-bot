"""Secure loading and validation of operator-managed WireGuard profiles.

This module deliberately does not start tunnels or claim traffic is protected.
Network isolation, kill-switch enforcement, and egress verification are separate
runtime gates and must pass before a guest can be marked VPN-protected.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import stat


_PROFILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_BASE64_KEY = re.compile(r"^[A-Za-z0-9+/]{43}=$")


@dataclass(frozen=True)
class WireGuardProfile:
    name: str
    config_path: Path
    private_key: str
    addresses: tuple[str, ...]
    dns: tuple[str, ...]
    endpoint: str


def load_wireguard_profile(name: str, config_path: str | Path) -> WireGuardProfile:
    """Load a profile only from a private regular file; never persist its key."""
    if not isinstance(name, str) or not _PROFILE_NAME.fullmatch(name):
        raise ValueError("invalid VPN profile name")
    path = Path(config_path).expanduser()
    try:
        metadata = path.stat()
    except OSError as exc:
        raise ValueError(f"VPN profile cannot be read: {type(exc).__name__}") from exc
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError("VPN profile must be a regular file")
    if metadata.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise ValueError("VPN profile permissions are too broad; use chmod 600")
    if metadata.st_uid != __import__("os").getuid():
        raise ValueError("VPN profile must be owned by the running host user")

    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"VPN profile cannot be read: {type(exc).__name__}") from exc

    section = ""
    interface: dict[str, str] = {}
    peer: dict[str, str] = {}
    target = None
    for line_number, raw_line in enumerate(raw.splitlines(), 1):
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower()
            if section not in {"interface", "peer"}:
                raise ValueError(f"unsupported WireGuard section on line {line_number}")
            target = interface if section == "interface" else peer
            continue
        if target is None or "=" not in line:
            raise ValueError(f"invalid WireGuard setting on line {line_number}")
        key, value = (part.strip() for part in line.split("=", 1))
        key = key.lower()
        if not key or not value or key in target:
            raise ValueError(f"empty or duplicate WireGuard setting on line {line_number}")
        target[key] = value

    private_key = interface.get("privatekey", "")
    endpoint = peer.get("endpoint", "")
    allowed_ips = peer.get("allowedips", "")
    addresses = tuple(x.strip() for x in interface.get("address", "").split(",") if x.strip())
    dns = tuple(x.strip() for x in interface.get("dns", "").split(",") if x.strip())
    if not _BASE64_KEY.fullmatch(private_key):
        raise ValueError("WireGuard Interface must contain a valid PrivateKey")
    if not addresses or not endpoint or not allowed_ips:
        raise ValueError("WireGuard profile requires Address, Peer Endpoint, and AllowedIPs")
    if not peer.get("publickey"):
        raise ValueError("WireGuard Peer must contain a PublicKey")
    if not peer.get("allowedips"):
        raise ValueError("WireGuard Peer must contain AllowedIPs")
    return WireGuardProfile(
        name=name,
        config_path=path,
        private_key=private_key,
        addresses=addresses,
        dns=dns,
        endpoint=endpoint,
    )
