"""Persistent coordinator queue for remote host screenshot requests."""
from __future__ import annotations

import base64
import sqlite3
import time
import uuid
from pathlib import Path


class ScreenRelay:
    """Small durable request/result queue; host ownership is checked by the API."""

    def __init__(self, database: str | Path, clock=time.time,
                 max_result_bytes: int = 12 * 1024 * 1024) -> None:
        self.database = str(database)
        self.clock = clock
        self.max_result_bytes = max_result_bytes
        Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS screen_requests (
                    request_id TEXT PRIMARY KEY,
                    host_id TEXT NOT NULL,
                    instance_id TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN
                        ('pending','processing','completed','failed','expired')),
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    claimed_at REAL,
                    completed_at REAL,
                    png_base64 TEXT,
                    width INTEGER,
                    height INTEGER,
                    captured_at TEXT,
                    error TEXT
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS screen_requests_host_state "
                       "ON screen_requests(host_id,state,created_at)")

    def _connect(self):
        db = sqlite3.connect(self.database, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=15000")
        return db

    def create(self, host_id: str, instance_id: str, ttl_seconds: int = 30) -> dict:
        if not host_id.strip() or not instance_id.strip():
            raise ValueError("host_id and instance_id are required")
        if not 1 <= ttl_seconds <= 120:
            raise ValueError("ttl_seconds must be between 1 and 120")
        request_id = uuid.uuid4().hex
        now = self.clock()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            # Sweep stale work before applying deduplication and queue limits.
            db.execute("""UPDATE screen_requests SET state='expired',error='request expired'
                WHERE state IN ('pending','processing') AND expires_at < ?""", (now,))
            existing = db.execute("""SELECT request_id,state,expires_at FROM screen_requests
                WHERE host_id=? AND instance_id=? AND state IN ('pending','processing')
                ORDER BY created_at LIMIT 1""", (host_id, instance_id)).fetchone()
            if existing is not None:
                db.commit()
                return {"request_id": existing["request_id"], "host_id": host_id,
                        "instance_id": instance_id, "state": existing["state"],
                        "expires_at": existing["expires_at"], "reused": True}
            pending_count = db.execute("""SELECT COUNT(*) FROM screen_requests
                WHERE host_id=? AND state IN ('pending','processing')""", (host_id,)).fetchone()[0]
            if pending_count >= 20:
                db.rollback()
                raise ValueError("host screenshot queue is full (20 active requests)")
            db.execute("""INSERT INTO screen_requests
                (request_id,host_id,instance_id,state,created_at,expires_at)
                VALUES(?,?,?,'pending',?,?)""",
                (request_id, host_id, instance_id, now, now + ttl_seconds))
            db.commit()
        return {"request_id": request_id, "host_id": host_id,
                "instance_id": instance_id, "state": "pending",
                "expires_at": now + ttl_seconds, "reused": False}

    def claim_next(self, host_id: str) -> dict | None:
        now = self.clock()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""UPDATE screen_requests SET state='expired',error='request expired'
                WHERE host_id=? AND state IN ('pending','processing') AND expires_at < ?""",
                (host_id, now))
            row = db.execute("""SELECT * FROM screen_requests
                WHERE host_id=? AND state='pending' AND expires_at>=?
                ORDER BY created_at LIMIT 1""", (host_id, now)).fetchone()
            if row is None:
                db.commit()
                return None
            db.execute("""UPDATE screen_requests SET state='processing',claimed_at=?
                WHERE request_id=? AND state='pending'""", (now, row["request_id"]))
            db.commit()
            return {"request_id": row["request_id"], "instance_id": row["instance_id"],
                    "expires_at": row["expires_at"]}

    def complete(self, host_id: str, request_id: str, png: bytes,
                 width: int, height: int, captured_at: str) -> bool:
        if not png or len(png) > self.max_result_bytes:
            raise ValueError("screenshot result is empty or exceeds size limit")
        if not 1 <= width <= 8192 or not 1 <= height <= 8192:
            raise ValueError("screenshot dimensions are invalid")
        encoded = base64.b64encode(png).decode("ascii")
        with self._connect() as db:
            cur = db.execute("""UPDATE screen_requests SET state='completed',
                completed_at=?,png_base64=?,width=?,height=?,captured_at=?
                WHERE request_id=? AND host_id=? AND state='processing' AND expires_at>=?""",
                (self.clock(), encoded, width, height, captured_at,
                 request_id, host_id, self.clock()))
            return cur.rowcount == 1

    def fail(self, host_id: str, request_id: str, error: str) -> bool:
        safe_error = (error or "capture failed")[:200]
        with self._connect() as db:
            cur = db.execute("""UPDATE screen_requests SET state='failed',error=?
                WHERE request_id=? AND host_id=? AND state='processing' AND expires_at>=?""",
                (safe_error, request_id, host_id, self.clock()))
            return cur.rowcount == 1

    def get(self, request_id: str) -> dict | None:
        now = self.clock()
        with self._connect() as db:
            db.execute("""UPDATE screen_requests SET state='expired',error='request expired'
                WHERE request_id=? AND state IN ('pending','processing') AND expires_at < ?""",
                (request_id, now))
            row = db.execute("SELECT * FROM screen_requests WHERE request_id=?",
                             (request_id,)).fetchone()
        if row is None:
            return None
        result = {"request_id": row["request_id"], "host_id": row["host_id"],
                  "instance_id": row["instance_id"], "state": row["state"],
                  "error": row["error"], "width": row["width"], "height": row["height"],
                  "captured_at": row["captured_at"]}
        if row["png_base64"]:
            result["png"] = base64.b64decode(row["png_base64"])
        return result
