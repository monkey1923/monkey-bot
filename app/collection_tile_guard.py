"""Fail-closed reservation guard for Ant Legion resource tiles.

A tile may be assigned to only one nest/march at a time. Reservations are
persistent until a verified arrival/departure or cancellation is reported;
there is no timeout that could free a tile while a march is still travelling.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


Occupancy = Literal["clear", "occupied", "unknown"]
ReservationState = Literal["marching", "occupied"]


@dataclass(frozen=True)
class TileReservation:
    state_id: str
    tile_id: str
    instance_id: str
    march_id: str
    state: ReservationState


class CollectionTileGuard:
    """Atomically prevent two nests from targeting the same resource tile."""

    def __init__(self, database: str | Path) -> None:
        self.database = str(database)
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS collection_tile_reservations (
                    state_id TEXT NOT NULL,
                    tile_id TEXT NOT NULL,
                    instance_id TEXT NOT NULL,
                    march_id TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('marching','occupied')),
                    updated_at REAL NOT NULL DEFAULT (unixepoch()),
                    PRIMARY KEY(state_id, tile_id),
                    UNIQUE(march_id)
                )
            """)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=15000")
        return db

    @staticmethod
    def _required(value: str, label: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{label} is required")
        return value.strip()

    def reserve(
        self, state_id: str, tile_id: str, instance_id: str, march_id: str,
        occupancy: Occupancy,
    ) -> tuple[bool, str]:
        """Reserve only after a fresh external check says the tile is clear.

        'unknown' is intentionally treated as unsafe. The caller must check
        both currently occupied tiles and marches already travelling to them.
        """
        state_id = self._required(state_id, "state_id")
        tile_id = self._required(tile_id, "tile_id")
        instance_id = self._required(instance_id, "instance_id")
        march_id = self._required(march_id, "march_id")
        if occupancy != "clear":
            return False, "Tile occupancy is occupied or unknown; dispatch blocked."
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT * FROM collection_tile_reservations
                WHERE state_id=? AND tile_id=?
            """, (state_id, tile_id)).fetchone()
            if row:
                if row["instance_id"] == instance_id and row["march_id"] == march_id:
                    db.execute("COMMIT")
                    return True, "This march already owns the tile reservation."
                db.execute("ROLLBACK")
                return False, "Tile is already reserved by another nest or march."
            other = db.execute("""
                SELECT state_id, tile_id FROM collection_tile_reservations
                WHERE march_id=?
            """, (march_id,)).fetchone()
            if other:
                db.execute("ROLLBACK")
                return False, "March ID is already assigned to another tile."
            db.execute("""
                INSERT INTO collection_tile_reservations
                (state_id,tile_id,instance_id,march_id,state)
                VALUES (?,?,?,?,'marching')
            """, (state_id, tile_id, instance_id, march_id))
            db.execute("COMMIT")
            return True, "Tile reserved for this march."
        except Exception:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    def mark_arrived(self, state_id: str, tile_id: str, instance_id: str,
                     march_id: str) -> bool:
        """Convert an in-flight reservation to occupied after verified arrival."""
        with self._connect() as db:
            cur = db.execute("""
                UPDATE collection_tile_reservations SET state='occupied',
                    updated_at=unixepoch()
                WHERE state_id=? AND tile_id=? AND instance_id=?
                  AND march_id=? AND state='marching'
            """, (state_id, tile_id, instance_id, march_id))
            return cur.rowcount == 1

    def release(self, state_id: str, tile_id: str, instance_id: str,
                march_id: str, *, departure_or_cancel_confirmed: bool) -> bool:
        """Release only with explicit confirmation that the tile is no longer held."""
        if departure_or_cancel_confirmed is not True:
            return False
        with self._connect() as db:
            cur = db.execute("""
                DELETE FROM collection_tile_reservations
                WHERE state_id=? AND tile_id=? AND instance_id=? AND march_id=?
            """, (state_id, tile_id, instance_id, march_id))
            return cur.rowcount == 1

    def snapshot(self) -> tuple[TileReservation, ...]:
        with self._connect() as db:
            rows = db.execute("""
                SELECT state_id,tile_id,instance_id,march_id,state
                FROM collection_tile_reservations
                ORDER BY state_id,tile_id
            """).fetchall()
        return tuple(TileReservation(**dict(row)) for row in rows)
