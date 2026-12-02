import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.database import connect, initialize_database
from app.providers import ProviderCapabilities, ProviderInstance, ProviderRegistry
from app.rotation_worker import RotationWorker


class FakeProvider:
    name = "fake"
    capabilities = ProviderCapabilities(
        persistent_instances=True, start_stop=True, snapshots=False,
        maximum_instances=500,
    )

    def __init__(self):
        self.states = {"external-1": "running"}
        self.started = []
        self.stopped = []
        self.fail_stop = False

    def provision(self, *, name, region=None):
        self.states["external-1"] = "stopped"
        return ProviderInstance(self.name, "external-1", "stopped", region)

    def start(self, external_id):
        self.states[external_id] = "running"
        self.started.append(external_id)
        return ProviderInstance(self.name, external_id, "running")

    def stop(self, external_id):
        if self.fail_stop:
            raise RuntimeError("provider stop failed")
        self.states[external_id] = "stopped"
        self.stopped.append(external_id)
        return ProviderInstance(self.name, external_id, "stopped")

    def get_instance(self, external_id):
        return ProviderInstance(
            self.name, external_id, self.states[external_id]
        )


class RotationWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "monkey.sqlite3"
        initialize_database(self.db_path)
        self.provider = FakeProvider()
        self.registry = ProviderRegistry()
        self.registry.register(self.provider)
        current = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as db:
            db.execute(
                """INSERT INTO accounts(id,label,status,created_at,updated_at)
                   VALUES('account-1','Test account','active',?,?)""",
                (current, current),
            )
            db.execute(
                """INSERT INTO android_instances
                   (id,name,status,created_at,updated_at,runtime_seen_at,runtime_verified_at)
                   VALUES('instance-1','Test emulator','offline',?,?,NULL,?)""",
                (current, current, current),
            )
            db.execute(
                """INSERT INTO provider_resources
                   (instance_id,provider_name,external_id,provider_state,simulated,created_at,updated_at)
                   VALUES('instance-1','fake','external-1','stopped',0,?,?)""",
                (current, current),
            )
            db.execute(
                """INSERT INTO assignments(id,account_id,instance_id,assigned_at)
                   VALUES('assignment-1','account-1','instance-1',?)""",
                (current,),
            )
            db.execute(
                """INSERT INTO rotation_queue
                   (id,account_id,instance_id,task_type,priority,status,due_at,created_at,updated_at)
                   VALUES('task-1','account-1','instance-1','daily',8,'queued',?,?,?)""",
                (current, current, current),
            )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_task_handler_receives_account_progression_settings(self):
        current = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as db:
            db.execute(
                """UPDATE android_instances SET status='online',
                   runtime_seen_at=?,runtime_verified_at=? WHERE id='instance-1'""",
                (current, current),
            )
            db.execute(
                "UPDATE provider_resources SET provider_state='running' WHERE instance_id='instance-1'"
            )
            db.execute(
                """UPDATE accounts SET daily_enabled=1,nest_goal_enabled=1,
                   nest_target=48,queen_level=15,queen_target=24 WHERE id='account-1'"""
            )
        observed = {}
        def handler(task, _provider, _external_id):
            observed.update(task)
            return {"status": "completed"}
        worker = RotationWorker(
            self.registry, {"daily": handler}, db_path=self.db_path,
        )
        completed, failed = worker.execute_ready_tasks()
        self.assertEqual(completed, ["task-1"])
        self.assertEqual(failed, [])
        self.assertEqual(observed["nest_goal_enabled"], 1)
        self.assertEqual(observed["nest_target"], 48)
        self.assertEqual(observed["queen_level"], 15)
        self.assertEqual(observed["queen_target"], 24)

    def test_executes_independent_instances_concurrently(self):
        current = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as db:
            db.execute(
                "UPDATE android_instances SET status='online', runtime_seen_at=?, runtime_verified_at=? WHERE id='instance-1'",
                (current, current),
            )
            db.execute(
                "UPDATE provider_resources SET provider_state='running' WHERE instance_id='instance-1'"
            )
            self.provider.states["external-1"] = "running"
            for index in (2, 3):
                account_id = f"account-{index}"
                instance_id = f"instance-{index}"
                external_id = f"external-{index}"
                db.execute(
                    """INSERT INTO accounts(id,label,status,created_at,updated_at)
                       VALUES(?,?,'active',?,?)""",
                    (account_id, account_id, current, current),
                )
                db.execute(
                    """INSERT INTO android_instances
                       (id,name,status,created_at,updated_at,runtime_seen_at,runtime_verified_at)
                       VALUES(?,?,'online',?,?,?,?)""",
                    (instance_id, instance_id, current, current, current, current),
                )
                db.execute(
                    """INSERT INTO provider_resources
                       (instance_id,provider_name,external_id,provider_state,simulated,created_at,updated_at)
                       VALUES(?,'fake',?,'running',0,?,?)""",
                    (instance_id, external_id, current, current),
                )
                db.execute(
                    """INSERT INTO assignments(id,account_id,instance_id,assigned_at)
                       VALUES(?,?,?,?)""",
                    (f"assignment-{index}", account_id, instance_id, current),
                )
                db.execute(
                    """INSERT INTO rotation_queue
                       (id,account_id,instance_id,task_type,priority,status,due_at,created_at,updated_at)
                       VALUES(?,?,?,'daily',8,'queued',?,?,?)""",
                    (f"task-{index}", account_id, instance_id, current, current, current),
                )
                self.provider.states[external_id] = "running"

        lock = threading.Lock()
        active = 0
        peak = 0

        def handler(*_):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.08)
            with lock:
                active -= 1

        worker = RotationWorker(
            self.registry, {"daily": handler}, db_path=self.db_path,
            max_concurrent=3,
        )
        completed, failed = worker.execute_ready_tasks()
        self.assertEqual(len(completed), 3)
        self.assertEqual(failed, [])
        self.assertGreaterEqual(peak, 2)

    def test_stale_online_record_is_reconciled_before_restarting_stopped_provider(self):
        old = "2000-01-01T00:00:00+00:00"
        with connect(self.db_path) as db:
            db.execute(
                """UPDATE android_instances SET status='online',
                   runtime_seen_at=?,runtime_verified_at=? WHERE id='instance-1'""",
                (old, old),
            )
            db.execute(
                "UPDATE provider_resources SET provider_state='running' WHERE instance_id='instance-1'"
            )
        # The provider stopped outside Monkey Bot while the database retained
        # an old online flag and stale cached provider state.
        self.provider.states["external-1"] = "stopped"
        worker = RotationWorker(
            self.registry, {"daily": lambda *_: None}, db_path=self.db_path
        )
        self.assertEqual(worker.start_due_environments(), ["instance-1"])
        self.assertEqual(self.provider.started, ["external-1"])
        with connect(self.db_path) as db:
            row = db.execute(
                """SELECT i.status,i.runtime_seen_at,p.provider_state
                   FROM android_instances i JOIN provider_resources p
                   ON p.instance_id=i.id WHERE i.id='instance-1'"""
            ).fetchone()
        self.assertEqual(row["status"], "offline")
        self.assertIsNone(row["runtime_seen_at"])
        self.assertEqual(row["provider_state"], "running")

    def test_stale_online_record_with_running_provider_waits_for_android_checkin(self):
        old = "2000-01-01T00:00:00+00:00"
        with connect(self.db_path) as db:
            db.execute("UPDATE android_instances SET status=?, runtime_seen_at=?, runtime_verified_at=? WHERE id=?", ("online", old, old, "instance-1"))
            db.execute("UPDATE provider_resources SET provider_state=? WHERE instance_id=?", ("running", "instance-1"))
        self.provider.states["external-1"] = "running"
        worker = RotationWorker(self.registry, {"daily": lambda *_: None}, db_path=self.db_path)
        self.assertEqual(worker.start_due_environments(), [])
        self.assertEqual(self.provider.started, [])
        with connect(self.db_path) as db:
            row = db.execute("SELECT i.status,i.runtime_seen_at,p.provider_state FROM android_instances i JOIN provider_resources p ON p.instance_id=i.id WHERE i.id=?", ("instance-1",)).fetchone()
        self.assertEqual(row["status"], "offline")
        self.assertIsNone(row["runtime_seen_at"])
        self.assertEqual(row["provider_state"], "running")
    def test_stale_online_record_is_preserved_when_provider_cannot_be_inspected(self):
        class UnreachableProvider(FakeProvider):
            def get_instance(self, external_id):
                raise RuntimeError("provider API unavailable")

        provider = UnreachableProvider()
        registry = ProviderRegistry()
        registry.register(provider)
        old = "2000-01-01T00:00:00+00:00"
        with connect(self.db_path) as db:
            db.execute("UPDATE android_instances SET status=?, runtime_seen_at=?, runtime_verified_at=? WHERE id=?", ("online", old, old, "instance-1"))
            db.execute("UPDATE provider_resources SET provider_state=? WHERE instance_id=?", ("running", "instance-1"))
        worker = RotationWorker(registry, {"daily": lambda *_: None}, db_path=self.db_path)
        self.assertEqual(worker.start_due_environments(), [])
        with connect(self.db_path) as db:
            row = db.execute("SELECT i.status,i.runtime_seen_at,p.provider_state FROM android_instances i JOIN provider_resources p ON p.instance_id=i.id WHERE i.id=?", ("instance-1",)).fetchone()
        self.assertEqual(row["status"], "online")
        self.assertEqual(row["runtime_seen_at"], old)
        self.assertEqual(row["provider_state"], "running")
    def test_starts_due_persistent_instance_but_does_not_claim_android_is_online(self):
        worker = RotationWorker(
            self.registry, {"daily": lambda *_: None}, db_path=self.db_path
        )
        started = worker.start_due_environments()
        self.assertEqual(started, ["instance-1"])
        self.assertEqual(self.provider.started, ["external-1"])
        with connect(self.db_path) as db:
            row = db.execute(
                """SELECT i.status,i.runtime_seen_at,p.provider_state
                   FROM android_instances i JOIN provider_resources p
                   ON p.instance_id=i.id WHERE i.id='instance-1'"""
            ).fetchone()
        self.assertEqual(row["status"], "offline")
        self.assertIsNone(row["runtime_seen_at"])
        self.assertEqual(row["provider_state"], "running")

    def test_executes_only_fresh_verified_online_work_then_stops_instance(self):
        current = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as db:
            db.execute(
                """UPDATE android_instances SET status='online',
                   runtime_seen_at=?,runtime_verified_at=? WHERE id='instance-1'""",
                (current, current),
            )
            db.execute(
                "UPDATE provider_resources SET provider_state='running' WHERE instance_id='instance-1'"
            )
        calls = []

        def daily_handler(task, provider, external_id):
            calls.append((task["id"], provider.name, external_id))
            return {"ok": True}

        worker = RotationWorker(
            self.registry, {"daily": daily_handler}, db_path=self.db_path
        )
        completed, failed = worker.execute_ready_tasks()
        self.assertEqual(completed, ["task-1"])
        self.assertEqual(failed, [])
        self.assertEqual(calls, [("task-1", "fake", "external-1")])
        self.assertEqual(self.provider.stopped, ["external-1"])
        with connect(self.db_path) as db:
            task = db.execute(
                "SELECT status,lease_expires_at FROM rotation_queue WHERE id='task-1'"
            ).fetchone()
            instance = db.execute(
                "SELECT status,runtime_seen_at FROM android_instances WHERE id='instance-1'"
            ).fetchone()
        self.assertEqual(task["status"], "completed")
        self.assertIsNone(task["lease_expires_at"])
        self.assertEqual(instance["status"], "offline")
        self.assertIsNone(instance["runtime_seen_at"])

    def test_successful_task_keeps_instance_running_when_configured(self):
        current = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as db:
            db.execute(
                """UPDATE android_instances SET status='online',
                   runtime_seen_at=?,runtime_verified_at=? WHERE id='instance-1'""",
                (current, current),
            )
            db.execute(
                "UPDATE provider_resources SET provider_state='running' WHERE instance_id='instance-1'"
            )
        worker = RotationWorker(
            self.registry, {"daily": lambda *_: None}, db_path=self.db_path,
            stop_after_task=False,
        )
        completed, failed = worker.execute_ready_tasks()
        self.assertEqual(completed, ["task-1"])
        self.assertEqual(failed, [])
        self.assertEqual(self.provider.stopped, [])
        with connect(self.db_path) as db:
            instance = db.execute(
                "SELECT status,runtime_seen_at FROM android_instances WHERE id='instance-1'"
            ).fetchone()
            task = db.execute(
                "SELECT status FROM rotation_queue WHERE id='task-1'"
            ).fetchone()
        self.assertEqual(instance["status"], "online")
        self.assertEqual(instance["runtime_seen_at"], current)
        self.assertEqual(task["status"], "completed")

    def test_booting_provider_runtimes_consume_capacity_before_android_checkin(self):
        current = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as db:
            for index in range(10):
                instance_id = f"booting-{index}"
                db.execute(
                    """INSERT INTO android_instances
                       (id,name,status,created_at,updated_at)
                       VALUES(?,?,'offline',?,?)""",
                    (instance_id, instance_id, current, current),
                )
                db.execute(
                    """INSERT INTO provider_resources
                       (instance_id,provider_name,external_id,provider_state,
                        simulated,created_at,updated_at)
                       VALUES(?,?,?,'running',0,?,?)""",
                    (instance_id, "fake", f"external-{index + 2}", current, current),
                )
        worker = RotationWorker(
            self.registry, {"daily": lambda *_: None}, db_path=self.db_path,
            max_concurrent=10,
        )
        self.assertEqual(worker.start_due_environments(), [])
        self.assertEqual(self.provider.started, [])

    def test_multiple_due_tasks_wake_one_instance_only_once(self):
        current = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as db:
            db.execute(
                """INSERT INTO rotation_queue
                   (id,account_id,instance_id,task_type,priority,status,due_at,created_at,updated_at)
                   VALUES('task-2','account-1','instance-1','rally',7,'queued',?,?,?)""",
                (current, current, current),
            )
        worker = RotationWorker(
            self.registry,
            {"daily": lambda *_: None, "rally": lambda *_: None},
            db_path=self.db_path,
        )
        self.assertEqual(worker.start_due_environments(), ["instance-1"])
        self.assertEqual(self.provider.started, ["external-1"])

    def test_only_one_task_per_instance_is_reserved_in_a_worker_tick(self):
        current = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as db:
            db.execute(
                """UPDATE android_instances SET status='online',
                   runtime_seen_at=?,runtime_verified_at=? WHERE id='instance-1'""",
                (current, current),
            )
            db.execute(
                "UPDATE provider_resources SET provider_state='running' WHERE instance_id='instance-1'"
            )
            db.execute(
                """INSERT INTO rotation_queue
                   (id,account_id,instance_id,task_type,priority,status,due_at,created_at,updated_at)
                   VALUES('task-2','account-1','instance-1','rally',7,'queued',?,?,?)""",
                (current, current, current),
            )
        calls = []

        def handler(task, provider, external_id):
            calls.append(task["id"])
            return {"ok": True}

        worker = RotationWorker(
            self.registry, {"daily": handler, "rally": handler},
            db_path=self.db_path,
        )
        completed, failed = worker.execute_ready_tasks()
        self.assertEqual(len(completed), 1)
        self.assertEqual(failed, [])
        self.assertEqual(len(calls), 1)
        with connect(self.db_path) as db:
            states = {
                row["id"]: row["status"]
                for row in db.execute(
                    "SELECT id,status FROM rotation_queue WHERE id IN ('task-1','task-2')"
                ).fetchall()
            }
        self.assertEqual(sorted(states.values()), ["completed", "queued"])
        self.assertEqual(self.provider.stopped, ["external-1"])

    def test_unverified_or_stale_instance_is_never_dispatched(self):
        old = "2000-01-01T00:00:00+00:00"
        with connect(self.db_path) as db:
            db.execute(
                """UPDATE android_instances SET status='online',
                   runtime_seen_at=?,runtime_verified_at=NULL WHERE id='instance-1'""",
                (old,),
            )
            db.execute(
                "UPDATE provider_resources SET provider_state='running' WHERE instance_id='instance-1'"
            )
        worker = RotationWorker(
            self.registry, {"daily": lambda *_: self.fail("must not run")},
            db_path=self.db_path,
        )
        self.assertEqual(worker.execute_ready_tasks(), ([], []))
        with connect(self.db_path) as db:
            status = db.execute(
                "SELECT status FROM rotation_queue WHERE id='task-1'"
            ).fetchone()[0]
        self.assertEqual(status, "queued")

    def test_provider_stopped_after_reservation_blocks_handler_dispatch(self):
        current = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as db:
            db.execute(
                """UPDATE android_instances SET status='online',
                   runtime_seen_at=?,runtime_verified_at=? WHERE id='instance-1'""",
                (current, current),
            )
            db.execute(
                "UPDATE provider_resources SET provider_state='running' WHERE instance_id='instance-1'"
            )
        # Simulate the host stopping after the queue is eligible but before
        # the worker reaches the task handler.
        self.provider.states["external-1"] = "stopped"
        calls = []
        worker = RotationWorker(
            self.registry,
            {"daily": lambda *_: calls.append("must-not-run")},
            db_path=self.db_path,
        )
        completed, failed = worker.execute_ready_tasks()
        self.assertEqual(completed, [])
        self.assertEqual(failed, ["task-1"])
        self.assertEqual(calls, [])
        with connect(self.db_path) as db:
            status = db.execute(
                "SELECT status FROM rotation_queue WHERE id='task-1'"
            ).fetchone()[0]
        self.assertEqual(status, "queued")

    def test_handler_failure_requeues_and_stops_environment(self):
        current = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as db:
            db.execute(
                """UPDATE android_instances SET status='online',
                   runtime_seen_at=?,runtime_verified_at=? WHERE id='instance-1'""",
                (current, current),
            )
            db.execute(
                "UPDATE provider_resources SET provider_state='running' WHERE instance_id='instance-1'"
            )

        def broken_handler(*_):
            raise RuntimeError("automation failed safely")

        worker = RotationWorker(
            self.registry, {"daily": broken_handler}, db_path=self.db_path
        )
        completed, failed = worker.execute_ready_tasks()
        self.assertEqual(completed, [])
        self.assertEqual(failed, ["task-1"])
        self.assertEqual(self.provider.stopped, ["external-1"])
        with connect(self.db_path) as db:
            self.assertEqual(
                db.execute("SELECT status FROM rotation_queue WHERE id='task-1'").fetchone()[0],
                "queued",
            )

    def test_failed_task_records_error_and_exponential_retry_delay(self):
        current = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as db:
            db.execute(
                """UPDATE android_instances SET status='online',
                   runtime_seen_at=?,runtime_verified_at=? WHERE id='instance-1'""",
                (current, current),
            )
            db.execute(
                "UPDATE provider_resources SET provider_state='running' WHERE instance_id='instance-1'"
            )
        worker = RotationWorker(
            self.registry,
            {"daily": lambda *_: (_ for _ in ()).throw(RuntimeError("screen not recognized"))},
            db_path=self.db_path,
        )
        _, failed = worker.execute_ready_tasks()
        self.assertEqual(failed, ["task-1"])
        with connect(self.db_path) as db:
            row = db.execute(
                "SELECT status,attempt_count,last_error,due_at FROM rotation_queue WHERE id='task-1'"
            ).fetchone()
        self.assertEqual(row["status"], "queued")
        self.assertEqual(row["attempt_count"], 1)
        self.assertIn("screen not recognized", row["last_error"])
        self.assertGreater(
            datetime.fromisoformat(row["due_at"]),
            datetime.now(timezone.utc) + timedelta(minutes=14),
        )

    def test_fifth_failure_pauses_task_for_operator_review(self):
        current = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as db:
            db.execute(
                """UPDATE android_instances SET status='online',
                   runtime_seen_at=?,runtime_verified_at=? WHERE id='instance-1'""",
                (current, current),
            )
            db.execute(
                "UPDATE provider_resources SET provider_state='running' WHERE instance_id='instance-1'"
            )
            db.execute(
                "UPDATE rotation_queue SET attempt_count=4 WHERE id='task-1'"
            )
        worker = RotationWorker(
            self.registry,
            {"daily": lambda *_: (_ for _ in ()).throw(RuntimeError("repeated failure"))},
            db_path=self.db_path,
        )
        _, failed = worker.execute_ready_tasks()
        self.assertEqual(failed, ["task-1"])
        with connect(self.db_path) as db:
            row = db.execute(
                "SELECT status,attempt_count,last_error FROM rotation_queue WHERE id='task-1'"
            ).fetchone()
        self.assertEqual(row["status"], "paused")
        self.assertEqual(row["attempt_count"], 5)
        self.assertIn("repeated failure", row["last_error"])

    def test_cleanup_failure_does_not_requeue_completed_game_action(self):
        current = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as db:
            db.execute(
                """UPDATE android_instances SET status='online',
                   runtime_seen_at=?,runtime_verified_at=? WHERE id='instance-1'""",
                (current, current),
            )
            db.execute(
                "UPDATE provider_resources SET provider_state='running' WHERE instance_id='instance-1'"
            )
        self.provider.fail_stop = True
        worker = RotationWorker(
            self.registry, {"daily": lambda *_: {"ok": True}},
            db_path=self.db_path,
        )
        completed, failed = worker.execute_ready_tasks()
        self.assertEqual(completed, ["task-1"])
        self.assertEqual(failed, [])
        self.assertEqual(worker.cleanup_failures, ["instance-1"])
        with connect(self.db_path) as db:
            task = db.execute(
                "SELECT status FROM rotation_queue WHERE id='task-1'"
            ).fetchone()
            instance = db.execute(
                "SELECT status FROM android_instances WHERE id='instance-1'"
            ).fetchone()
        self.assertEqual(task["status"], "completed")
        self.assertEqual(instance["status"], "error")

    def test_long_running_handler_renews_its_task_lease(self):
        current = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as db:
            db.execute("UPDATE android_instances SET status=?,runtime_seen_at=?,runtime_verified_at=? WHERE id=?", ("online", current, current, "instance-1"))
            db.execute("UPDATE provider_resources SET provider_state=? WHERE instance_id=?", ("running", "instance-1"))
        observed = {}
        def slow_handler(task, provider, external_id):
            with connect(self.db_path) as db:
                observed["before"] = db.execute("SELECT lease_expires_at FROM rotation_queue WHERE id=?", (task["id"],)).fetchone()[0]
            time.sleep(0.08)
            with connect(self.db_path) as db:
                observed["after"] = db.execute("SELECT lease_expires_at FROM rotation_queue WHERE id=?", (task["id"],)).fetchone()[0]
        worker = RotationWorker(self.registry, {"daily": slow_handler}, db_path=self.db_path, lease_renew_interval_seconds=0.02)
        completed, failed = worker.execute_ready_tasks()
        self.assertEqual(completed, ["task-1"])
        self.assertEqual(failed, [])
        self.assertGreater(observed["after"], observed["before"])
    def test_recovers_legacy_reserved_task_without_lease_expiry(self):
        current = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as db:
            db.execute(
                """UPDATE rotation_queue SET status='reserved',reserved_at=?,
                   lease_expires_at=NULL WHERE id='task-1'""",
                (current,),
            )
        worker = RotationWorker(
            self.registry, {"daily": lambda *_: None}, db_path=self.db_path
        )
        self.assertEqual(worker.execute_ready_tasks(), ([], []))
        with connect(self.db_path) as db:
            task = db.execute(
                "SELECT status,reserved_at,lease_expires_at FROM rotation_queue WHERE id='task-1'"
            ).fetchone()
        self.assertEqual(task["status"], "queued")
        self.assertIsNone(task["reserved_at"])
        self.assertIsNone(task["lease_expires_at"])

    def test_old_worker_cannot_release_a_newer_reservation(self):
        current = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as db:
            db.execute(
                "UPDATE rotation_queue SET status='reserved',reserved_at=?,lease_expires_at=? WHERE id='task-1'",
                (current, current),
            )
        worker = RotationWorker(self.registry, {"daily": lambda *_: None}, db_path=self.db_path)
        worker._release("task-1", "completed", "older-reservation-token")
        with connect(self.db_path) as db:
            task = db.execute(
                "SELECT status,reserved_at FROM rotation_queue WHERE id='task-1'"
            ).fetchone()
        self.assertEqual(task["status"], "reserved")
        self.assertEqual(task["reserved_at"], current)

    def test_accepts_160_concurrent_sessions_and_rejects_above_limit(self):
        worker = RotationWorker(self.registry, db_path=self.db_path, max_concurrent=160)
        self.assertEqual(worker.max_concurrent, 160)
        with self.assertRaises(ValueError):
            RotationWorker(self.registry, db_path=self.db_path, max_concurrent=161)

    def test_handler_can_pause_for_operator_review_without_retrying_blindly(self):
        current = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as db:
            db.execute(
                """UPDATE android_instances SET status='online',
                   runtime_seen_at=?,runtime_verified_at=? WHERE id='instance-1'""",
                (current, current),
            )
            db.execute(
                "UPDATE provider_resources SET provider_state='running' WHERE instance_id='instance-1'"
            )
        worker = RotationWorker(
            self.registry,
            {"daily": lambda *_: {
                "status": "needs_review",
                "reason": "The game screen did not match a verified signature",
                "observation": {
                    "state": "unknown",
                    "confidence": 0.0,
                    "text_labels": ["Unexpected popup", "Try again"],
                },
            }},
            db_path=self.db_path,
        )
        completed, not_completed = worker.execute_ready_tasks()
        self.assertEqual(completed, [])
        self.assertEqual(not_completed, ["task-1"])
        with connect(self.db_path) as db:
            row = db.execute(
                "SELECT status,attempt_count,last_error,reserved_at FROM rotation_queue WHERE id='task-1'"
            ).fetchone()
        self.assertEqual(row["status"], "paused")
        self.assertEqual(row["attempt_count"], 0)
        self.assertIn("verified signature", row["last_error"])
        self.assertIsNone(row["reserved_at"])
        with connect(self.db_path) as db:
            observation = db.execute(
                """SELECT state,confidence,evidence_json FROM rotation_observations
                   WHERE queue_item_id='task-1'"""
            ).fetchone()
        self.assertEqual(observation["state"], "unknown")
        self.assertEqual(observation["confidence"], 0.0)
        self.assertIn("Unexpected popup", observation["evidence_json"])

    def test_handler_retry_outcome_uses_bounded_retry_policy(self):
        current = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as db:
            db.execute(
                """UPDATE android_instances SET status='online',
                   runtime_seen_at=?,runtime_verified_at=? WHERE id='instance-1'""",
                (current, current),
            )
            db.execute(
                "UPDATE provider_resources SET provider_state='running' WHERE instance_id='instance-1'"
            )
        worker = RotationWorker(
            self.registry,
            {"daily": lambda *_: {
                "status": "retry", "reason": "Temporary game loading timeout"
            }},
            db_path=self.db_path,
        )
        completed, not_completed = worker.execute_ready_tasks()
        self.assertEqual(completed, [])
        self.assertEqual(not_completed, ["task-1"])
        with connect(self.db_path) as db:
            row = db.execute(
                "SELECT status,attempt_count,last_error FROM rotation_queue WHERE id='task-1'"
            ).fetchone()
        self.assertEqual(row["status"], "queued")
        self.assertEqual(row["attempt_count"], 1)
        self.assertIn("Temporary game loading timeout", row["last_error"])


if __name__ == "__main__":
    unittest.main()
