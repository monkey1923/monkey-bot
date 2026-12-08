"""Persistent, resource-aware instance scheduler for Monkey Bot.

This module manages desired guest assignments; it does not itself launch an
Android emulator. A platform runtime adapter must perform guest operations.
Only Python's standard library is required.
"""
from __future__ import annotations

import sqlite3
import time
import hmac
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any


ACTIVE_STATES = ("starting", "running", "stopping", "orphaned")


@dataclass(frozen=True)
class HostCapacity:
    host_id: str
    platform: str
    cpu_slots: int
    memory_mb: int
    storage_mb: int
    max_instances: int
    readiness_status: str = "unknown"
    readiness_blockers: tuple[str, ...] = ()


class InstanceScheduler:
    """SQLite-backed queue, host registry, leases, and global active limit."""

    def __init__(
        self,
        database: str | Path,
        active_limit: int = 160,
        total_capacity_limit: int | None = None,
        lease_seconds: int = 90,
        heartbeat_timeout: int = 60,
        clock=time.time,
    ) -> None:
        if active_limit < 1 or (total_capacity_limit is not None and total_capacity_limit < 1) or lease_seconds < 1 or heartbeat_timeout < 1:
            raise ValueError("limits and timeouts must be positive")
        if total_capacity_limit is not None and active_limit > total_capacity_limit:
            raise ValueError("active_limit cannot exceed total_capacity_limit")
        self.database = str(database)
        self.active_limit = active_limit
        self.total_capacity_limit = total_capacity_limit
        self.lease_seconds = lease_seconds
        self.heartbeat_timeout = heartbeat_timeout
        self.clock = clock
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA busy_timeout = 15000")
        return db

    def _initialize(self) -> None:
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runtime_hosts (
                    host_id TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    cpu_slots INTEGER NOT NULL CHECK(cpu_slots >= 0),
                    memory_mb INTEGER NOT NULL CHECK(memory_mb >= 0),
                    storage_mb INTEGER NOT NULL CHECK(storage_mb >= 0),
                    max_instances INTEGER NOT NULL CHECK(max_instances >= 0),
                    last_seen REAL NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS runtime_host_readiness (
                    host_id TEXT PRIMARY KEY,
                    readiness_status TEXT NOT NULL,
                    blockers_json TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    FOREIGN KEY(host_id) REFERENCES runtime_hosts(host_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS runtime_host_agent_ownership (
                    host_id TEXT PRIMARY KEY,
                    owner_token TEXT NOT NULL,
                    lease_expires REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    FOREIGN KEY(host_id) REFERENCES runtime_hosts(host_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS instance_profiles (
                    instance_id TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    cpu_slots INTEGER NOT NULL CHECK(cpu_slots > 0),
                    memory_mb INTEGER NOT NULL CHECK(memory_mb > 0),
                    storage_mb INTEGER NOT NULL CHECK(storage_mb >= 0),
                    state TEXT NOT NULL,
                    host_id TEXT,
                    lease_token TEXT,
                    lease_expires REAL,
                    updated_at REAL NOT NULL,
                    last_error TEXT,
                    failure_count INTEGER NOT NULL DEFAULT 0,
                    retry_after REAL,
                    paused INTEGER NOT NULL DEFAULT 0 CHECK(paused IN (0,1)),
                    workspace_id TEXT NOT NULL DEFAULT 'default',
                    FOREIGN KEY(host_id) REFERENCES runtime_hosts(host_id)
                );
                CREATE TABLE IF NOT EXISTS workspace_dispatch (
                    workspace_id TEXT PRIMARY KEY,
                    last_scheduled_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS workspace_limits (
                    workspace_id TEXT PRIMARY KEY,
                    max_profiles INTEGER,
                    max_active INTEGER,
                    updated_at REAL NOT NULL,
                    CHECK(max_profiles IS NULL OR max_profiles >= 0),
                    CHECK(max_active IS NULL OR max_active >= 0)
                );
                CREATE TABLE IF NOT EXISTS runtime_lease_recovery (
                    instance_id TEXT PRIMARY KEY,
                    lease_token TEXT NOT NULL,
                    restart_attempts INTEGER NOT NULL DEFAULT 0 CHECK(restart_attempts >= 0),
                    restart_pending INTEGER NOT NULL DEFAULT 0 CHECK(restart_pending IN (0,1)),
                    startup_started_at REAL,
                    FOREIGN KEY(instance_id) REFERENCES instance_profiles(instance_id)
                        ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_instances_queue
                    ON instance_profiles(state, updated_at);
                CREATE INDEX IF NOT EXISTS idx_instances_host
                    ON instance_profiles(host_id, state);
                CREATE TABLE IF NOT EXISTS runtime_guest_health (
                    instance_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    detail TEXT,
                    checked_at REAL NOT NULL,
                    FOREIGN KEY(instance_id) REFERENCES instance_profiles(instance_id)
                        ON DELETE CASCADE
                );
            """)
            # Add retry and lease-recovery metadata to existing databases without a reset.
            recovery_columns = {row["name"] for row in db.execute("PRAGMA table_info(runtime_lease_recovery)")}
            if "health_failures" not in recovery_columns:
                db.execute("ALTER TABLE runtime_lease_recovery ADD COLUMN health_failures INTEGER NOT NULL DEFAULT 0")
            if "restart_pending" not in recovery_columns:
                db.execute("ALTER TABLE runtime_lease_recovery ADD COLUMN restart_pending INTEGER NOT NULL DEFAULT 0")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(instance_profiles)")}
            if "failure_count" not in columns:
                db.execute("ALTER TABLE instance_profiles ADD COLUMN failure_count INTEGER NOT NULL DEFAULT 0")
            if "retry_after" not in columns:
                db.execute("ALTER TABLE instance_profiles ADD COLUMN retry_after REAL")
            if "paused" not in columns:
                db.execute("ALTER TABLE instance_profiles ADD COLUMN paused INTEGER NOT NULL DEFAULT 0")
            if "workspace_id" not in columns:
                db.execute("ALTER TABLE instance_profiles ADD COLUMN workspace_id TEXT NOT NULL DEFAULT 'default'")
            db.execute("CREATE INDEX IF NOT EXISTS idx_instances_workspace_queue ON instance_profiles(workspace_id,state,paused,updated_at)")

    @staticmethod
    def _validate_id(value: str, label: str) -> None:
        if not value or not value.strip():
            raise ValueError(f"{label} is required")

    def register_host(self, capacity: HostCapacity) -> None:
        self._validate_id(capacity.host_id, "host_id")
        self._validate_id(capacity.platform, "platform")
        values = (
            capacity.cpu_slots,
            capacity.memory_mb,
            capacity.storage_mb,
            capacity.max_instances,
        )
        if any(value < 0 for value in values):
            raise ValueError("host capacities cannot be negative")

        now = self.clock()
        readiness_status = capacity.readiness_status
        if readiness_status not in {"ready", "blocked", "unknown"}:
            readiness_status = "unknown"
        readiness_blockers = list(capacity.readiness_blockers)[:30]

        with self._connect() as db:
            db.execute(
                """
                INSERT INTO runtime_hosts
                    (host_id, platform, cpu_slots, memory_mb, storage_mb,
                     max_instances, last_seen, enabled)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(host_id) DO UPDATE SET
                    platform=excluded.platform,
                    cpu_slots=excluded.cpu_slots,
                    memory_mb=excluded.memory_mb,
                    storage_mb=excluded.storage_mb,
                    max_instances=excluded.max_instances,
                    last_seen=excluded.last_seen,
                    enabled=1
                """,
                (capacity.host_id, capacity.platform, *values, now),
            )
            db.execute(
                """
                INSERT INTO runtime_host_readiness
                    (host_id, readiness_status, blockers_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(host_id) DO UPDATE SET
                    readiness_status=excluded.readiness_status,
                    blockers_json=excluded.blockers_json,
                    updated_at=excluded.updated_at
                """,
                (
                    capacity.host_id,
                    readiness_status,
                    __import__("json").dumps(readiness_blockers),
                    now,
                ),
            )

    def heartbeat(self, host_id: str) -> bool:
        self._validate_id(host_id, "host_id")
        with self._connect() as db:
            cur = db.execute(
                "UPDATE runtime_hosts SET last_seen=? WHERE host_id=? AND enabled=1",
                (self.clock(), host_id),
            )
            return cur.rowcount == 1

    def acquire_host_agent_ownership(
        self, host_id: str, owner_token: str, ttl_seconds: int = 30,
    ) -> bool:
        """Atomically acquire or renew one host's exclusive agent-process lease."""
        self._validate_id(host_id, "host_id")
        self._validate_id(owner_token, "owner_token")
        if ttl_seconds < 1:
            raise ValueError("ownership ttl must be positive")
        now = self.clock()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            host = db.execute(
                "SELECT 1 FROM runtime_hosts WHERE host_id=? AND enabled=1",
                (host_id,),
            ).fetchone()
            if host is None:
                db.rollback()
                return False
            current = db.execute(
                "SELECT owner_token,lease_expires FROM runtime_host_agent_ownership WHERE host_id=?",
                (host_id,),
            ).fetchone()
            if current and current["owner_token"] != owner_token and current["lease_expires"] > now:
                db.rollback()
                return False
            db.execute("""
                INSERT INTO runtime_host_agent_ownership(host_id,owner_token,lease_expires,updated_at)
                VALUES(?,?,?,?)
                ON CONFLICT(host_id) DO UPDATE SET
                  owner_token=excluded.owner_token,
                  lease_expires=excluded.lease_expires,
                  updated_at=excluded.updated_at
            """, (host_id, owner_token, now + ttl_seconds, now))
            db.commit()
            return True

    def renew_host_agent_ownership(
        self, host_id: str, owner_token: str, ttl_seconds: int = 30,
    ) -> bool:
        """Renew only a still-live ownership lease held by this agent process."""
        self._validate_id(host_id, "host_id")
        self._validate_id(owner_token, "owner_token")
        if ttl_seconds < 1:
            raise ValueError("ownership ttl must be positive")
        now = self.clock()
        with self._connect() as db:
            cursor = db.execute("""
                UPDATE runtime_host_agent_ownership
                SET lease_expires=?, updated_at=?
                WHERE host_id=? AND owner_token=? AND lease_expires>?
            """, (now + ttl_seconds, now, host_id, owner_token, now))
            return cursor.rowcount == 1

    def validate_host_agent_ownership(self, host_id: str, owner_token: str) -> bool:
        """Return true only for the current, unexpired owner of a registered host."""
        if not owner_token:
            return False
        now = self.clock()
        with self._connect() as db:
            row = db.execute(
                "SELECT owner_token,lease_expires FROM runtime_host_agent_ownership WHERE host_id=?",
                (host_id,),
            ).fetchone()
        return bool(
            row and row["lease_expires"] > now
            and hmac.compare_digest(row["owner_token"], owner_token)
        )

    def release_host_agent_ownership(self, host_id: str, owner_token: str) -> bool:
        """Release ownership only when the caller still owns the host lease."""
        self._validate_id(host_id, "host_id")
        self._validate_id(owner_token, "owner_token")
        with self._connect() as db:
            cursor = db.execute(
                "DELETE FROM runtime_host_agent_ownership WHERE host_id=? AND owner_token=?",
                (host_id, owner_token),
            )
            return cursor.rowcount == 1

    def set_workspace_limits(
        self, workspace_id: str, max_profiles: int | None = None,
        max_active: int | None = None,
    ) -> None:
        """Set optional per-workspace profile and concurrent-active ceilings."""
        self._validate_id(workspace_id, "workspace_id")
        if max_profiles is not None and max_profiles < 0:
            raise ValueError("max_profiles cannot be negative")
        if max_active is not None and max_active < 0:
            raise ValueError("max_active cannot be negative")
        with self._connect() as db:
            db.execute("""
                INSERT INTO workspace_limits(workspace_id,max_profiles,max_active,updated_at)
                VALUES(?,?,?,?)
                ON CONFLICT(workspace_id) DO UPDATE SET
                  max_profiles=excluded.max_profiles,
                  max_active=excluded.max_active,
                  updated_at=excluded.updated_at
            """, (workspace_id, max_profiles, max_active, self.clock()))

    def workspace_usage(self, workspace_id: str) -> dict[str, int | None]:
        """Return profile/active usage alongside configured workspace ceilings."""
        self._validate_id(workspace_id, "workspace_id")
        with self._connect() as db:
            counts = db.execute("""
                SELECT COUNT(*) profiles,
                       SUM(CASE WHEN state IN (?, ?, ?, ?) THEN 1 ELSE 0 END) active
                FROM instance_profiles WHERE workspace_id=?
            """, (*ACTIVE_STATES, workspace_id)).fetchone()
            limits = db.execute(
                "SELECT max_profiles,max_active FROM workspace_limits WHERE workspace_id=?",
                (workspace_id,)
            ).fetchone()
        return {
            "profiles": int(counts["profiles"] or 0),
            "active": int(counts["active"] or 0),
            "max_profiles": limits["max_profiles"] if limits else None,
            "max_active": limits["max_active"] if limits else None,
        }

    def enqueue(
        self, instance_id: str, platform: str, cpu_slots: int = 1,
        memory_mb: int = 1024, storage_mb: int = 0,
        workspace_id: str = "default",
    ) -> None:
        self._validate_id(instance_id, "instance_id")
        self._validate_id(platform, "platform")
        self._validate_id(workspace_id, "workspace_id")
        if cpu_slots < 1 or memory_mb < 1 or storage_mb < 0:
            raise ValueError("instance resource requirements are invalid")
        now = self.clock()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            exists = db.execute(
                "SELECT platform, workspace_id FROM instance_profiles WHERE instance_id=?",
                (instance_id,)
            ).fetchone()
            if exists:
                if exists["workspace_id"] != workspace_id:
                    db.rollback()
                    raise ValueError("instance profile already belongs to another workspace")
                if exists["platform"] != platform:
                    db.rollback()
                    raise ValueError("instance profile platform does not match the requested platform")
                db.commit()
                return
            workspace_limit = db.execute(
                "SELECT max_profiles FROM workspace_limits WHERE workspace_id=?",
                (workspace_id,)
            ).fetchone()
            if workspace_limit and workspace_limit["max_profiles"] is not None:
                workspace_total = db.execute(
                    "SELECT COUNT(*) FROM instance_profiles WHERE workspace_id=?",
                    (workspace_id,)
                ).fetchone()[0]
                if workspace_total >= workspace_limit["max_profiles"]:
                    db.rollback()
                    raise ValueError(
                        f"workspace profile limit reached ({workspace_limit['max_profiles']})"
                    )
            if self.total_capacity_limit is not None:
                total = db.execute("SELECT COUNT(*) FROM instance_profiles").fetchone()[0]
                if total >= self.total_capacity_limit:
                    db.rollback()
                    raise ValueError(
                        f"fleet capacity reached ({self.total_capacity_limit} instance profiles)"
                    )
            db.execute("""
                INSERT INTO instance_profiles
                (instance_id, platform, cpu_slots, memory_mb, storage_mb,
                 state, updated_at, workspace_id)
                VALUES (?, ?, ?, ?, ?, 'queued', ?, ?)
            """, (instance_id, platform, cpu_slots, memory_mb, storage_mb, now, workspace_id))
            db.commit()

    def set_profile_paused(self, instance_id: str, paused: bool) -> bool:
        """Pause or resume a queued profile without interrupting active guests."""
        self._validate_id(instance_id, "instance_id")
        with self._connect() as db:
            cur = db.execute("""
                UPDATE instance_profiles SET paused=?, updated_at=?
                WHERE instance_id=? AND state='queued'
            """, (1 if paused else 0, self.clock(), instance_id))
            return cur.rowcount == 1

    def retry_profile_now(self, instance_id: str) -> bool:
        """Clear a queued profile's cooldown; does not override an operator pause."""
        self._validate_id(instance_id, "instance_id")
        with self._connect() as db:
            cur = db.execute("""
                UPDATE instance_profiles
                SET retry_after=NULL, updated_at=?
                WHERE instance_id=? AND state='queued' AND paused=0
            """, (self.clock(), instance_id))
            return cur.rowcount == 1

    def schedule(self, limit: int = 1, host_id: str | None = None) -> list[dict[str, Any]]:
        """Assign queued profiles to fresh hosts, respecting all capacity limits."""
        if limit < 1:
            return []
        # Reconcile expired assignments before calculating fleet/host capacity.
        # Starting leases return to retry; expired running leases become orphans
        # and reserve resources until their old host confirms shutdown.
        self.reap_expired_leases()
        now = self.clock()
        assignments: list[dict[str, Any]] = []
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            active = db.execute(
                "SELECT COUNT(*) FROM instance_profiles WHERE state IN (?, ?, ?, ?)",
                ACTIVE_STATES,
            ).fetchone()[0]
            global_slots = max(0, self.active_limit - active)
            workspace_active_caps = {
                row["workspace_id"]: row["max_active"]
                for row in db.execute(
                    "SELECT workspace_id,max_active FROM workspace_limits WHERE max_active IS NOT NULL"
                ).fetchall()
            }
            if global_slots == 0:
                db.commit()
                return []

            if host_id is None:
                hosts = db.execute("""
                    SELECT h.* FROM runtime_hosts h
                    LEFT JOIN runtime_host_readiness r ON r.host_id=h.host_id
                    WHERE h.enabled=1 AND h.last_seen >= ?
                      AND COALESCE(r.readiness_status, 'unknown') != 'blocked'
                    ORDER BY h.last_seen DESC, h.host_id
                """, (now - self.heartbeat_timeout,)).fetchall()
            else:
                hosts = db.execute("""
                    SELECT h.* FROM runtime_hosts h
                    LEFT JOIN runtime_host_readiness r ON r.host_id=h.host_id
                    WHERE h.enabled=1 AND h.last_seen >= ? AND h.host_id=?
                      AND COALESCE(r.readiness_status, 'unknown') != 'blocked'
                """, (now - self.heartbeat_timeout, host_id)).fetchall()

            for host in hosts:
                if len(assignments) >= min(limit, global_slots):
                    break
                used = db.execute("""
                    SELECT COALESCE(SUM(cpu_slots),0) cpu,
                           COALESCE(SUM(memory_mb),0) memory,
                           COALESCE(SUM(storage_mb),0) storage,
                           COUNT(*) amount
                    FROM instance_profiles WHERE host_id=?
                      AND state IN (?, ?, ?, ?)
                """, (host["host_id"], *ACTIVE_STATES)).fetchone()
                room = min(host["max_instances"] - used["amount"],
                           min(limit, global_slots) - len(assignments))
                if room <= 0:
                    continue
                skipped_ids: set[str] = set()
                while used["amount"] < host["max_instances"] and len(assignments) < min(limit, global_slots):
                    excluded = ""
                    params: list[Any] = [host["platform"], now]
                    if skipped_ids:
                        excluded = " AND instance_id NOT IN (" + ",".join("?" for _ in skipped_ids) + ")"
                        params.extend(sorted(skipped_ids))
                    item = db.execute(f"""
                        SELECT * FROM instance_profiles
                        WHERE state='queued' AND platform=? AND paused=0
                          AND (retry_after IS NULL OR retry_after <= ?){excluded}
                        ORDER BY
                          COALESCE((SELECT last_scheduled_at FROM workspace_dispatch d
                                    WHERE d.workspace_id=instance_profiles.workspace_id), 0),
                          updated_at, instance_id
                        LIMIT 1
                    """, params).fetchone()
                    if item is None:
                        break
                    workspace_cap = workspace_active_caps.get(item["workspace_id"])
                    if workspace_cap is not None:
                        workspace_active = db.execute(
                            "SELECT COUNT(*) FROM instance_profiles WHERE workspace_id=? AND state IN (?, ?, ?, ?)",
                            (item["workspace_id"], *ACTIVE_STATES)
                        ).fetchone()[0]
                        if workspace_active >= workspace_cap:
                            skipped_ids.add(item["instance_id"])
                            continue
                    if (used["cpu"] + item["cpu_slots"] > host["cpu_slots"]
                        or used["memory"] + item["memory_mb"] > host["memory_mb"]
                        or used["storage"] + item["storage_mb"] > host["storage_mb"]):
                        skipped_ids.add(item["instance_id"])
                        continue
                    token = uuid.uuid4().hex
                    expires = now + self.lease_seconds
                    changed = db.execute("""
                        UPDATE instance_profiles
                        SET state='starting', host_id=?, lease_token=?,
                            lease_expires=?, updated_at=?
                        WHERE instance_id=? AND state='queued'
                    """, (host["host_id"], token, expires, now, item["instance_id"])).rowcount
                    if changed:
                        assignments.append({
                            "instance_id": item["instance_id"],
                            "host_id": host["host_id"],
                            "platform": host["platform"],
                            "lease_token": token,
                            "lease_expires": expires,
                        })
                        db.execute("""
                            INSERT INTO workspace_dispatch(workspace_id,last_scheduled_at)
                            VALUES(?,?)
                            ON CONFLICT(workspace_id) DO UPDATE SET
                              last_scheduled_at=excluded.last_scheduled_at
                        """, (item["workspace_id"], now + len(assignments) * 0.000001))
                        used = dict(used)
                        used["cpu"] += item["cpu_slots"]
                        used["memory"] += item["memory_mb"]
                        used["storage"] += item["storage_mb"]
                        used["amount"] += 1
                    else:
                        skipped_ids.add(item["instance_id"])
            db.commit()
        return assignments

    def acknowledge_started(self, instance_id: str, lease_token: str, host_id: str | None = None) -> bool:
        with self._connect() as db:
            cur = db.execute("""
                UPDATE instance_profiles SET state='running', updated_at=?
                WHERE instance_id=? AND state='starting' AND lease_token=?
                  AND lease_expires >= ? AND (? IS NULL OR host_id=?)
            """, (self.clock(), instance_id, lease_token, self.clock(), host_id, host_id))
            return cur.rowcount == 1


    def lease_recovery_state(self, instance_id: str, lease_token: str) -> dict[str, Any]:
        """Read recovery counters only for the currently presented lease token."""
        self._validate_id(instance_id, "instance_id")
        with self._connect() as db:
            row = db.execute("""
                SELECT restart_attempts, health_failures, restart_pending, startup_started_at
                FROM runtime_lease_recovery
                WHERE instance_id=? AND lease_token=?
            """, (instance_id, lease_token)).fetchone()
        return dict(row) if row else {"restart_attempts": 0, "health_failures": 0, "restart_pending": 0, "startup_started_at": None}


    def record_lease_health_failure(self, instance_id: str, lease_token: str) -> int:
        """Persist consecutive health failures for the current live lease."""
        with self._connect() as db:
            db.execute("""
                INSERT INTO runtime_lease_recovery(instance_id,lease_token,health_failures)
                SELECT instance_id,?,1 FROM instance_profiles
                WHERE instance_id=? AND lease_token=? AND state='running'
                ON CONFLICT(instance_id) DO UPDATE SET
                    lease_token=excluded.lease_token,
                    health_failures=CASE
                        WHEN runtime_lease_recovery.lease_token=excluded.lease_token
                        THEN runtime_lease_recovery.health_failures+1 ELSE 1 END
            """, (lease_token, instance_id, lease_token))
            row=db.execute("""
                SELECT health_failures FROM runtime_lease_recovery
                WHERE instance_id=? AND lease_token=?
            """, (instance_id, lease_token)).fetchone()
        return int(row["health_failures"]) if row else 0

    def reset_lease_health_failures(self, instance_id: str, lease_token: str) -> bool:
        """Reset the consecutive-failure counter only for the current lease."""
        with self._connect() as db:
            cur=db.execute("""
                UPDATE runtime_lease_recovery SET health_failures=0
                WHERE instance_id=? AND lease_token=? AND EXISTS (
                    SELECT 1 FROM instance_profiles
                    WHERE instance_id=? AND lease_token=? AND state='running'
                )
            """, (instance_id, lease_token, instance_id, lease_token))
        return cur.rowcount == 1

    def record_lease_restart(self, instance_id: str, lease_token: str) -> int:
        """Atomically persist a restart attempt for the current live lease."""
        now = self.clock()
        with self._connect() as db:
            db.execute("""
                INSERT INTO runtime_lease_recovery(instance_id,lease_token,restart_attempts,restart_pending)
                SELECT instance_id,?,1,1 FROM instance_profiles
                WHERE instance_id=? AND lease_token=? AND state IN ('starting','running')
                ON CONFLICT(instance_id) DO UPDATE SET
                    lease_token=excluded.lease_token,
                    restart_attempts=CASE
                        WHEN runtime_lease_recovery.lease_token=excluded.lease_token
                        THEN runtime_lease_recovery.restart_attempts+1 ELSE 1 END,
                    restart_pending=1
            """, (lease_token, instance_id, lease_token))
            row=db.execute("""
                SELECT restart_attempts FROM runtime_lease_recovery
                WHERE instance_id=? AND lease_token=?
            """, (instance_id, lease_token)).fetchone()
        return int(row["restart_attempts"]) if row else 0

    def complete_lease_restart(self, instance_id: str, lease_token: str) -> bool:
        """Clear the interrupted-restart marker after Android is confirmed healthy."""
        with self._connect() as db:
            cur = db.execute("""
                UPDATE runtime_lease_recovery SET restart_pending=0
                WHERE instance_id=? AND lease_token=? AND EXISTS (
                    SELECT 1 FROM instance_profiles
                    WHERE instance_id=? AND lease_token=? AND state='running'
                )
            """, (instance_id, lease_token, instance_id, lease_token))
        return cur.rowcount == 1

    def set_lease_startup_time(self, instance_id: str, lease_token: str,
                               started_at: float) -> bool:
        with self._connect() as db:
            db.execute("""
                INSERT INTO runtime_lease_recovery(instance_id,lease_token,startup_started_at)
                SELECT instance_id,?,? FROM instance_profiles
                WHERE instance_id=? AND lease_token=? AND state='starting'
                ON CONFLICT(instance_id) DO UPDATE SET
                    lease_token=excluded.lease_token,
                    startup_started_at=CASE
                        WHEN runtime_lease_recovery.lease_token=excluded.lease_token
                        THEN COALESCE(runtime_lease_recovery.startup_started_at,excluded.startup_started_at)
                        ELSE excluded.startup_started_at END
            """, (lease_token, started_at, instance_id, lease_token))
            row=db.execute("SELECT lease_token FROM runtime_lease_recovery WHERE instance_id=?",
                           (instance_id,)).fetchone()
        return bool(row and row["lease_token"] == lease_token)

    def clear_lease_recovery(self, instance_id: str, lease_token: str) -> bool:
        with self._connect() as db:
            cur=db.execute("DELETE FROM runtime_lease_recovery WHERE instance_id=? AND lease_token=?",
                           (instance_id, lease_token))
        return cur.rowcount == 1

    def record_guest_health(self, instance_id: str, status: str,
                            detail: str | None = None) -> bool:
        """Persist a bounded, non-secret runtime health observation."""
        self._validate_id(instance_id, "instance_id")
        allowed = {"healthy", "unresponsive", "process_absent", "adb_unavailable", "adb_unresponsive", "android_not_booted", "unknown"}
        if status not in allowed:
            raise ValueError("unsupported guest health status")
        with self._connect() as db:
            cur = db.execute("""
                INSERT INTO runtime_guest_health(instance_id,status,detail,checked_at)
                SELECT instance_id,?,?,? FROM instance_profiles
                WHERE instance_id=?
                ON CONFLICT(instance_id) DO UPDATE SET
                    status=excluded.status, detail=excluded.detail,
                    checked_at=excluded.checked_at
            """, (status, (detail or "")[:240] or None, self.clock(), instance_id))
            return cur.rowcount == 1

    def renew_lease(self, instance_id: str, lease_token: str, host_id: str | None = None) -> bool:
        """Extend a live guest lease after an authenticated runtime heartbeat."""
        now = self.clock()
        with self._connect() as db:
            cur = db.execute("""
                UPDATE instance_profiles
                SET lease_expires=?, updated_at=?
                WHERE instance_id=? AND lease_token=?
                  AND state IN ('starting','running')
                  AND lease_expires >= ? AND (? IS NULL OR host_id=?)
            """, (now + self.lease_seconds, now, instance_id, lease_token, now, host_id, host_id))
            return cur.rowcount == 1

    def release(self, instance_id: str, lease_token: str, error: str | None = None,
                host_id: str | None = None) -> bool:
        """Release only the current lease; failed launches return to the queue."""
        state = "queued" if error else "stopped"
        now = self.clock()
        with self._connect() as db:
            if error:
                cur = db.execute("""
                    UPDATE instance_profiles
                    SET state='queued', host_id=NULL, lease_token=NULL, lease_expires=NULL,
                        updated_at=?, last_error=?,
                        failure_count=failure_count + 1,
                        retry_after=? + MIN(900, 30 * (1 << MIN(failure_count, 5)))
                    WHERE instance_id=? AND lease_token=?
                      AND state IN ('starting','running','stopping','orphaned')
                      AND (? IS NULL OR host_id=?)
                """, (now, error, now, instance_id, lease_token, host_id, host_id))
            else:
                cur = db.execute("""
                    UPDATE instance_profiles
                    SET state='stopped', host_id=NULL, lease_token=NULL, lease_expires=NULL,
                        updated_at=?, last_error=NULL, failure_count=0, retry_after=NULL
                    WHERE instance_id=? AND lease_token=?
                      AND state IN ('starting','running','stopping','orphaned')
                      AND (? IS NULL OR host_id=?)
                """, (now, instance_id, lease_token, host_id, host_id))
            if cur.rowcount == 1:
                db.execute(
                    "DELETE FROM runtime_lease_recovery WHERE instance_id=? AND lease_token=?",
                    (instance_id, lease_token),
                )
            return cur.rowcount == 1

    def reap_expired_leases(self) -> int:
        """Return expired assignments to the queue for safe retry."""
        now = self.clock()
        with self._connect() as db:
            starting = db.execute("""
                UPDATE instance_profiles
                SET state='queued', host_id=NULL, lease_token=NULL,
                    lease_expires=NULL, updated_at=?,
                    last_error='startup lease expired before acknowledgement',
                    failure_count=failure_count + 1,
                    retry_after=? + MIN(900, 30 * (1 << MIN(failure_count, 5)))
                WHERE state='starting'
                  AND lease_expires IS NOT NULL AND lease_expires < ?
            """, (now, now, now)).rowcount
            db.execute("""
                DELETE FROM runtime_lease_recovery
                WHERE instance_id IN (
                    SELECT instance_id FROM instance_profiles
                    WHERE state='queued' AND lease_token IS NULL
                )
            """)
            # A running guest with an expired lease is NOT automatically queued:
            # its old host may still have the emulator alive during a partition.
            # Keep its resources reserved until that host confirms it stopped.
            orphaned = db.execute("""
                UPDATE instance_profiles
                SET state='orphaned', updated_at=?,
                    last_error='running lease expired; awaiting host stop confirmation'
                WHERE state='running'
                  AND lease_expires IS NOT NULL AND lease_expires < ?
            """, (now, now)).rowcount
            return starting + orphaned

    def quarantine_lease(self, instance_id: str, lease_token: str,
                         host_id: str, reason: str) -> bool:
        """Keep an un-stoppable guest reserved until an operator confirms shutdown."""
        self._validate_id(instance_id, "instance_id")
        self._validate_id(host_id, "host_id")
        with self._connect() as db:
            cur = db.execute("""
                UPDATE instance_profiles
                SET state='orphaned', lease_expires=NULL, updated_at=?,
                    last_error=?
                WHERE instance_id=? AND lease_token=? AND host_id=?
                  AND state IN ('starting','running','stopping','orphaned')
            """, (self.clock(), reason[:300], instance_id, lease_token, host_id))
            return cur.rowcount == 1

    def recover_orphaned(self, instance_id: str, expected_host_id: str,
                         host_confirmed_stopped: bool = False) -> bool:
        """Requeue an orphan only after an operator confirms its old guest is stopped.

        This is an administrative recovery operation. It deliberately requires
        the expected former host ID to avoid clearing a newer assignment.
        """
        self._validate_id(instance_id, "instance_id")
        self._validate_id(expected_host_id, "expected_host_id")
        if not host_confirmed_stopped:
            raise ValueError("host stop confirmation is required")
        with self._connect() as db:
            cur = db.execute("""
                UPDATE instance_profiles
                SET state='queued', host_id=NULL, lease_token=NULL,
                    lease_expires=NULL, updated_at=?,
                    last_error='operator confirmed previous host stopped; requeued'
                WHERE instance_id=? AND state='orphaned' AND host_id=?
            """, (self.clock(), instance_id, expected_host_id))
            if cur.rowcount == 1:
                db.execute(
                    "DELETE FROM runtime_lease_recovery WHERE instance_id=?",
                    (instance_id,),
                )
            return cur.rowcount == 1

    def leases_for_host(self, host_id: str) -> list[dict[str, Any]]:
        """Return unexpired guest leases owned by one host for agent restart recovery.

        Lease tokens are returned only to the host-scoped runtime endpoint; callers
        must authenticate as that exact host before using this method.
        """
        self._validate_id(host_id, "host_id")
        now = self.clock()
        with self._connect() as db:
            rows = db.execute("""
                SELECT instance_id, platform, state, lease_token, lease_expires
                FROM instance_profiles
                WHERE host_id=? AND state IN ('starting','running')
                  AND lease_token IS NOT NULL AND lease_expires >= ?
                ORDER BY instance_id
            """, (host_id, now)).fetchall()
        return [{
            "instance_id": row["instance_id"],
            "platform": row["platform"],
            "state": row["state"],
            "lease_token": row["lease_token"],
            "lease_expires": row["lease_expires"],
        } for row in rows]

    def active_instances(self) -> list[dict[str, Any]]:
        """Return currently running, unexpired guests with their assigned host."""
        now = self.clock()
        with self._connect() as db:
            rows = db.execute("""
                SELECT p.instance_id, p.platform, p.host_id,
                       p.lease_expires, h.last_seen AS host_last_seen
                FROM instance_profiles p
                JOIN runtime_hosts h ON h.host_id=p.host_id
                WHERE p.state='running' AND p.lease_expires >= ?
                  AND h.enabled=1 AND h.last_seen >= ?
                ORDER BY p.host_id, p.instance_id
            """, (now, now - self.heartbeat_timeout)).fetchall()
        return [{
            "instance_id": row["instance_id"],
            "platform": row["platform"],
            "host_id": row["host_id"],
            "lease_expires_in_seconds": max(0, int(row["lease_expires"] - now)),
            "host_heartbeat_age_seconds": max(0, int(now - row["host_last_seen"])),
        } for row in rows]

    def estimate_capacity(self, platform: str, cpu_slots: int = 1,
                          memory_mb: int = 1024, storage_mb: int = 0) -> dict[str, Any]:
        """Estimate additional guest slots from current healthy-host headroom.

        This is a planning estimate, not a benchmark or guarantee of emulator
        performance. Requirements are explicit so callers can model different
        guest profiles without assuming a universal Android resource footprint.
        """
        self._validate_id(platform, "platform")
        if cpu_slots < 1 or memory_mb < 1 or storage_mb < 0:
            raise ValueError("guest resource requirements are invalid")
        snapshot = self.snapshot()
        hosts = []
        for host in snapshot["hosts"]:
            if host["platform"] != platform or host["health"] != "online":
                continue
            by_cpu = host["cpu_available"] // cpu_slots
            by_memory = host["memory_available_mb"] // memory_mb
            by_storage = (host["storage_available_mb"] // storage_mb
                          if storage_mb else host["instance_slots_available"])
            additional = max(0, min(host["instance_slots_available"],
                                    by_cpu, by_memory, by_storage))
            hosts.append({
                "host_id": host["host_id"],
                "additional_guest_estimate": additional,
                "cpu_limited_slots": by_cpu,
                "memory_limited_slots": by_memory,
                "storage_limited_slots": by_storage,
                "instance_slots_available": host["instance_slots_available"],
            })
        host_total = sum(item["additional_guest_estimate"] for item in hosts)
        global_remaining = snapshot["available_active_slots"]
        return {
            "platform": platform,
            "guest_requirements": {
                "cpu_slots": cpu_slots, "memory_mb": memory_mb,
                "storage_mb": storage_mb,
            },
            "healthy_matching_hosts": len(hosts),
            "host_capacity_estimate": host_total,
            "global_active_slots_available": global_remaining,
            "additional_guests_schedulable_estimate": min(host_total, global_remaining),
            "is_estimate_only": True,
        }

    def profile_status(self, instance_id: str, workspace_id: str) -> dict[str, Any] | None:
        """Return a workspace-scoped runtime profile summary for an assigned instance."""
        self._validate_id(instance_id, "instance_id")
        self._validate_id(workspace_id, "workspace_id")
        with self._connect() as db:
            row = db.execute("""
                SELECT p.instance_id, p.platform, p.state, p.host_id, p.updated_at,
                       p.last_error, p.failure_count, p.retry_after, p.paused,
                       h.last_seen AS host_last_seen, h.enabled AS host_enabled,
                       COALESCE(r.readiness_status, 'unknown') AS host_readiness
                FROM instance_profiles p
                LEFT JOIN runtime_hosts h ON h.host_id=p.host_id
                LEFT JOIN runtime_host_readiness r ON r.host_id=p.host_id
                WHERE p.instance_id=? AND p.workspace_id=?
            """, (instance_id, workspace_id)).fetchone()
            if row is None:
                return None
            result = dict(row)
            if result["host_last_seen"] is None:
                result["host_health"] = "unknown"
            else:
                result["host_health"] = (
                    "online" if result["host_enabled"]
                    and max(0, self.clock() - float(result["host_last_seen"])) <= self.heartbeat_timeout
                    else "offline"
                )
            result.pop("host_last_seen", None)
            result.pop("host_enabled", None)
            return result

    def snapshot(self) -> dict[str, Any]:
        with self._connect() as db:
            counts = {
                row["state"]: row["amount"]
                for row in db.execute(
                    "SELECT state, COUNT(*) amount FROM instance_profiles GROUP BY state"
                )
            }
            hosts = db.execute("""
                SELECT h.host_id, h.platform, h.cpu_slots, h.memory_mb, h.storage_mb,
                       h.max_instances, h.last_seen, h.enabled,
                       COALESCE(r.readiness_status, 'unknown') readiness_status,
                       COALESCE(r.blockers_json, '[]') readiness_blockers_json,
                       r.updated_at readiness_updated_at
                FROM runtime_hosts h LEFT JOIN runtime_host_readiness r ON r.host_id=h.host_id
                ORDER BY h.host_id
            """).fetchall()
            host_items = []
            current = self.clock()
            for row in hosts:
                item = dict(row)
                import json
                try:
                    item["readiness_blockers"] = json.loads(item.pop("readiness_blockers_json"))
                except (TypeError, ValueError):
                    item["readiness_blockers"] = ["Stored readiness report is invalid."]
                usage = db.execute("""
                    SELECT COALESCE(SUM(cpu_slots),0) cpu_used,
                           COALESCE(SUM(memory_mb),0) memory_used,
                           COALESCE(SUM(storage_mb),0) storage_used,
                           COUNT(*) instances_used
                    FROM instance_profiles
                    WHERE host_id=? AND state IN (?, ?, ?, ?)
                """, (item["host_id"], *ACTIVE_STATES)).fetchone()
                item.update(dict(usage))
                item["cpu_available"] = max(0, item["cpu_slots"] - item["cpu_used"])
                item["memory_available_mb"] = max(0, item["memory_mb"] - item["memory_used"])
                item["storage_available_mb"] = max(0, item["storage_mb"] - item["storage_used"])
                item["instance_slots_available"] = max(0, item["max_instances"] - item["instances_used"])
                age = max(0, current - item["last_seen"])
                item["heartbeat_age_seconds"] = int(age)
                item["health"] = (
                    "online" if item["enabled"] and age <= self.heartbeat_timeout
                    else "offline"
                )
                host_items.append(item)
            orphaned_profiles = []
            for row in db.execute("""
                SELECT p.instance_id, p.host_id, p.platform, p.updated_at, p.last_error,
                       h.last_seen AS former_host_last_seen, h.enabled AS former_host_enabled
                FROM instance_profiles p
                LEFT JOIN runtime_hosts h ON h.host_id=p.host_id
                WHERE p.state='orphaned'
                ORDER BY p.updated_at, p.instance_id
            """).fetchall():
                orphan = dict(row)
                host_seen = orphan.pop("former_host_last_seen")
                host_enabled = orphan.pop("former_host_enabled")
                orphan["quarantine_age_seconds"] = max(
                    0, int(current - float(orphan["updated_at"]))
                )
                if host_seen is None:
                    orphan["former_host_health"] = "unknown"
                    orphan["former_host_heartbeat_age_seconds"] = None
                else:
                    host_age = max(0, int(current - float(host_seen)))
                    orphan["former_host_heartbeat_age_seconds"] = host_age
                    orphan["former_host_health"] = (
                        "online" if host_enabled and host_age <= self.heartbeat_timeout
                        else "offline"
                    )
                orphaned_profiles.append(orphan)
            guest_statuses = []
            for row in db.execute("""
                SELECT p.instance_id, p.platform, p.state, p.host_id, p.updated_at,
                       p.lease_expires, p.last_error, p.failure_count, p.retry_after, p.paused,
                       COALESCE(g.status, 'unknown') runtime_health,
                       g.detail runtime_health_detail, g.checked_at runtime_health_checked_at
                FROM instance_profiles p
                LEFT JOIN runtime_guest_health g ON g.instance_id=p.instance_id
                ORDER BY p.state, p.host_id, p.instance_id
            """).fetchall():
                guest = dict(row)
                guest["state_age_seconds"] = max(
                    0, int(current - float(guest["updated_at"]))
                )
                guest["paused"] = bool(guest.get("paused", 0))
                guest["retry_seconds_remaining"] = (
                    max(0, int(float(guest["retry_after"]) - current))
                    if guest.get("retry_after") is not None else 0
                )
                checked_at = guest.get("runtime_health_checked_at")
                guest["runtime_health_age_seconds"] = (
                    max(0, int(current - float(checked_at))) if checked_at is not None else None
                )
                expiry = guest.pop("lease_expires")
                guest["lease_seconds_remaining"] = (
                    max(0, int(float(expiry) - current)) if expiry is not None else None
                )
                # Present an operator-friendly lifecycle without confusing a
                # queued profile with a booted Android guest.
                if guest["state"] == "queued":
                    guest["runtime_phase"] = (
                        "retry_wait" if guest["retry_seconds_remaining"] > 0 else "queued"
                    )
                elif guest["state"] == "starting":
                    guest["runtime_phase"] = (
                        "booting" if guest["runtime_health"] == "android_not_booted"
                        else "launching"
                    )
                elif guest["state"] == "running":
                    if guest["runtime_health"] == "healthy" and (
                        guest["runtime_health_age_seconds"] is not None
                        and guest["runtime_health_age_seconds"] <= 90
                    ):
                        guest["runtime_phase"] = "healthy"
                    elif guest["runtime_health_age_seconds"] is not None and (
                        guest["runtime_health_age_seconds"] > 90
                    ):
                        guest["runtime_phase"] = "health_stale"
                    elif guest["runtime_health"] == "unknown":
                        guest["runtime_phase"] = "health_check_pending"
                    else:
                        guest["runtime_phase"] = "unhealthy"
                elif guest["state"] == "orphaned":
                    guest["runtime_phase"] = "quarantined"
                else:
                    guest["runtime_phase"] = guest["state"]
                guest_statuses.append(guest)
            phase_counts = {}
            for guest in guest_statuses:
                phase = guest["runtime_phase"]
                phase_counts[phase] = phase_counts.get(phase, 0) + 1
            health_stale_after_seconds = 90
            health_counts = {"healthy": 0, "unhealthy": 0, "unchecked": 0, "stale": 0}
            unhealthy_states = {
                "unresponsive", "process_absent", "adb_unavailable",
                "adb_unresponsive", "android_not_booted",
            }
            for guest in guest_statuses:
                health_state = guest["runtime_health"]
                health_age = guest["runtime_health_age_seconds"]
                if health_state == "unknown" or health_age is None:
                    health_counts["unchecked"] += 1
                elif health_age > health_stale_after_seconds:
                    health_counts["stale"] += 1
                elif health_state == "healthy":
                    health_counts["healthy"] += 1
                elif health_state in unhealthy_states:
                    health_counts["unhealthy"] += 1
                else:
                    health_counts["unchecked"] += 1
            total = sum(counts.values())
            active = sum(counts.get(state, 0) for state in ACTIVE_STATES)
            return {
                "active_limit": self.active_limit,
                "total_capacity_limit": self.total_capacity_limit,
                "available_profile_slots": (max(0, self.total_capacity_limit - total) if self.total_capacity_limit is not None else None),
                "total_profiles": total,
                "active_profiles": active,
                "queued_profiles": counts.get("queued", 0),
                "paused_profiles": db.execute(
                    "SELECT COUNT(*) FROM instance_profiles WHERE state='queued' AND paused=1"
                ).fetchone()[0],
                "cooldown_profiles": db.execute(
                    "SELECT COUNT(*) FROM instance_profiles WHERE state='queued' "
                    "AND paused=0 AND retry_after IS NOT NULL AND retry_after > ?",
                    (current,),
                ).fetchone()[0],
                "orphaned_profiles": counts.get("orphaned", 0),
                "orphaned_instances": orphaned_profiles,
                "guest_statuses": guest_statuses,
                "runtime_phase_summary": phase_counts,
                "guest_health_summary": {
                    "total": len(guest_statuses),
                    "stale_after_seconds": health_stale_after_seconds,
                    "counts": health_counts,
                },
                "available_active_slots": max(0, self.active_limit - active),
                "states": counts,
                "hosts": host_items,
                "online_hosts": sum(1 for item in host_items if item["health"] == "online"),
                "offline_hosts": sum(1 for item in host_items if item["health"] == "offline"),
            }
