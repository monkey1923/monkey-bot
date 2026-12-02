"""Bounded rotation worker orchestration.

This worker starts only already-provisioned Android environments. It never
creates cloud resources, stores game credentials, or guesses screen layouts.
Concrete task handlers must be injected after they have been implemented and
tested against a compatible game client.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Thread
from typing import Any

from .database import connect
from .provider_service import ProviderLifecycleService
from .providers import ProviderError, ProviderRegistry

MAX_CONCURRENCY = 160
DEFAULT_CONCURRENCY = 160
LEASE_MINUTES = 15
RUNTIME_FRESHNESS_SECONDS = 300
MAX_TASK_ATTEMPTS = 5
RETRY_BASE_SECONDS = 15 * 60
RETRY_MAX_SECONDS = 6 * 60 * 60

TaskHandler = Callable[[Mapping[str, Any], Any, str], Mapping[str, Any] | None]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.isoformat()


class _NeedsOperatorReview(Exception):
    """Internal signal for a handler that safely declined to act."""

    def __init__(self, reason: str, observation: Mapping[str, Any] | None = None):
        super().__init__(reason)
        self.observation = observation


class RotationWorker:
    """One bounded worker tick; safe to invoke repeatedly from a scheduler."""

    def __init__(
        self,
        registry: ProviderRegistry,
        handlers: Mapping[str, TaskHandler] | None = None,
        *,
        db_path: str | Path | None = None,
        max_concurrent: int = DEFAULT_CONCURRENCY,
        runtime_freshness_seconds: int = RUNTIME_FRESHNESS_SECONDS,
        lease_renew_interval_seconds: float = 60,
        stop_after_task: bool = True,
    ) -> None:
        if not 1 <= max_concurrent <= MAX_CONCURRENCY:
            raise ValueError("max_concurrent must be between 1 and 160")
        if runtime_freshness_seconds < 30:
            raise ValueError("runtime freshness must be at least 30 seconds")
        if lease_renew_interval_seconds <= 0 or lease_renew_interval_seconds >= LEASE_MINUTES * 60:
            raise ValueError("lease renewal interval must be positive and shorter than the lease")
        self.registry = registry
        self.handlers = dict(handlers or {})
        invalid = set(self.handlers) - {"daily", "upgrade", "rally"}
        if invalid:
            raise ValueError(f"Unsupported task handlers: {sorted(invalid)}")
        self.db_path = db_path
        self.max_concurrent = max_concurrent
        self.runtime_freshness_seconds = runtime_freshness_seconds
        self.lease_renew_interval_seconds = lease_renew_interval_seconds
        self.stop_after_task = stop_after_task
        self.lifecycle = ProviderLifecycleService(registry, db_path=db_path)
        self.cleanup_failures: list[str] = []

    def run_once(self) -> dict[str, Any]:
        """Start due environments, then execute only fresh, verified, ready work."""
        self.cleanup_failures = []
        started = self.start_due_environments()
        completed, failed = self.execute_ready_tasks()
        return {
            "started": started,
            "completed": completed,
            "failed": failed,
            "cleanup_failed": list(self.cleanup_failures),
            "max_concurrent": self.max_concurrent,
            "stop_after_task": self.stop_after_task,
            "handlers_enabled": sorted(self.handlers),
        }

    def start_due_environments(self) -> list[str]:
        """Wake offline persistent instances with due work, within the cap."""
        if not self.handlers:
            return []
        self._reconcile_stale_online_instances()
        current_dt = _now()
        current = _iso(current_dt)
        freshness_cutoff = _iso(
            current_dt - timedelta(seconds=self.runtime_freshness_seconds)
        )
        task_types = sorted(self.handlers)
        placeholders = ",".join("?" for _ in task_types)
        with connect(self.db_path) as db:
            online = db.execute(
                """SELECT COUNT(*) FROM android_instances
                   WHERE status='online' AND runtime_verified_at IS NOT NULL
                     AND runtime_seen_at>=?""",
                (freshness_cutoff,),
            ).fetchone()[0]
            # Provider state "running" is not proof that Android has checked in.
            # It still occupies a worker slot while the emulator boots; otherwise
            # repeated ticks could start more than the configured concurrency cap.
            starting = db.execute(
                """SELECT COUNT(*) FROM provider_resources p
                   JOIN android_instances i ON i.id=p.instance_id
                   WHERE p.provider_state IN ('running','starting','booting')
                     AND p.simulated=0
                     AND NOT (
                       i.status='online' AND i.runtime_verified_at IS NOT NULL
                       AND i.runtime_seen_at>=?
                     )""",
                (freshness_cutoff,),
            ).fetchone()[0]
            slots = max(0, self.max_concurrent - online - starting)
            if not slots:
                return []
            rows = db.execute(
                f"""SELECT DISTINCT i.id
                    FROM rotation_queue q
                    JOIN accounts a ON a.id=q.account_id
                    JOIN android_instances i ON i.id=q.instance_id
                    JOIN provider_resources p ON p.instance_id=i.id
                    JOIN assignments x ON x.account_id=q.account_id
                      AND x.instance_id=q.instance_id AND x.released_at IS NULL
                    WHERE q.status='queued' AND q.due_at<=? AND a.status='active'
                      AND q.task_type IN ({placeholders})
                      AND i.status='offline' AND p.simulated=0
                      AND p.provider_state NOT IN ('running','starting','booting','error','dead','removing')
                    ORDER BY q.priority DESC,q.due_at,q.created_at LIMIT ?""",
                (current, *task_types, slots),
            ).fetchall()
        # Provider start calls are independent; issue them concurrently so a
        # large configured pool is not serialized behind one slow boot request.
        with ThreadPoolExecutor(
            max_workers=min(self.max_concurrent, len(rows) or 1),
            thread_name_prefix="monkey-bot-start",
        ) as executor:
            outcomes = list(executor.map(self._start_environment, rows))
        return [instance_id for instance_id in outcomes if instance_id is not None]

    def _start_environment(self, row: Any) -> str | None:
        try:
            self.lifecycle.start(row["id"])
            return row["id"]
        except ProviderError:
            # Leave the queue item queued. Reconciliation can repair the
            # environment without losing its scheduled task.
            return None

    def _reconcile_stale_online_instances(self) -> None:
        """Inspect only stale online records before deciding which hosts to wake.

        A cached 'online' flag must not permanently hide a stopped provider
        resource. Provider state alone never verifies Android; a fresh runtime
        heartbeat is still required before task dispatch.
        """
        cutoff = _iso(_now() - timedelta(seconds=self.runtime_freshness_seconds))
        with connect(self.db_path) as db:
            rows = db.execute(
                """SELECT i.id,i.runtime_seen_at,p.provider_name,p.external_id
                   FROM android_instances i
                   JOIN provider_resources p ON p.instance_id=i.id
                   WHERE i.status='online'
                     AND (i.runtime_seen_at IS NULL OR i.runtime_seen_at<?)
                     AND p.simulated=0""",
                (cutoff,),
            ).fetchall()
        for row in rows:
            try:
                provider = self.registry.get(row["provider_name"])
                actual = provider.get_instance(row["external_id"])
            except Exception:
                # An unavailable provider is not evidence that the resource
                # stopped. Preserve its state and let a later tick retry.
                continue
            state = actual.state.strip().lower()
            timestamp = _iso(_now())
            with connect(self.db_path) as db:
                db.execute(
                    """UPDATE provider_resources
                       SET provider_state=?,endpoint=?,updated_at=?
                       WHERE instance_id=?""",
                    (actual.state, actual.endpoint, timestamp, row["id"]),
                )
                # Conditional heartbeat check avoids overwriting a fresh
                # check-in that arrived while the provider was being queried.
                db.execute(
                    """UPDATE android_instances SET status=?,runtime_seen_at=NULL,
                       updated_at=? WHERE id=? AND status='online'
                       AND (runtime_seen_at IS NULL OR runtime_seen_at<?)""",
                    (
                        "error" if state in {"error", "dead", "failed"} else "offline",
                        timestamp, row["id"], cutoff,
                    ),
                )

    def execute_ready_tasks(self) -> tuple[list[str], list[str]]:
        """Lease and dispatch only task types with an installed handler."""
        if not self.handlers:
            return [], []
        current_dt = _now()
        current = _iso(current_dt)
        freshness_cutoff = _iso(
            current_dt - timedelta(seconds=self.runtime_freshness_seconds)
        )
        lease_expires = _iso(current_dt + timedelta(minutes=LEASE_MINUTES))
        with connect(self.db_path) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                """UPDATE rotation_queue SET status='queued',reserved_at=NULL,
                   lease_expires_at=NULL,updated_at=?
                   WHERE status='reserved'
                     AND (lease_expires_at IS NULL OR lease_expires_at<=?)""",
                (current, current),
            )
            active = db.execute(
                "SELECT COUNT(DISTINCT instance_id) FROM rotation_queue WHERE status='reserved'"
            ).fetchone()[0]
            online = db.execute(
                """SELECT COUNT(*) FROM android_instances
                   WHERE status='online' AND runtime_verified_at IS NOT NULL
                     AND runtime_seen_at>=?""",
                (freshness_cutoff,),
            ).fetchone()[0]
            slots = min(
                max(0, self.max_concurrent - active),
                max(0, online - active),
            )
            task_types = sorted(self.handlers)
            reserved_ids: list[str] = []
            if slots and task_types:
                placeholders = ",".join("?" for _ in task_types)
                rows = db.execute(
                    f"""SELECT id FROM (
                            SELECT q.id,q.priority,q.due_at,q.created_at,
                                   ROW_NUMBER() OVER (
                                       PARTITION BY q.instance_id
                                       ORDER BY q.priority DESC,q.due_at,q.created_at
                                   ) AS instance_rank
                            FROM rotation_queue q
                            JOIN accounts a ON a.id=q.account_id
                            JOIN android_instances i ON i.id=q.instance_id
                            JOIN provider_resources p ON p.instance_id=i.id
                            JOIN assignments x ON x.account_id=q.account_id
                              AND x.instance_id=q.instance_id AND x.released_at IS NULL
                            WHERE q.status='queued' AND q.due_at<=? AND a.status='active'
                              AND i.status='online' AND i.runtime_verified_at IS NOT NULL
                              AND i.runtime_seen_at>=? AND p.simulated=0
                              AND p.provider_state='running'
                              AND q.task_type IN ({placeholders})
                              AND NOT EXISTS (
                                  SELECT 1 FROM rotation_queue held
                                  WHERE held.instance_id=q.instance_id
                                    AND held.status='reserved'
                              )
                        ) candidates
                        WHERE instance_rank=1
                        ORDER BY priority DESC,due_at,created_at LIMIT ?""",
                    (current, freshness_cutoff, *task_types, slots),
                ).fetchall()
                reserved_ids = [row["id"] for row in rows]
                if reserved_ids:
                    marks = ",".join("?" for _ in reserved_ids)
                    db.execute(
                        f"""UPDATE rotation_queue SET status='reserved',
                            reserved_at=?,lease_expires_at=?,updated_at=?
                            WHERE id IN ({marks}) AND status='queued'""",
                        (current, lease_expires, current, *reserved_ids),
                    )
            reserved = []
            if reserved_ids:
                marks = ",".join("?" for _ in reserved_ids)
                reserved = db.execute(
                    f"""SELECT q.*,p.provider_name,p.external_id,
                               a.daily_enabled,a.nest_goal_enabled,a.nest_target,
                               a.queen_level,a.queen_target
                        FROM rotation_queue q
                        JOIN provider_resources p ON p.instance_id=q.instance_id
                        JOIN accounts a ON a.id=q.account_id
                        WHERE q.id IN ({marks}) AND q.status='reserved'""",
                    reserved_ids,
                ).fetchall()
        # Execute independent Android sessions concurrently. Reserving a
        # batch and then processing it serially would not meet the active
        # session capacity this worker is configured to support.
        with ThreadPoolExecutor(
            max_workers=min(self.max_concurrent, len(reserved) or 1),
            thread_name_prefix="monkey-bot-session",
        ) as executor:
            outcomes = list(executor.map(self._execute_reserved_task, reserved))
        completed = [item_id for item_id, state in outcomes if state == "completed"]
        # Operator-review pauses are surfaced in the non-completed list so
        # callers do not mistake a safely blocked task for successful work.
        failed = [item_id for item_id, state in outcomes if state in {"failed", "needs_review"}]
        return completed, failed

    def _execute_reserved_task(self, row: Any) -> tuple[str, str]:
        task = dict(row)
        handler = self.handlers.get(task["task_type"])
        if handler is None:
            self._release(task["id"], "queued", task["reserved_at"])
            return task["id"], "skipped"
        heartbeat_stop, heartbeat_thread = self._start_lease_heartbeat(
            task["id"], task["reserved_at"]
        )
        try:
            provider = self.registry.get(task["provider_name"])
            # Re-verify the provider resource immediately before dispatch.
            # A fresh cached heartbeat must not authorize work on an emulator
            # that stopped after the queue batch was reserved.
            actual = provider.get_instance(task["external_id"])
            if actual.state.strip().lower() != "running":
                raise ProviderError("Provider confirms Android environment is not running")
            cutoff = _iso(_now() - timedelta(seconds=self.runtime_freshness_seconds))
            with connect(self.db_path) as db:
                runtime = db.execute(
                    """SELECT status,runtime_seen_at,runtime_verified_at
                       FROM android_instances WHERE id=?""",
                    (task["instance_id"],),
                ).fetchone()
            if (
                runtime is None
                or runtime["status"] != "online"
                or not runtime["runtime_verified_at"]
                or not runtime["runtime_seen_at"]
                or runtime["runtime_seen_at"] < cutoff
            ):
                raise ProviderError("Android runtime heartbeat expired before task dispatch")
            outcome = handler(task, provider, task["external_id"])
            if isinstance(outcome, Mapping):
                outcome_status = str(outcome.get("status", "completed")).strip().lower()
                outcome_reason = str(outcome.get("reason", "Handler requested operator review"))[:500]
                if outcome_status == "needs_review":
                    observation = outcome.get("observation")
                    raise _NeedsOperatorReview(
                        outcome_reason,
                        observation if isinstance(observation, Mapping) else None,
                    )
                if outcome_status == "retry":
                    raise RuntimeError(outcome_reason)
                if outcome_status != "completed":
                    raise ValueError(f"Unsupported handler outcome status: {outcome_status}")
        except _NeedsOperatorReview as exc:
            try:
                self.lifecycle.stop(task["instance_id"])
            except Exception:
                self.cleanup_failures.append(task["instance_id"])
            self._pause_for_review(
                task["id"], task["instance_id"], task["reserved_at"],
                str(exc), exc.observation,
            )
            heartbeat_stop.set()
            heartbeat_thread.join(timeout=self.lease_renew_interval_seconds + 1)
            return task["id"], "needs_review"
        except Exception as exc:
            try:
                self.lifecycle.stop(task["instance_id"])
            except Exception:
                self.cleanup_failures.append(task["instance_id"])
            self._record_failure(task["id"], task["reserved_at"], exc)
            heartbeat_stop.set()
            heartbeat_thread.join(timeout=self.lease_renew_interval_seconds + 1)
            return task["id"], "failed"

        # Keep the verified Android session online by default in production.
        # Operators can opt into stop-after-task for aggressive resource
        # reclamation; failed handlers are always stopped above.
        if self.stop_after_task:
            try:
                self.lifecycle.stop(task["instance_id"])
            except Exception:
                self.cleanup_failures.append(task["instance_id"])
        self._release(task["id"], "completed", task["reserved_at"])
        heartbeat_stop.set()
        heartbeat_thread.join(timeout=self.lease_renew_interval_seconds + 1)
        return task["id"], "completed"

    def _start_lease_heartbeat(self, item_id: str, reserved_at: str) -> tuple[Event, Thread]:
        """Extend a task lease while its handler is still executing."""
        stopped = Event()
        def renew() -> None:
            while not stopped.wait(self.lease_renew_interval_seconds):
                now = _now()
                expires = _iso(now + timedelta(minutes=LEASE_MINUTES))
                try:
                    with connect(self.db_path) as db:
                        db.execute(
                            "UPDATE rotation_queue SET lease_expires_at=?,updated_at=? WHERE id=? AND status='reserved' AND reserved_at=?",
                            (expires, _iso(now), item_id, reserved_at),
                        )
                except Exception:
                    # If the database is temporarily unavailable, the existing
                    # lease remains the fallback and the worker keeps running.
                    continue
        thread = Thread(target=renew, name=f"monkey-bot-lease-{item_id}", daemon=True)
        thread.start()
        return stopped, thread
    def _pause_for_review(
        self,
        item_id: str,
        instance_id: str,
        reserved_at: str,
        reason: str,
        observation: Mapping[str, Any] | None = None,
    ) -> None:
        """Pause uncertain work and retain its bounded screen evidence."""
        current = _iso(_now())
        message = f"Needs operator review: {reason}"[:500]
        with connect(self.db_path) as db:
            updated = db.execute(
                """UPDATE rotation_queue SET status='paused',last_error=?,
                   reserved_at=NULL,lease_expires_at=NULL,updated_at=?
                   WHERE id=? AND status='reserved' AND reserved_at=?""",
                (message, current, item_id, reserved_at),
            )
            if updated.rowcount and observation is not None:
                state = str(observation.get("state", "unknown"))[:80]
                confidence = observation.get("confidence", 0.0)
                try:
                    confidence = float(confidence)
                except (TypeError, ValueError):
                    confidence = 0.0
                confidence = min(1.0, max(0.0, confidence))
                evidence = json.dumps(observation, ensure_ascii=False, separators=(",", ":"))
                if len(evidence) > 20000:
                    evidence = evidence[:20000]
                db.execute(
                    """INSERT INTO rotation_observations
                       (id,queue_item_id,instance_id,observed_at,state,confidence,reason,evidence_json)
                       VALUES(?,?,?,?,?,?,?,?)""",
                    (str(uuid4()), item_id, instance_id, current, state,
                     confidence, message, evidence),
                )

    def _record_failure(self, item_id: str, reserved_at: str, error: Exception) -> None:
        """Back off failed work and pause it after a bounded number of attempts."""
        current_dt = _now()
        current = _iso(current_dt)
        message = f"{type(error).__name__}: {error}"[:500]
        with connect(self.db_path) as db:
            row = db.execute(
                """SELECT attempt_count FROM rotation_queue
                   WHERE id=? AND status='reserved' AND reserved_at=?""",
                (item_id, reserved_at),
            ).fetchone()
            if row is None:
                return
            attempts = int(row["attempt_count"]) + 1
            if attempts >= MAX_TASK_ATTEMPTS:
                state = "paused"
                due_at = current
            else:
                state = "queued"
                delay = min(RETRY_BASE_SECONDS * (2 ** (attempts - 1)), RETRY_MAX_SECONDS)
                due_at = _iso(current_dt + timedelta(seconds=delay))
            db.execute(
                """UPDATE rotation_queue SET status=?,attempt_count=?,last_error=?,
                   due_at=?,reserved_at=NULL,lease_expires_at=NULL,updated_at=?
                   WHERE id=? AND status='reserved' AND reserved_at=?""",
                (state, attempts, message, due_at, current, item_id, reserved_at),
            )

    def _release(self, item_id: str, state: str, reserved_at: str) -> None:
        current = _iso(_now())
        with connect(self.db_path) as db:
            db.execute(
                """UPDATE rotation_queue SET status=?,reserved_at=NULL,
                   lease_expires_at=NULL,updated_at=?
                   WHERE id=? AND status='reserved' AND reserved_at=?""",
                (state, current, item_id, reserved_at),
            )
