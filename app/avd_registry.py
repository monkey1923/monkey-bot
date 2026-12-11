"""Persistent, exclusive mapping between Monkey Bot instances and existing AVDs.

This registry never creates or clones virtual devices. A physical AVD can be
reserved by only one instance at a time, preventing two guests from booting the
same writable AVD directory concurrently.
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path


class AvdRegistry:
    def __init__(self, database: str | Path, clock=time.time) -> None:
        self.database = str(database)
        self.clock = clock
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS instance_avd_assignments (
                    instance_id TEXT PRIMARY KEY,
                    avd_name TEXT NOT NULL UNIQUE,
                    assigned_at REAL NOT NULL
                )
            """)

            db.execute("""CREATE TABLE IF NOT EXISTS retired_avds (
                avd_name TEXT PRIMARY KEY, retired_at REAL NOT NULL
            )""")

    def _connect(self):
        db = sqlite3.connect(self.database, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout = 15000")
        return db

    def assign(self, instance_id: str, available_avds: list[str],
               preferred_avd: str | None = None) -> str:
        if not instance_id or not instance_id.strip():
            raise ValueError("instance_id is required")
        avds = list(dict.fromkeys(name.strip() for name in available_avds if name.strip()))
        if not avds:
            raise RuntimeError("No existing AVDs are available for assignment")
        if preferred_avd and preferred_avd not in avds:
            raise ValueError(f"Preferred AVD is not installed: {preferred_avd}")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                "SELECT avd_name FROM instance_avd_assignments WHERE instance_id=?",
                (instance_id,),
            ).fetchone()
            if current:
                if current["avd_name"] not in avds:
                    db.rollback()
                    raise RuntimeError("Previously assigned AVD is no longer installed")
                if preferred_avd and current["avd_name"] != preferred_avd:
                    db.rollback()
                    raise RuntimeError("Instance already has a different persistent AVD assignment")
                db.commit()
                return str(current["avd_name"])
            candidates = [preferred_avd] if preferred_avd else avds
            for avd_name in candidates:
                if db.execute("SELECT 1 FROM retired_avds WHERE avd_name=?", (avd_name,)).fetchone():
                    if preferred_avd:
                        db.rollback()
                        raise RuntimeError("AVD is retired pending verified sanitization")
                    continue
                try:
                    db.execute(
                        "INSERT INTO instance_avd_assignments(instance_id,avd_name,assigned_at) VALUES(?,?,?)",
                        (instance_id, avd_name, self.clock()),
                    )
                    db.commit()
                    return avd_name
                except sqlite3.IntegrityError:
                    if preferred_avd:
                        db.rollback()
                        raise RuntimeError(f"AVD is already assigned: {preferred_avd}")
            db.rollback()
            raise RuntimeError("No unassigned AVDs remain on this host")

    def get(self, instance_id: str) -> str | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT avd_name FROM instance_avd_assignments WHERE instance_id=?",
                (instance_id,),
            ).fetchone()
            return str(row["avd_name"]) if row else None

    def release(self, instance_id: str) -> bool:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO retired_avds(avd_name,retired_at) SELECT avd_name,? FROM instance_avd_assignments WHERE instance_id=?", (self.clock(), instance_id))
            changed = db.execute(
                "DELETE FROM instance_avd_assignments WHERE instance_id=?",
                (instance_id,),
            )
            db.commit()
            return changed.rowcount == 1

    def snapshot(self) -> list[dict[str, object]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT instance_id,avd_name,assigned_at FROM instance_avd_assignments ORDER BY instance_id"
            ).fetchall()
            return [dict(row) for row in rows]

    def require_assignment(self, instance_id: str, avd_name: str) -> None:
        """Fail closed if a requested guest does not belong to this instance."""
        if not instance_id.strip() or not avd_name.strip():
            raise ValueError("Instance and AVD identifiers are required")
        with self._connect() as db:
            row = db.execute(
                "SELECT a.avd_name FROM instance_avd_assignments a "
                "LEFT JOIN retired_avds r ON a.avd_name=r.avd_name "
                "WHERE a.instance_id=? AND r.avd_name IS NULL",
                (instance_id,),
            ).fetchone()
            if row is None or row["avd_name"] != avd_name:
                raise RuntimeError("Android profile ownership could not be verified")

    def resolve_resume_profile(self, instance_id: str, available_avds: list[str]) -> str:
        """Resolve an existing profile only; never silently allocate a replacement."""
        avd_name = self.get(instance_id)
        if avd_name is None:
            raise RuntimeError("No persistent Android profile exists for this instance")
        self.require_assignment(instance_id, avd_name)
        if avd_name not in available_avds:
            raise RuntimeError("Persistent Android profile is missing from this host")
        return avd_name
