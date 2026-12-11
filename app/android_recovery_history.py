"""Host-local recovery history; never store credentials or raw command output."""
import sqlite3
from contextlib import closing
from pathlib import Path
from datetime import datetime, timezone


class AndroidRecoveryHistory:
    EVENTS = frozenset({"boot_timeout", "shutdown_unconfirmed", "restart_requested",
                        "already_booted", "recovery_failed", "recovery_exhausted",
                        "boot_verified"})

    def __init__(self, database: str | Path, max_events: int = 10000):
        if type(max_events) is not int or max_events < 1:
            raise ValueError("History limit must be positive")
        self.database = str(database)
        self.max_events = max_events
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS android_recovery_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                instance_id TEXT NOT NULL, event TEXT NOT NULL,
                recorded_at TEXT NOT NULL)""")

    def record(self, instance_id: str, event: str) -> None:
        if not instance_id.strip() or len(instance_id) > 128 or event not in self.EVENTS:
            raise ValueError("Invalid recovery event")
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO android_recovery_events(instance_id,event,recorded_at) VALUES (?,?,?)",
                       (instance_id, event, datetime.now(timezone.utc).isoformat()))
            db.execute("DELETE FROM android_recovery_events WHERE id IN "
                       "(SELECT id FROM android_recovery_events ORDER BY id DESC LIMIT -1 OFFSET ?)",
                       (self.max_events,))

    def recent(self, instance_id: str, limit: int = 50) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("Invalid history query limit")
        with closing(sqlite3.connect(self.database)) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(
                "SELECT event,recorded_at FROM android_recovery_events "
                "WHERE instance_id=? ORDER BY id DESC LIMIT ?", (instance_id, limit))]
