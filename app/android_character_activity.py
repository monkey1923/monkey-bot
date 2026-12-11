"""Persistent daily activity ledger; callers must verify gameplay before recording."""
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


class CharacterActivity:
    def __init__(self, database: str | Path):
        self.database = str(database)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS character_daily_activity (
                account_id TEXT NOT NULL, character_id TEXT NOT NULL,
                activity TEXT NOT NULL, day TEXT NOT NULL, completed_at TEXT NOT NULL,
                PRIMARY KEY(account_id, character_id, activity, day))""")

    @staticmethod
    def _utc(at: datetime) -> datetime:
        if at.tzinfo is None or at.utcoffset() is None:
            raise ValueError("Timezone-aware timestamp required")
        return at.astimezone(timezone.utc)

    def record_verified(self, account_id: str, character_id: str,
                        activity: str, at: datetime) -> None:
        if not account_id.strip() or not character_id.strip():
            raise ValueError("Account and character identifiers required")
        if activity not in {"training", "collection"}:
            raise ValueError("Unknown daily activity")
        at = self._utc(at)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("""INSERT INTO character_daily_activity VALUES (?,?,?,?,?)
                ON CONFLICT(account_id,character_id,activity,day)
                DO UPDATE SET completed_at=max(completed_at,excluded.completed_at)""",
                (account_id, character_id, activity, at.date().isoformat(), at.isoformat()))

    def completed(self, account_id: str, character_id: str, at: datetime) -> frozenset[str]:
        day = self._utc(at).date().isoformat()
        with closing(sqlite3.connect(self.database)) as db:
            return frozenset(row[0] for row in db.execute(
                "SELECT activity FROM character_daily_activity WHERE account_id=? AND character_id=? AND day=?",
                (account_id, character_id, day)))
