"""Safe lifecycle management for bot-owned Android Virtual Devices.

Only creates AVDs from an already-installed system image. It never copies live
AVD data directories and only deletes devices recorded as bot-managed.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Mapping


_SAFE_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class AvdProvisioner:
    def __init__(self, avdmanager: str | Path, system_image: str,
                 device_id: str, name_prefix: str = "monkeybot",
                 runner=subprocess.run,
                 env: Mapping[str, str] | None = None) -> None:
        if not system_image or not device_id:
            raise ValueError("system_image and device_id are required")
        if not _SAFE_NAME.fullmatch(name_prefix):
            raise ValueError("name_prefix may contain only letters, numbers, underscores, hyphens")
        self.avdmanager = str(avdmanager)
        self.system_image = system_image
        self.device_id = device_id
        self.name_prefix = name_prefix
        self.runner = runner
        self.env = dict(env) if env is not None else None

    def create(self, avd_name: str) -> None:
        if not _SAFE_NAME.fullmatch(avd_name) or not avd_name.startswith(self.name_prefix + "_"):
            raise ValueError("AVD name must be a safe name under the configured bot prefix")
        kwargs = dict(check=True, capture_output=True, text=True, input="no\\n", timeout=180)
        if self.env is not None:
            kwargs["env"] = self.env
        self.runner(
            [self.avdmanager, "create", "avd", "--name", avd_name,
             "--package", self.system_image, "--device", self.device_id, "--force"],
            **kwargs,
        )

    def delete(self, avd_name: str) -> None:
        if not _SAFE_NAME.fullmatch(avd_name) or not avd_name.startswith(self.name_prefix + "_"):
            raise ValueError("Refusing to delete an AVD outside the configured bot prefix")
        kwargs = dict(check=True, capture_output=True, text=True, timeout=120)
        if self.env is not None:
            kwargs["env"] = self.env
        self.runner(
            [self.avdmanager, "delete", "avd", "--name", avd_name],
            **kwargs,
        )

    def ensure_pool(self, target_count: int, installed_avds: list[str],
                    assigned_avds: set[str] | None = None) -> list[str]:
        if target_count < 0:
            raise ValueError("target_count cannot be negative")
        assigned = set(assigned_avds or ())
        managed = sorted(
            name for name in installed_avds
            if name.startswith(self.name_prefix + "_")
        )
        missing_assigned = assigned.difference(managed)
        if missing_assigned:
            raise ValueError(
                "assigned AVDs must exist and use the configured bot prefix: "
                + ", ".join(sorted(missing_assigned))
            )
        effective_target = max(target_count, len(assigned))
        while len(managed) < effective_target:
            index = 1
            while f"{self.name_prefix}_{index:04d}" in installed_avds:
                index += 1
            name = f"{self.name_prefix}_{index:04d}"
            self.create(name)
            installed_avds.append(name)
            managed.append(name)
        selected = sorted(assigned)
        selected.extend(name for name in managed if name not in assigned)
        return selected[:effective_target]

    def prune(self, managed_avds: list[str], keep: set[str],
              assigned_avds: set[str]) -> list[str]:
        removed = []
        for name in sorted(managed_avds):
            if (not name.startswith(self.name_prefix + "_")
                    or name in keep or name in assigned_avds):
                continue
            self.delete(name)
            removed.append(name)
        return removed
