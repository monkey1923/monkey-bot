"""Multi-nest task queue with inventory preflight before dispatch.

The queue stores desired work and ranks it; it does not operate the game.
A task is dispatchable only when its nest has a current caller-supplied
verified inventory observation and the preflight succeeds.
"""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from .inventory_observation import InventoryObservation
from .inventory_task_planner import TaskPreflight, TaskRequirements, plan_task_preflight


@dataclass(frozen=True)
class QueuedNestTask:
    task_id: str
    instance_id: str
    task_type: str
    priority: int
    requirements: TaskRequirements
    created_at: float


@dataclass(frozen=True)
class DispatchCandidate:
    task: QueuedNestTask
    preflight: TaskPreflight


class NestTaskQueue:
    """SQLite-backed, multi-nest priority queue with fail-closed preflight."""

    def __init__(self, database: str | Path, clock=time.time) -> None:
        self.database = str(database)
        self.clock = clock
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS nest_tasks (
                    task_id TEXT PRIMARY KEY,
                    instance_id TEXT NOT NULL,
                    task_type TEXT NOT NULL,
                    priority INTEGER NOT NULL,
                    resource_deficits TEXT NOT NULL,
                    enabled_item_labels TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'queued'
                        CHECK(state IN ('queued','dispatched','completed','blocked','cancelled')),
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    resolution_note TEXT,
                    review_required INTEGER NOT NULL DEFAULT 0
                )
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(nest_tasks)")}
            if "resolution_note" not in columns:
                db.execute("ALTER TABLE nest_tasks ADD COLUMN resolution_note TEXT")
            if "review_required" not in columns:
                db.execute("ALTER TABLE nest_tasks ADD COLUMN review_required INTEGER NOT NULL DEFAULT 0")
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_nest_tasks_queue
                ON nest_tasks(state, priority DESC, created_at, task_id)
            """)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=15000")
        return db

    def enqueue(
        self, task_id: str, instance_id: str, task_type: str, priority: int,
        requirements: TaskRequirements,
    ) -> None:
        if not task_id.strip() or not instance_id.strip() or not task_type.strip():
            raise ValueError("task_id, instance_id, and task_type are required")
        if requirements.task_id != task_id:
            raise ValueError("requirements task_id must match queued task_id")
        if isinstance(priority, bool) or not isinstance(priority, int):
            raise ValueError("priority must be an integer")
        now = self.clock()
        with self._connect() as db:
            db.execute("""
                INSERT INTO nest_tasks
                (task_id, instance_id, task_type, priority, resource_deficits,
                 enabled_item_labels, state, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?)
            """, (
                task_id, instance_id, task_type, priority,
                json.dumps(requirements.resource_deficits, sort_keys=True),
                json.dumps(list(requirements.enabled_item_labels)),
                now, now,
            ))

    @staticmethod
    def _decode(row: sqlite3.Row) -> QueuedNestTask:
        requirements = TaskRequirements(
            task_id=row["task_id"],
            resource_deficits=json.loads(row["resource_deficits"]),
            enabled_item_labels=tuple(json.loads(row["enabled_item_labels"])),
        )
        return QueuedNestTask(
            task_id=row["task_id"], instance_id=row["instance_id"],
            task_type=row["task_type"], priority=row["priority"],
            requirements=requirements, created_at=row["created_at"],
        )

    def candidates(
        self, observations: Mapping[str, InventoryObservation], limit: int = 10,
    ) -> tuple[DispatchCandidate, ...]:
        """Return at most one ready task per nest in priority order.

        A nest already running or awaiting review is excluded. Within each
        eligible nest, the highest-priority task whose inventory preflight
        succeeds is selected. This prevents one nest's backlog from filling
        a dispatch batch while other nests wait.
        """
        if limit < 1:
            return ()
        with self._connect() as db:
            rows = db.execute("""
                SELECT * FROM nest_tasks AS queued
                WHERE queued.state='queued'
                  AND NOT EXISTS (
                      SELECT 1 FROM nest_tasks AS active
                      WHERE active.instance_id = queued.instance_id
                        AND active.state = 'dispatched'
                  )
                ORDER BY queued.priority DESC, queued.created_at, queued.task_id
            """).fetchall()
        ready: list[DispatchCandidate] = []
        selected_nests: set[str] = set()
        for row in rows:
            task = self._decode(row)
            if task.instance_id in selected_nests:
                continue
            observation = observations.get(task.instance_id)
            if observation is None or observation.instance_id != task.instance_id:
                continue
            preflight = plan_task_preflight(observation, task.requirements)
            if preflight.ready:
                ready.append(DispatchCandidate(task, preflight))
                selected_nests.add(task.instance_id)
                if len(ready) >= limit:
                    break
        return tuple(ready)

    def mark_dispatched(self, task_id: str) -> bool:
        with self._connect() as db:
            cur = db.execute("""
                UPDATE nest_tasks SET state='dispatched', updated_at=?
                WHERE task_id=? AND state='queued'
                  AND NOT EXISTS (
                      SELECT 1 FROM nest_tasks AS active
                      WHERE active.instance_id = nest_tasks.instance_id
                        AND active.state = 'dispatched'
                  )
            """, (self.clock(), task_id))
            return cur.rowcount == 1

    def mark_completed(self, task_id: str) -> bool:
        with self._connect() as db:
            cur = db.execute("""
                UPDATE nest_tasks SET state='completed', updated_at=?
                WHERE task_id=? AND state='dispatched'
            """, (self.clock(), task_id))
            return cur.rowcount == 1

    def cancel(self, task_id: str) -> bool:
        with self._connect() as db:
            cur = db.execute("""
                UPDATE nest_tasks SET state='cancelled', updated_at=?
                WHERE task_id=? AND state IN ('queued','blocked')
            """, (self.clock(), task_id))
            return cur.rowcount == 1

    def recover_interrupted_dispatches(self) -> int:
        """At exclusive worker startup, flag unresolved dispatches for review.

        Never call while another worker may be executing these tasks.
        """
        with self._connect() as db:
            result = db.execute(
                "UPDATE nest_tasks SET review_required=1, updated_at=? "
                "WHERE state='dispatched' AND review_required=0",
                (self.clock(),),
            )
            return result.rowcount

    def mark_needs_review(self, task_id: str) -> bool:
        """Flag an uncertain dispatched action for explicit operator review."""
        with self._connect() as db:
            cur = db.execute("""
                UPDATE nest_tasks SET review_required=1, updated_at=?
                WHERE task_id=? AND state='dispatched' AND review_required=0
            """, (self.clock(), task_id))
            return cur.rowcount == 1

    def resolve_for_review(
        self, task_id: str, outcome: str, operator_note: str,
    ) -> bool:
        """Unlock a dispatched nest only after an explicit human resolution."""
        targets = {
            "verified_complete": "completed",
            "confirmed_not_executed": "cancelled",
        }
        target = targets.get(outcome)
        if target is None:
            raise ValueError("outcome must be verified_complete or confirmed_not_executed")
        note = operator_note.strip()
        if len(note) < 8:
            raise ValueError("operator_note must explain the verification (at least 8 characters)")
        with self._connect() as db:
            cur = db.execute("""
                UPDATE nest_tasks
                SET state=?, updated_at=?, resolution_note=?
                WHERE task_id=? AND state='dispatched' AND review_required=1
            """, (target, self.clock(), note[:500], task_id))
            return cur.rowcount == 1

    def list_tasks(
        self, state: str | None = None, limit: int = 100,
    ) -> tuple[dict[str, object], ...]:
        """Return bounded task status rows for an operator-facing queue view."""
        allowed = {"queued", "dispatched", "needs_review", "completed", "blocked", "cancelled"}
        if state is not None and state not in allowed:
            raise ValueError("unsupported task state")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        with self._connect() as db:
            if state is None:
                rows = db.execute("""
                    SELECT task_id, instance_id, task_type, priority, state,
                           review_required, created_at, updated_at, resolution_note
                    FROM nest_tasks
                    ORDER BY CASE state
                        WHEN 'dispatched' THEN 0 WHEN 'queued' THEN 1
                        WHEN 'blocked' THEN 2 WHEN 'completed' THEN 3
                        ELSE 4 END, priority DESC, created_at, task_id
                    LIMIT ?
                """, (limit,)).fetchall()
            elif state == "needs_review":
                rows = db.execute("""
                    SELECT task_id, instance_id, task_type, priority, state,
                           review_required, created_at, updated_at, resolution_note
                    FROM nest_tasks
                    WHERE state='dispatched' AND review_required=1
                    ORDER BY priority DESC, created_at, task_id LIMIT ?
                """, (limit,)).fetchall()
            else:
                rows = db.execute("""
                    SELECT task_id, instance_id, task_type, priority, state,
                           review_required, created_at, updated_at, resolution_note
                    FROM nest_tasks WHERE state=?
                    ORDER BY priority DESC, created_at, task_id LIMIT ?
                """, (state, limit)).fetchall()
        return tuple({**dict(row), 'status': ('needs_review' if row['review_required'] else row['state'])} for row in rows)

    def snapshot(self) -> dict[str, int]:
        with self._connect() as db:
            counts = {row["state"]: row["amount"] for row in db.execute(
                "SELECT state, COUNT(*) amount FROM nest_tasks GROUP BY state"
            )}
        result = {state: counts.get(state, 0) for state in
                  ("queued", "dispatched", "completed", "blocked", "cancelled")}
        with self._connect() as db:
            result["needs_review"] = db.execute(
                "SELECT COUNT(*) FROM nest_tasks WHERE state='dispatched' AND review_required=1"
            ).fetchone()[0]
        result["active_dispatched"] = result["dispatched"] - result["needs_review"]
        return result
