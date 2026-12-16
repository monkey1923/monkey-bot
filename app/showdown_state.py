"""SQLite checkpoints scoped by owner, stable nest ID and event ID."""
import sqlite3
from contextlib import closing
from dataclasses import dataclass

@dataclass(frozen=True)
class NestKey:
    owner: str
    nest: str
    event: str

    def values(self):
        values = (self.owner, self.nest, self.event)
        if any(not isinstance(v, str) or not v.strip() for v in values):
            raise ValueError("Verified owner, nest and event identifiers required")
        return values

class ShowdownStore:
    def __init__(self, path):
        self.path = path
        with closing(self.connect()) as db, db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS sd_progress (
                owner TEXT, nest TEXT, event TEXT, points INTEGER NOT NULL,
                PRIMARY KEY(owner,nest,event));
            CREATE TABLE IF NOT EXISTS sd_pending (
                owner TEXT, nest TEXT, event TEXT, quest TEXT NOT NULL,
                previous INTEGER NOT NULL, expected INTEGER NOT NULL,
                PRIMARY KEY(owner,nest,event));
            CREATE TABLE IF NOT EXISTS sd_rewards (
                owner TEXT, nest TEXT, event TEXT, phase INTEGER,
                PRIMARY KEY(owner,nest,event,phase));
            """)

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def observe_points(self, key, points):
        if type(points) is not int or points < 0:
            raise ValueError("Invalid observed points")
        with closing(self.connect()) as db, db:
            db.execute("""INSERT INTO sd_progress VALUES (?,?,?,?)
                ON CONFLICT(owner,nest,event) DO UPDATE SET points=excluded.points
                WHERE excluded.points >= sd_progress.points""", (*key.values(), points))

    def checkpoint_submission(self, key, quest, previous, expected):
        if not quest or previous < 0 or expected <= 0:
            raise ValueError("Invalid submission")
        with closing(self.connect()) as db, db:
            db.execute("INSERT INTO sd_pending VALUES (?,?,?,?,?,?)",
                       (*key.values(), quest, previous, expected))

    def confirm_submission(self, key, observed_points, active_quest_cleared, *, state=None, alliance=None):
        if active_quest_cleared is not True or type(observed_points) is not int:
            return False
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT previous,expected,quest FROM sd_pending WHERE owner=? AND nest=? AND event=?", key.values()).fetchone()
            if not row or observed_points < row[0] + row[1]:
                return False
            db.execute("""INSERT INTO sd_progress VALUES (?,?,?,?)
                ON CONFLICT(owner,nest,event) DO UPDATE SET points=max(points,excluded.points)""",
                       (*key.values(), observed_points))
            if state is not None and alliance is not None:
                db.execute("""DELETE FROM sd_reservations WHERE state=? AND alliance=?
                    AND event=? AND quest=? AND nest=?""",
                    (state, alliance, key.event, row[2], key.nest))
            db.execute("DELETE FROM sd_pending WHERE owner=? AND nest=? AND event=?", key.values())
            return True

    def record_reward(self, key, phase, *, verified_claimed):
        if verified_claimed is not True or type(phase) is not int or not 1 <= phase <= 36:
            raise ValueError("Verified reward phase required")
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR IGNORE INTO sd_rewards VALUES (?,?,?,?)", (*key.values(), phase))

    def load(self, key):
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            args = key.values()
            points = db.execute("SELECT points FROM sd_progress WHERE owner=? AND nest=? AND event=?", args).fetchone()
            pending = db.execute("SELECT quest,previous,expected FROM sd_pending WHERE owner=? AND nest=? AND event=?", args).fetchone()
            rewards = db.execute("SELECT phase FROM sd_rewards WHERE owner=? AND nest=? AND event=? ORDER BY phase", args).fetchall()
            return {"points": points[0] if points else None, "pending": pending,
                    "claimed_phases": tuple(row[0] for row in rewards)}
