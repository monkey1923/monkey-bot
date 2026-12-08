import os
import tempfile
import unittest
from pathlib import Path

from app.vpn_profiles import load_wireguard_profile


VALID = """[Interface]
PrivateKey = AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=
Address = 10.7.0.2/32
DNS = 10.7.0.1

[Peer]
PublicKey = BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=
AllowedIPs = 0.0.0.0/0, ::/0
Endpoint = vpn.example.invalid:51820
"""


class WireGuardProfileTests(unittest.TestCase):
    def write_profile(self, root: Path, content: str = VALID) -> Path:
        path = root / "profile.conf"
        path.write_text(content, encoding="utf-8")
        path.chmod(0o600)
        return path

    def test_loads_private_profile_without_exposing_secret_in_repr(self):
        with tempfile.TemporaryDirectory() as temp:
            profile = load_wireguard_profile("home-vpn", self.write_profile(Path(temp)))
            self.assertEqual(profile.name, "home-vpn")
            self.assertEqual(profile.addresses, ("10.7.0.2/32",))
            self.assertEqual(profile.dns, ("10.7.0.1",))
            self.assertNotIn("AAAAAAAA", repr(profile))

    def test_rejects_group_or_world_accessible_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self.write_profile(Path(temp))
            path.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "permissions"):
                load_wireguard_profile("home-vpn", path)

    def test_rejects_invalid_profile_name(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self.write_profile(Path(temp))
            with self.assertRaisesRegex(ValueError, "profile name"):
                load_wireguard_profile("../escape", path)

    def test_rejects_missing_private_key(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self.write_profile(Path(temp), VALID.replace(
                "PrivateKey = AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=\n", ""
            ))
            with self.assertRaisesRegex(ValueError, "PrivateKey"):
                load_wireguard_profile("home-vpn", path)

    def test_rejects_duplicate_settings(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self.write_profile(Path(temp), VALID.replace(
                "Address = 10.7.0.2/32",
                "Address = 10.7.0.2/32\nAddress = 10.7.0.3/32"
            ))
            with self.assertRaisesRegex(ValueError, "duplicate"):
                load_wireguard_profile("home-vpn", path)


if __name__ == "__main__":
    unittest.main()
