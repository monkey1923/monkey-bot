"""Tests for the multi-workspace persistence foundation."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.database import connect, initialize_database


class WorkspaceSchemaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "workspace.sqlite3"

    def tearDown(self):
        self.temp.cleanup()

    def test_initialization_creates_workspace_identity_and_membership_tables(self):
        initialize_database(self.db_path)
        with connect(self.db_path) as db:
            tables = {
                row["name"] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            self.assertTrue({
                "workspaces", "users", "workspace_memberships",
                "workspace_invites", "user_api_tokens",
            }.issubset(tables))
            default = db.execute(
                "SELECT id,name FROM workspaces WHERE id='default'"
            ).fetchone()
            self.assertEqual(default["name"], "Default workspace")

    def test_existing_single_workspace_records_are_backfilled(self):
        with connect(self.db_path) as db:
            db.execute("""CREATE TABLE accounts (
                id TEXT PRIMARY KEY, label TEXT NOT NULL, created_at TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE android_instances (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE assignments (
                id TEXT PRIMARY KEY, assigned_at TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE account_activity (
                id TEXT PRIMARY KEY, occurred_at TEXT NOT NULL
            )""")
            db.execute("INSERT INTO accounts VALUES('a1','old account','2026-01-01')")
            db.execute("INSERT INTO android_instances VALUES('i1','old instance','2026-01-01')")
            db.execute("INSERT INTO assignments VALUES('as1','2026-01-01')")
            db.execute("INSERT INTO account_activity VALUES('act1','2026-01-01')")

        initialize_database(self.db_path)
        with connect(self.db_path) as db:
            for table, record_id in (
                ("accounts", "a1"),
                ("android_instances", "i1"),
                ("assignments", "as1"),
                ("account_activity", "act1"),
            ):
                row = db.execute(
                    f"SELECT workspace_id FROM {table} WHERE id=?",
                    (record_id,),
                ).fetchone()
                self.assertEqual(row["workspace_id"], "default")

    def test_memberships_enforce_valid_roles_and_unique_user_per_workspace(self):
        initialize_database(self.db_path)
        with connect(self.db_path) as db:
            db.execute(
                "INSERT INTO users(id,email,password_hash,created_at,updated_at) "
                "VALUES('u1','player@example.test','hash','now','now')"
            )
            db.execute(
                "INSERT INTO workspace_memberships(workspace_id,user_id,role,created_at) "
                "VALUES('default','u1','owner','now')"
            )
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "INSERT INTO workspace_memberships(workspace_id,user_id,role,created_at) "
                    "VALUES('default','u1','member','now')"
                )
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "INSERT INTO workspace_memberships(workspace_id,user_id,role,created_at) "
                    "VALUES('default','u1','superuser','now')"
                )

    def test_reinitialization_is_safe_and_does_not_duplicate_default_workspace(self):
        initialize_database(self.db_path)
        initialize_database(self.db_path)
        with connect(self.db_path) as db:
            count = db.execute(
                "SELECT COUNT(*) FROM workspaces WHERE id='default'"
            ).fetchone()[0]
            self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
