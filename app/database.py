"""SQLite persistence for Monkey Bot's core registry."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

DEFAULT_DB_PATH = Path('./data/monkey-bot.sqlite3')

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS workspaces (
 id TEXT PRIMARY KEY,
 name TEXT NOT NULL,
 created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
 id TEXT PRIMARY KEY,
 email TEXT NOT NULL UNIQUE COLLATE NOCASE,
 password_hash TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'active'
 CHECK(status IN ('active','suspended')),
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workspace_memberships (
 workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
 user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 role TEXT NOT NULL DEFAULT 'member' CHECK(role IN ('owner','admin','member')),
 created_at TEXT NOT NULL,
 PRIMARY KEY(workspace_id,user_id)
);
CREATE INDEX IF NOT EXISTS workspace_memberships_by_user
 ON workspace_memberships(user_id, workspace_id);
CREATE TABLE IF NOT EXISTS workspace_invites (
 id TEXT PRIMARY KEY,
 workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
 token_hash TEXT NOT NULL UNIQUE,
 role TEXT NOT NULL DEFAULT 'member' CHECK(role IN ('admin','member')),
 created_by_user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
 expires_at TEXT NOT NULL,
 accepted_at TEXT,
 created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS user_api_tokens (
 id TEXT PRIMARY KEY,
 user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 token_hash TEXT NOT NULL UNIQUE,
 label TEXT NOT NULL,
 created_at TEXT NOT NULL,
 last_used_at TEXT,
 revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS user_api_tokens_by_user
 ON user_api_tokens(user_id, revoked_at);
CREATE TABLE IF NOT EXISTS runtime_host_credentials (
 host_id TEXT PRIMARY KEY,
 token_hash TEXT NOT NULL,
 created_at TEXT NOT NULL,
 revoked_at TEXT
);
CREATE TABLE IF NOT EXISTS runtime_host_enrollments (
 id TEXT PRIMARY KEY,
 host_id TEXT NOT NULL,
 code_hash TEXT NOT NULL UNIQUE,
 created_at TEXT NOT NULL,
 expires_at TEXT NOT NULL,
 consumed_at TEXT,
 revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS runtime_host_enrollments_by_host
 ON runtime_host_enrollments(host_id, created_at DESC);
CREATE TABLE IF NOT EXISTS accounts (
 id TEXT PRIMARY KEY, label TEXT NOT NULL, game_server TEXT,
 account_reference TEXT, status TEXT NOT NULL DEFAULT 'active'
 CHECK(status IN ('active','paused','archived')),
 notes TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS android_instances (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, provider TEXT, region TEXT,
 status TEXT NOT NULL DEFAULT 'planned'
 CHECK(status IN ('planned','provisioning','online','offline','error')),
 endpoint TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 last_seen_at TEXT, heartbeat_token_hash TEXT, runtime_seen_at TEXT
);
CREATE TABLE IF NOT EXISTS assignments (
 id TEXT PRIMARY KEY,
 account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 instance_id TEXT NOT NULL REFERENCES android_instances(id) ON DELETE CASCADE,
 assigned_at TEXT NOT NULL, released_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_assignment_per_account
 ON assignments(account_id) WHERE released_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS one_active_assignment_per_instance
 ON assignments(instance_id) WHERE released_at IS NULL;
CREATE INDEX IF NOT EXISTS assignments_history ON assignments(account_id, assigned_at DESC);
CREATE TABLE IF NOT EXISTS account_activity (
 id TEXT PRIMARY KEY,
 account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 activity_type TEXT NOT NULL CHECK(activity_type IN ('stamina','rally','event_points','upgrade','note')),
 amount REAL,
 details TEXT,
 occurred_at TEXT NOT NULL,
 created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS account_activity_recent
 ON account_activity(account_id, occurred_at DESC);
"""

def database_path() -> Path:
    return Path(os.environ.get('MONKEY_BOT_DB', str(DEFAULT_DB_PATH))).expanduser()

def connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path is not None else database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA foreign_keys = ON')
    return connection

def initialize_database(db_path: str | Path | None = None) -> None:
    with connect(db_path) as connection:
        connection.executescript(SCHEMA)
        # Establish a default workspace for existing single-owner installations.
        # Existing records are backfilled before tenant-scoped API access is enabled.
        connection.execute(
            "INSERT OR IGNORE INTO workspaces(id,name,created_at) VALUES('default','Default workspace',CURRENT_TIMESTAMP)"
        )
        tenant_tables = ('accounts', 'android_instances', 'assignments', 'account_activity')
        for table in tenant_tables:
            columns = {row['name'] for row in connection.execute(f'PRAGMA table_info({table})')}
            if 'workspace_id' not in columns:
                connection.execute(f'ALTER TABLE {table} ADD COLUMN workspace_id TEXT')
            connection.execute(
                f"UPDATE {table} SET workspace_id='default' WHERE workspace_id IS NULL OR workspace_id=''"
            )
        connection.execute(
            'CREATE INDEX IF NOT EXISTS accounts_by_workspace ON accounts(workspace_id, created_at)'
        )
        connection.execute(
            'CREATE INDEX IF NOT EXISTS instances_by_workspace ON android_instances(workspace_id, created_at)'
        )
        connection.execute(
            'CREATE INDEX IF NOT EXISTS assignments_by_workspace ON assignments(workspace_id, assigned_at DESC)'
        )
        connection.execute(
            'CREATE INDEX IF NOT EXISTS activity_by_workspace ON account_activity(workspace_id, occurred_at DESC)'
        )
        # Additive migration for databases created before instance heartbeats existed.
        columns = {row['name'] for row in connection.execute('PRAGMA table_info(android_instances)')}
        if 'last_seen_at' not in columns:
            connection.execute('ALTER TABLE android_instances ADD COLUMN last_seen_at TEXT')
        if 'heartbeat_token_hash' not in columns:
            connection.execute('ALTER TABLE android_instances ADD COLUMN heartbeat_token_hash TEXT')
        if 'runtime_seen_at' not in columns:
            connection.execute('ALTER TABLE android_instances ADD COLUMN runtime_seen_at TEXT')
