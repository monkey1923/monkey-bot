"""Shared SQLite reservation registry; all workers must use the same database.
Expired reservations require fresh board verification before reuse.
"""
import sqlite3
from contextlib import closing
from uuid import uuid4

class QuestReservations:
    def __init__(self, path):
        self.path = path
        with closing(self.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS sd_reservations (
                state TEXT NOT NULL, alliance TEXT NOT NULL, event TEXT NOT NULL,
                quest TEXT NOT NULL, nest TEXT NOT NULL, token TEXT NOT NULL,
                PRIMARY KEY(state,alliance,event,quest),
                UNIQUE(state,alliance,event,nest))""")

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def reserve(self, *, state, alliance, event, quest, nest, board_verified):
        values = (state, alliance, event, quest, nest)
        if board_verified is not True or any(not isinstance(v,str) or not v.strip() for v in values):
            return None
        token = uuid4().hex
        with closing(self.connect()) as db, db:
            try:
                db.execute("INSERT INTO sd_reservations VALUES (?,?,?,?,?,?)", (*values, token))
            except sqlite3.IntegrityError:
                return None
        return token

    def reserved_ids(self, *, state, alliance, event):
        with closing(self.connect()) as db:
            return frozenset(row[0] for row in db.execute(
                "SELECT quest FROM sd_reservations WHERE state=? AND alliance=? AND event=?",
                (state, alliance, event)))

    def release(self, *, state, alliance, event, quest, token, outcome_verified):
        # No automatic expiry: a crashed worker might already have accepted.
        # Reconcile with the live board before releasing an uncertain reservation.
        if outcome_verified is not True or not token:
            return False
        with closing(self.connect()) as db, db:
            result = db.execute("""DELETE FROM sd_reservations
                WHERE state=? AND alliance=? AND event=? AND quest=? AND token=?""",
                (state, alliance, event, quest, token))
            return result.rowcount == 1
