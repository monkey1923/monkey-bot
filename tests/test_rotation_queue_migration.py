import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.database import connect, initialize_database


class RotationQueueMigrationTests(unittest.TestCase):
    def test_legacy_queue_is_rebuilt_without_losing_items_and_accepts_rallies(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.sqlite3"
            db = sqlite3.connect(path)
            db.execute("PRAGMA foreign_keys = ON")
            db.executescript("""
                CREATE TABLE accounts (
                    id TEXT PRIMARY KEY, label TEXT NOT NULL, game_server TEXT,
                    account_reference TEXT, status TEXT NOT NULL DEFAULT 'active',
                    notes TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE android_instances (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, provider TEXT, region TEXT,
                    status TEXT NOT NULL DEFAULT 'planned', endpoint TEXT,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE rotation_queue (
                    id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                    instance_id TEXT NOT NULL REFERENCES android_instances(id) ON DELETE CASCADE,
                    task_type TEXT NOT NULL DEFAULT 'daily'
                        CHECK(task_type IN ('daily','upgrade')),
                    priority INTEGER NOT NULL DEFAULT 3 CHECK(priority BETWEEN 1 AND 10),
                    status TEXT NOT NULL DEFAULT 'queued'
                        CHECK(status IN ('queued','reserved','paused','completed')),
                    due_at TEXT NOT NULL, reserved_at TEXT, lease_expires_at TEXT,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                INSERT INTO accounts(id,label,created_at,updated_at)
                    VALUES('account-1','Main','now','now');
                INSERT INTO android_instances(id,name,created_at,updated_at)
                    VALUES('instance-1','Phone 1','now','now');
                INSERT INTO rotation_queue
                    (id,account_id,instance_id,task_type,priority,status,due_at,created_at,updated_at)
                    VALUES('task-1','account-1','instance-1','upgrade',8,'queued',
                           'now','now','now');
            """)
            db.close()

            initialize_database(path)

            with connect(path) as migrated:
                definition = migrated.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='rotation_queue'"
                ).fetchone()["sql"]
                self.assertIn("'rally'", definition)
                old_item = migrated.execute(
                    "SELECT task_type,priority FROM rotation_queue WHERE id='task-1'"
                ).fetchone()
                self.assertEqual(old_item["task_type"], "upgrade")
                self.assertEqual(old_item["priority"], 8)
                retry_metadata = migrated.execute(
                    "SELECT attempt_count,last_error FROM rotation_queue WHERE id='task-1'"
                ).fetchone()
                self.assertEqual(retry_metadata["attempt_count"], 0)
                self.assertIsNone(retry_metadata["last_error"])
                migrated.execute(
                    """INSERT INTO rotation_queue
                       (id,account_id,instance_id,task_type,priority,status,due_at,created_at,updated_at)
                       VALUES('task-2','account-1','instance-1','rally',10,'queued',
                              'now','now','now')"""
                )
                self.assertEqual(
                    migrated.execute(
                        "SELECT COUNT(*) FROM rotation_queue WHERE task_type='rally'"
                    ).fetchone()[0],
                    1,
                )


if __name__ == "__main__":
    unittest.main()
