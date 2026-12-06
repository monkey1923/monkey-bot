"""Persistent, exclusive Android emulator console-port assignments."""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path


class EmulatorPortRegistry:
    """Assign each instance a stable even console port and adjacent ADB port."""

    def __init__(self, database: str | Path, first_port: int = 5554,
                 last_port: int = 65534, clock=time.time) -> None:
        if first_port < 5554 or first_port % 2 or last_port > 65534 or last_port % 2:
            raise ValueError("port range must use even emulator console ports from 5554 to 65534")
        if last_port < first_port:
            raise ValueError("last_port must be >= first_port")
        self.database = str(database)
        self.first_port = first_port
        self.last_port = last_port
        self.clock = clock
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS emulator_ports (
                    instance_id TEXT PRIMARY KEY,
                    console_port INTEGER NOT NULL UNIQUE,
                    assigned_at REAL NOT NULL
                )
            """)

    def _connect(self):
        db = sqlite3.connect(self.database, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=15000")
        return db

    def assign(self, instance_id: str, preferred_port: int | None = None) -> int:
        if not instance_id or not instance_id.strip():
            raise ValueError("instance_id is required")
        if preferred_port is not None and (
            isinstance(preferred_port, bool) or not isinstance(preferred_port, int)
            or preferred_port < self.first_port or preferred_port > self.last_port
            or preferred_port % 2
        ):
            raise ValueError("preferred port must be an available even console port in range")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                "SELECT console_port FROM emulator_ports WHERE instance_id=?",
                (instance_id,),
            ).fetchone()
            if current:
                if preferred_port is not None and current["console_port"] != preferred_port:
                    db.rollback()
                    raise RuntimeError("Instance already has a different persistent console port")
                db.commit()
                return int(current["console_port"])
            if preferred_port is not None:
                candidates = [preferred_port]
            else:
                used = {row["console_port"] for row in db.execute(
                    "SELECT console_port FROM emulator_ports"
                )}
                candidates = range(self.first_port, self.last_port + 1, 2)
            for port in candidates:
                try:
                    db.execute(
                        "INSERT INTO emulator_ports(instance_id,console_port,assigned_at) VALUES(?,?,?)",
                        (instance_id, port, self.clock()),
                    )
                    db.commit()
                    return port
                except sqlite3.IntegrityError:
                    if preferred_port is not None:
                        db.rollback()
                        raise RuntimeError(f"Emulator console port is already assigned: {preferred_port}")
            db.rollback()
            raise RuntimeError("No emulator console ports remain in the configured range")

    def serial(self, instance_id: str) -> str:
        return f"emulator-{self.assign(instance_id)}"

    def release(self, instance_id: str) -> bool:
        with self._connect() as db:
            cur = db.execute("DELETE FROM emulator_ports WHERE instance_id=?", (instance_id,))
            return cur.rowcount == 1

    def snapshot(self) -> list[dict[str, object]]:
        with self._connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT instance_id,console_port,assigned_at FROM emulator_ports ORDER BY console_port"
            )]
