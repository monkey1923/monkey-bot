"""SQLite persistence for Monkey Bot's core registry."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

DEFAULT_DB_PATH = Path('./data/monkey-bot.sqlite3')

SCHEMA = """
PRAGMA foreign_keys = ON;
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
        # Additive migration for databases created before instance heartbeats existed.
        columns = {row['name'] for row in connection.execute('PRAGMA table_info(android_instances)')}
        if 'last_seen_at' not in columns:
            connection.execute('ALTER TABLE android_instances ADD COLUMN last_seen_at TEXT')
        if 'heartbeat_token_hash' not in columns:
            connection.execute('ALTER TABLE android_instances ADD COLUMN heartbeat_token_hash TEXT')
        if 'runtime_seen_at' not in columns:
            connection.execute('ALTER TABLE android_instances ADD COLUMN runtime_seen_at TEXT')

        connection.execute("""CREATE TABLE IF NOT EXISTS account_policies (
            account_id TEXT PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
            daily_enabled INTEGER NOT NULL DEFAULT 1 CHECK(daily_enabled IN (0,1)),
            collect_enabled INTEGER NOT NULL DEFAULT 1 CHECK(collect_enabled IN (0,1)),
            train_enabled INTEGER NOT NULL DEFAULT 1 CHECK(train_enabled IN (0,1)),
            upgrade_enabled INTEGER NOT NULL DEFAULT 0 CHECK(upgrade_enabled IN (0,1)),
            target_nest_count INTEGER NOT NULL DEFAULT 48 CHECK(target_nest_count = 48),
            target_queen_level INTEGER NOT NULL DEFAULT 15 CHECK(target_queen_level = 15),
            upgrade_stage INTEGER NOT NULL DEFAULT 15 CHECK(upgrade_stage IN (15,24,37,40)),
            upgrade_locked INTEGER NOT NULL DEFAULT 0 CHECK(upgrade_locked IN (0,1)),
            state_move_confirmed_at TEXT,
            priority INTEGER NOT NULL DEFAULT 3 CHECK(priority BETWEEN 1 AND 5)
        )""")
        policy_columns = {row['name'] for row in connection.execute('PRAGMA table_info(account_policies)')}
        if 'target_queen_level' not in policy_columns:
            connection.execute("ALTER TABLE account_policies ADD COLUMN target_queen_level INTEGER NOT NULL DEFAULT 15 CHECK(target_queen_level = 15)")
        if 'upgrade_stage' not in policy_columns:
            connection.execute("ALTER TABLE account_policies ADD COLUMN upgrade_stage INTEGER NOT NULL DEFAULT 15 CHECK(upgrade_stage IN (15,24,37,40))")
        if 'upgrade_locked' not in policy_columns:
            connection.execute("ALTER TABLE account_policies ADD COLUMN upgrade_locked INTEGER NOT NULL DEFAULT 0 CHECK(upgrade_locked IN (0,1))")
        if 'state_move_confirmed_at' not in policy_columns:
            connection.execute("ALTER TABLE account_policies ADD COLUMN state_move_confirmed_at TEXT")
        connection.execute("""CREATE TABLE IF NOT EXISTS account_nest_progress (
            account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            nest_number INTEGER NOT NULL CHECK(nest_number BETWEEN 1 AND 48),
            queen_level INTEGER NOT NULL DEFAULT 1 CHECK(queen_level BETWEEN 1 AND 99),
            updated_at TEXT NOT NULL,
            PRIMARY KEY(account_id, nest_number)
        )""")
