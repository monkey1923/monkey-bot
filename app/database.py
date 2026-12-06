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
 last_seen_at TEXT, heartbeat_token_hash TEXT, runtime_seen_at TEXT,
 runtime_verified_at TEXT
);
CREATE TABLE IF NOT EXISTS provider_resources (
 instance_id TEXT PRIMARY KEY REFERENCES android_instances(id) ON DELETE CASCADE,
 provider_name TEXT NOT NULL,
 external_id TEXT NOT NULL,
 provider_state TEXT NOT NULL,
 region TEXT,
 endpoint TEXT,
 simulated INTEGER NOT NULL DEFAULT 0 CHECK(simulated IN (0,1)),
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 UNIQUE(provider_name, external_id)
);
CREATE TABLE IF NOT EXISTS provider_host_reports (
 provider_name TEXT PRIMARY KEY,
 status TEXT NOT NULL CHECK(status IN ('online','degraded','offline')),
 reported_at TEXT NOT NULL,
 cpu_count INTEGER,
 memory_total_mb INTEGER,
 memory_available_mb INTEGER,
 disk_total_mb INTEGER,
 disk_available_mb INTEGER,
 kvm_available INTEGER NOT NULL DEFAULT 0 CHECK(kvm_available IN (0,1)),
 docker_available INTEGER NOT NULL DEFAULT 0 CHECK(docker_available IN (0,1)),
 active_containers INTEGER NOT NULL DEFAULT 0,
 details_json TEXT NOT NULL DEFAULT '{}'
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
CREATE TABLE IF NOT EXISTS rotation_queue (
 id TEXT PRIMARY KEY,
 account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
 instance_id TEXT NOT NULL REFERENCES android_instances(id) ON DELETE CASCADE,
 task_type TEXT NOT NULL DEFAULT 'daily' CHECK(task_type IN ('daily','upgrade','rally')),
 priority INTEGER NOT NULL DEFAULT 3 CHECK(priority BETWEEN 1 AND 10),
 status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','reserved','paused','completed')),
 due_at TEXT NOT NULL,
 reserved_at TEXT,
 lease_expires_at TEXT,
 attempt_count INTEGER NOT NULL DEFAULT 0 CHECK(attempt_count >= 0),
 last_error TEXT,
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS rotation_queue_due
 ON rotation_queue(status, due_at, priority DESC, created_at);
CREATE TABLE IF NOT EXISTS rotation_observations (
 id TEXT PRIMARY KEY,
 queue_item_id TEXT NOT NULL REFERENCES rotation_queue(id) ON DELETE CASCADE,
 instance_id TEXT NOT NULL REFERENCES android_instances(id) ON DELETE CASCADE,
 observed_at TEXT NOT NULL,
 state TEXT NOT NULL,
 confidence REAL NOT NULL,
 reason TEXT NOT NULL,
 evidence_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS rotation_observations_task
 ON rotation_observations(queue_item_id, observed_at DESC);
CREATE TABLE IF NOT EXISTS showdown_events (
 id TEXT PRIMARY KEY,
 name TEXT NOT NULL,
 starts_at TEXT NOT NULL,
 ends_at TEXT NOT NULL,
 target_points INTEGER NOT NULL DEFAULT 2400 CHECK(target_points=2400),
 status TEXT NOT NULL DEFAULT 'planned' CHECK(status IN ('planned','active','completed')),
 board_managed_by_r4 INTEGER NOT NULL DEFAULT 1 CHECK(board_managed_by_r4 IN (0,1)),
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 CHECK(ends_at > starts_at)
);
CREATE TABLE IF NOT EXISTS showdown_nest_progress (
 event_id TEXT NOT NULL REFERENCES showdown_events(id) ON DELETE CASCADE,
 nest_id TEXT NOT NULL,
 instance_id TEXT REFERENCES android_instances(id) ON DELETE SET NULL,
 points INTEGER NOT NULL DEFAULT 0 CHECK(points >= 0),
 last_quest TEXT,
 updated_at TEXT NOT NULL,
 PRIMARY KEY(event_id,nest_id)
);
CREATE INDEX IF NOT EXISTS showdown_progress_event_points
 ON showdown_nest_progress(event_id,points DESC);
CREATE TABLE IF NOT EXISTS showdown_quest_offers (
 event_id TEXT NOT NULL REFERENCES showdown_events(id) ON DELETE CASCADE,
 offer_id TEXT NOT NULL,
 quest_name TEXT NOT NULL,
 points INTEGER NOT NULL CHECK(points > 0),
 available INTEGER NOT NULL DEFAULT 1 CHECK(available IN (0,1)),
 observed_at TEXT NOT NULL,
 PRIMARY KEY(event_id,offer_id)
);
CREATE INDEX IF NOT EXISTS showdown_offers_available
 ON showdown_quest_offers(event_id,available,points);
CREATE TABLE IF NOT EXISTS recovery_requests (
 id TEXT PRIMARY KEY,
 instance_id TEXT NOT NULL REFERENCES android_instances(id) ON DELETE CASCADE,
 reason TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending'
   CHECK(status IN ('pending','approved','dismissed','completed')),
 requested_at TEXT NOT NULL,
 reviewed_at TEXT,
 reviewed_by TEXT,
 attempt_count INTEGER NOT NULL DEFAULT 0 CHECK(attempt_count BETWEEN 0 AND 3),
 last_attempt_at TEXT,
 last_error TEXT
);
CREATE INDEX IF NOT EXISTS recovery_requests_instance_recent
 ON recovery_requests(instance_id, requested_at DESC);

CREATE UNIQUE INDEX IF NOT EXISTS rotation_queue_one_open_item
 ON rotation_queue(account_id, instance_id, task_type)
 WHERE status IN ('queued','reserved','paused');

CREATE TABLE IF NOT EXISTS notification_outbox (
 id TEXT PRIMARY KEY,
 event_key TEXT NOT NULL UNIQUE,
 severity TEXT NOT NULL DEFAULT 'info'
   CHECK(severity IN ('info','success','warning','error')),
 title TEXT NOT NULL,
 message TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending'
   CHECK(status IN ('pending','delivered','failed')),
 attempt_count INTEGER NOT NULL DEFAULT 0 CHECK(attempt_count >= 0),
 available_at TEXT NOT NULL,
 last_error TEXT,
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 delivered_at TEXT,
 read_at TEXT
);
CREATE INDEX IF NOT EXISTS notification_outbox_pending
 ON notification_outbox(status,available_at,created_at);
CREATE INDEX IF NOT EXISTS notification_outbox_unread
 ON notification_outbox(read_at,created_at DESC);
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
        # Additive account-plan migration; defaults preserve daily coverage for
        # every existing account while keeping nest building opt-in.
        account_columns = {row['name'] for row in connection.execute('PRAGMA table_info(accounts)')}
        account_plan_columns = {
            'daily_enabled': 'INTEGER NOT NULL DEFAULT 1 CHECK(daily_enabled IN (0,1))',
            'nest_goal_enabled': 'INTEGER NOT NULL DEFAULT 0 CHECK(nest_goal_enabled IN (0,1))',
            'nest_target': 'INTEGER NOT NULL DEFAULT 48 CHECK(nest_target BETWEEN 1 AND 48)',
            'queen_level': 'INTEGER CHECK(queen_level BETWEEN 1 AND 40)',
            'queen_target': 'INTEGER NOT NULL DEFAULT 15 CHECK(queen_target IN (15,24,37,40))',
        }
        for column, definition in account_plan_columns.items():
            if column not in account_columns:
                connection.execute(f'ALTER TABLE accounts ADD COLUMN {column} {definition}')
        # Additive migration for databases created before instance heartbeats existed.
        columns = {row['name'] for row in connection.execute('PRAGMA table_info(android_instances)')}
        if 'last_seen_at' not in columns:
            connection.execute('ALTER TABLE android_instances ADD COLUMN last_seen_at TEXT')
        if 'heartbeat_token_hash' not in columns:
            connection.execute('ALTER TABLE android_instances ADD COLUMN heartbeat_token_hash TEXT')
        if 'runtime_seen_at' not in columns:
            connection.execute('ALTER TABLE android_instances ADD COLUMN runtime_seen_at TEXT')
        if 'runtime_verified_at' not in columns:
            connection.execute('ALTER TABLE android_instances ADD COLUMN runtime_verified_at TEXT')
        recovery_columns = {row['name'] for row in connection.execute('PRAGMA table_info(recovery_requests)')}
        if 'last_error' not in recovery_columns:
            connection.execute('ALTER TABLE recovery_requests ADD COLUMN last_error TEXT')
        queue_columns = {row['name'] for row in connection.execute('PRAGMA table_info(rotation_queue)')}
        if 'lease_expires_at' not in queue_columns:
            connection.execute('ALTER TABLE rotation_queue ADD COLUMN lease_expires_at TEXT')
        if 'attempt_count' not in queue_columns:
            connection.execute('ALTER TABLE rotation_queue ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 0')
        if 'last_error' not in queue_columns:
            connection.execute('ALTER TABLE rotation_queue ADD COLUMN last_error TEXT')
        queue_definition = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='rotation_queue'"
        ).fetchone()['sql']
        if "'rally'" not in queue_definition:
            # SQLite cannot alter a CHECK constraint in place. Rebuild the queue
            # table while preserving every queued task and its lease metadata.
            connection.execute("""CREATE TABLE rotation_queue_new (
                id TEXT PRIMARY KEY,
                account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                instance_id TEXT NOT NULL REFERENCES android_instances(id) ON DELETE CASCADE,
                task_type TEXT NOT NULL DEFAULT 'daily'
                    CHECK(task_type IN ('daily','upgrade','rally')),
                priority INTEGER NOT NULL DEFAULT 3 CHECK(priority BETWEEN 1 AND 10),
                status TEXT NOT NULL DEFAULT 'queued'
                    CHECK(status IN ('queued','reserved','paused','completed')),
                due_at TEXT NOT NULL,
                reserved_at TEXT,
                lease_expires_at TEXT,
                attempt_count INTEGER NOT NULL DEFAULT 0 CHECK(attempt_count >= 0),
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")
            connection.execute("""INSERT INTO rotation_queue_new
                (id,account_id,instance_id,task_type,priority,status,due_at,
                 reserved_at,lease_expires_at,attempt_count,last_error,created_at,updated_at)
                SELECT id,account_id,instance_id,task_type,priority,status,due_at,
                       reserved_at,lease_expires_at,attempt_count,last_error,created_at,updated_at
                FROM rotation_queue""")
            connection.execute("DROP TABLE rotation_queue")
            connection.execute("ALTER TABLE rotation_queue_new RENAME TO rotation_queue")
            connection.execute("""CREATE INDEX IF NOT EXISTS rotation_queue_due
                ON rotation_queue(status,due_at,priority DESC,created_at)""")
            connection.execute("""CREATE UNIQUE INDEX IF NOT EXISTS rotation_queue_one_open_item
                ON rotation_queue(account_id,instance_id,task_type)
                WHERE status IN ('queued','reserved','paused')""")
