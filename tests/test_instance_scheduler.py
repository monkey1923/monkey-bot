import tempfile
import unittest
from pathlib import Path

from app.instance_scheduler import HostCapacity, InstanceScheduler


class FakeClock:
    def __init__(self):
        self.value = 1_800_000_000.0

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class InstanceSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.clock = FakeClock()
        self.database = Path(self.tempdir.name) / "scheduler.sqlite3"
        self.scheduler = InstanceScheduler(
            self.database, active_limit=160, lease_seconds=30,
            heartbeat_timeout=60, clock=self.clock,
        )

    def test_500_profiles_are_queued_but_only_160_are_assigned(self):
        self.scheduler.register_host(
            HostCapacity("linux-1", "android", 1000, 1_000_000, 1_000_000, 500)
        )
        for index in range(500):
            self.scheduler.enqueue(f"nest-{index:03}", "android", 1, 256, 100)

        assignments = self.scheduler.schedule(limit=500)
        self.assertEqual(len(assignments), 160)
        snapshot = self.scheduler.snapshot()
        self.assertEqual(snapshot["states"]["starting"], 160)
        self.assertEqual(snapshot["states"]["queued"], 340)

    def test_scheduler_fairly_interleaves_workspaces(self):
        self.scheduler.register_host(
            HostCapacity("fair-host", "android", 16, 16384, 10000, 6)
        )
        for index in range(3):
            self.scheduler.enqueue(
                f"alpha-{index}", "android", workspace_id="workspace-alpha"
            )
            self.scheduler.enqueue(
                f"beta-{index}", "android", workspace_id="workspace-beta"
            )

        assignments = self.scheduler.schedule(limit=6, host_id="fair-host")
        ordered_ids = [item["instance_id"] for item in assignments]
        self.assertEqual(ordered_ids, [
            "alpha-0", "beta-0", "alpha-1", "beta-1", "alpha-2", "beta-2"
        ])

    def test_existing_scheduler_database_gets_workspace_column_additively(self):
        import sqlite3

        legacy_db = Path(self.tempdir.name) / "legacy-scheduler.sqlite3"
        with sqlite3.connect(legacy_db) as db:
            db.execute("""
                CREATE TABLE instance_profiles (
                    instance_id TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    cpu_slots INTEGER NOT NULL,
                    memory_mb INTEGER NOT NULL,
                    storage_mb INTEGER NOT NULL,
                    state TEXT NOT NULL,
                    host_id TEXT,
                    lease_token TEXT,
                    lease_expires REAL,
                    updated_at REAL NOT NULL,
                    last_error TEXT
                )
            """)
            db.execute("""
                INSERT INTO instance_profiles
                (instance_id,platform,cpu_slots,memory_mb,storage_mb,state,updated_at)
                VALUES ('legacy-profile','android',1,1024,0,'queued',1)
            """)

        migrated = InstanceScheduler(legacy_db, clock=self.clock)
        with migrated._connect() as db:
            row = db.execute(
                "SELECT workspace_id FROM instance_profiles WHERE instance_id='legacy-profile'"
            ).fetchone()
        self.assertEqual(row["workspace_id"], "default")
        self.assertEqual(migrated.snapshot()["queued_profiles"], 1)

    def test_profiles_leases_and_workspace_limits_survive_scheduler_reopen(self):
        self.scheduler.enqueue(
            "persistent-nest", "android", workspace_id="persistent-team"
        )
        self.scheduler.set_profile_paused("persistent-nest", True)
        self.scheduler.set_workspace_limits(
            "persistent-team", max_profiles=12, max_active=4
        )
        with self.scheduler._connect() as db:
            row = db.execute(
                "SELECT * FROM instance_profiles WHERE instance_id=?",
                ("persistent-nest",),
            ).fetchone()
        self.assertEqual(row["workspace_id"], "persistent-team")
        self.assertEqual(row["paused"], 1)

        reopened = InstanceScheduler(
            self.database, active_limit=160, lease_seconds=30,
            heartbeat_timeout=60, clock=self.clock,
        )
        snapshot = reopened.snapshot()
        self.assertEqual(snapshot["total_profiles"], 1)
        self.assertEqual(snapshot["paused_profiles"], 1)
        self.assertEqual(reopened.workspace_usage("persistent-team"), {
            "profiles": 1, "active": 0, "max_profiles": 12, "max_active": 4
        })
        # Reopening the coordinator must not silently unpause or duplicate it.
        self.assertFalse(reopened.retry_profile_now("persistent-nest"))
        self.assertEqual(reopened.snapshot()["total_profiles"], 1)

    def test_workspace_profile_quota_is_enforced(self):
        self.scheduler.set_workspace_limits("small-team", max_profiles=2)
        self.scheduler.enqueue("small-1", "android", workspace_id="small-team")
        self.scheduler.enqueue("small-2", "android", workspace_id="small-team")
        with self.assertRaisesRegex(ValueError, "workspace profile limit reached"):
            self.scheduler.enqueue("small-3", "android", workspace_id="small-team")
        # Other workspaces retain their own independent profile allowance.
        self.scheduler.enqueue("other-1", "android", workspace_id="other-team")
        self.assertEqual(self.scheduler.workspace_usage("small-team"), {
            "profiles": 2, "active": 0, "max_profiles": 2, "max_active": None
        })

    def test_existing_profile_cannot_be_reused_across_workspaces_or_platforms(self):
        self.scheduler.enqueue("shared-profile", "android", workspace_id="team-a")
        with self.assertRaisesRegex(ValueError, "another workspace"):
            self.scheduler.enqueue("shared-profile", "android", workspace_id="team-b")
        with self.assertRaisesRegex(ValueError, "platform does not match"):
            self.scheduler.enqueue("shared-profile", "ios", workspace_id="team-a")
        self.assertEqual(self.scheduler.profile_status("shared-profile", "team-a")["platform"], "android")
        self.assertIsNone(self.scheduler.profile_status("shared-profile", "team-b"))

    def test_workspace_active_quota_is_enforced_during_dispatch(self):
        self.scheduler.register_host(
            HostCapacity("quota-host", "android", 16, 16384, 10000, 8)
        )
        self.scheduler.set_workspace_limits("capped-team", max_active=1)
        for index in range(4):
            self.scheduler.enqueue(
                f"capped-{index}", "android", workspace_id="capped-team"
            )
        for index in range(2):
            self.scheduler.enqueue(
                f"uncapped-{index}", "android", workspace_id="uncapped-team"
            )

        assignments = self.scheduler.schedule(limit=6, host_id="quota-host")
        counts = {}
        for item in assignments:
            workspace = "capped-team" if item["instance_id"].startswith("capped-") else "uncapped-team"
            counts[workspace] = counts.get(workspace, 0) + 1
        self.assertEqual(counts.get("capped-team", 0), 1)
        self.assertEqual(counts.get("uncapped-team", 0), 2)
        self.assertEqual(self.scheduler.workspace_usage("capped-team")["active"], 1)

    def test_profile_capacity_is_unlimited_by_default(self):
        for index in range(750):
            self.scheduler.enqueue(f"capacity-{index:03}", "android")
        snapshot = self.scheduler.snapshot()
        self.assertEqual(snapshot["total_profiles"], 750)
        self.assertIsNone(snapshot["total_capacity_limit"])
        self.assertIsNone(snapshot["available_profile_slots"])

    def test_optional_total_capacity_limit_is_enforced(self):
        capped = InstanceScheduler(
            self.database, active_limit=3, total_capacity_limit=3, clock=self.clock
        )
        for index in range(3):
            capped.enqueue(f"limited-{index}", "android")
        snapshot = capped.snapshot()
        self.assertEqual(snapshot["total_profiles"], 3)
        self.assertEqual(snapshot["total_capacity_limit"], 3)
        self.assertEqual(snapshot["available_profile_slots"], 0)
        with self.assertRaisesRegex(ValueError, "fleet capacity reached"):
            capped.enqueue("limited-overflow", "android")
        capped.enqueue("limited-0", "android")
        self.assertEqual(capped.snapshot()["total_profiles"], 3)

    def test_custom_capacity_and_active_limit_validation(self):
        with self.assertRaises(ValueError):
            InstanceScheduler(self.database, active_limit=6, total_capacity_limit=5)
        small = InstanceScheduler(
            self.database, active_limit=2, total_capacity_limit=3, clock=self.clock
        )
        for index in range(3):
            small.enqueue(f"small-{index}", "android")
        with self.assertRaisesRegex(ValueError, "fleet capacity reached"):
            small.enqueue("small-overflow", "android")

    def test_paused_profile_is_not_scheduled_until_resumed(self):
        self.scheduler.register_host(
            HostCapacity("host-pause", "android", 8, 8192, 10000, 4)
        )
        self.scheduler.enqueue("nest-paused", "android", 1, 512, 100)
        self.assertTrue(self.scheduler.set_profile_paused("nest-paused", True))
        self.assertEqual(self.scheduler.schedule(host_id="host-pause"), [])
        guest = next(g for g in self.scheduler.snapshot()["guest_statuses"]
                     if g["instance_id"] == "nest-paused")
        self.assertTrue(guest["paused"])
        self.assertTrue(self.scheduler.set_profile_paused("nest-paused", False))
        self.assertEqual(
            self.scheduler.schedule(host_id="host-pause")[0]["instance_id"],
            "nest-paused",
        )

    def test_manual_retry_clears_cooldown_but_respects_pause(self):
        self.scheduler.register_host(
            HostCapacity("host-manual", "android", 8, 8192, 10000, 4)
        )
        self.scheduler.enqueue("nest-manual", "android", 1, 512, 100)
        assignment = self.scheduler.schedule(host_id="host-manual")[0]
        self.assertTrue(self.scheduler.release(
            "nest-manual", assignment["lease_token"], "launch failed",
            host_id="host-manual",
        ))
        self.assertTrue(self.scheduler.set_profile_paused("nest-manual", True))
        self.assertFalse(self.scheduler.retry_profile_now("nest-manual"))
        self.assertFalse(self.scheduler.schedule(host_id="host-manual"))
        self.assertTrue(self.scheduler.set_profile_paused("nest-manual", False))
        self.assertTrue(self.scheduler.retry_profile_now("nest-manual"))
        self.assertEqual(
            self.scheduler.schedule(host_id="host-manual")[0]["instance_id"],
            "nest-manual",
        )

    def test_failed_guest_uses_persistent_retry_cooldown(self):
        self.scheduler.register_host(
            HostCapacity("host-retry", "android", 8, 8192, 10000, 4)
        )
        self.scheduler.enqueue("nest-retry", "android", 1, 512, 100)
        first = self.scheduler.schedule(host_id="host-retry")[0]
        self.assertTrue(self.scheduler.release(
            "nest-retry", first["lease_token"], "launch failed: RuntimeError",
            host_id="host-retry",
        ))
        # The failed profile remains queued but cannot immediately hot-loop.
        self.assertEqual(self.scheduler.schedule(host_id="host-retry"), [])
        with self.scheduler._connect() as db:
            row = db.execute(
                "SELECT failure_count, retry_after FROM instance_profiles WHERE instance_id=?",
                ("nest-retry",),
            ).fetchone()
        self.assertEqual(row["failure_count"], 1)
        self.assertEqual(row["retry_after"], self.clock.value + 30)

        self.clock.advance(29)
        self.assertEqual(self.scheduler.schedule(host_id="host-retry"), [])
        self.clock.advance(1)
        second = self.scheduler.schedule(host_id="host-retry")[0]
        self.assertEqual(second["instance_id"], "nest-retry")

    def test_successful_stop_resets_retry_history(self):
        self.scheduler.register_host(
            HostCapacity("host-reset", "android", 8, 8192, 10000, 4)
        )
        self.scheduler.enqueue("nest-reset", "android", 1, 512, 100)
        assignment = self.scheduler.schedule(host_id="host-reset")[0]
        self.assertTrue(self.scheduler.release(
            "nest-reset", assignment["lease_token"], "startup failed",
            host_id="host-reset",
        ))
        self.clock.advance(30)
        assignment = self.scheduler.schedule(host_id="host-reset")[0]
        self.assertTrue(self.scheduler.acknowledge_started(
            "nest-reset", assignment["lease_token"], host_id="host-reset"
        ))
        self.assertTrue(self.scheduler.release(
            "nest-reset", assignment["lease_token"], None, host_id="host-reset"
        ))
        with self.scheduler._connect() as db:
            row = db.execute(
                "SELECT failure_count, retry_after FROM instance_profiles WHERE instance_id=?",
                ("nest-reset",),
            ).fetchone()
        self.assertEqual(row["failure_count"], 0)
        self.assertIsNone(row["retry_after"])

    def test_expired_startup_lease_is_quarantined_until_host_confirms_stop(self):
        self.scheduler.register_host(
            HostCapacity("host-expired", "android", 8, 8192, 10000, 4)
        )
        self.scheduler.enqueue("nest-expired", "android")
        assignment = self.scheduler.schedule(host_id="host-expired")[0]
        self.clock.advance(31)
        self.assertEqual(self.scheduler.reap_expired_leases(), 1)
        self.assertEqual(self.scheduler.schedule(host_id="host-expired"), [])
        guest = next(item for item in self.scheduler.snapshot()["guest_statuses"]
                     if item["instance_id"] == "nest-expired")
        self.assertEqual(guest["state"], "orphaned")
        self.assertEqual(guest["host_id"], "host-expired")
        self.assertTrue(self.scheduler.release(
            "nest-expired", assignment["lease_token"],
            "former host confirmed stopped", host_id="host-expired",
        ))
        self.scheduler.heartbeat("host-expired")
        # The expired host lease is deliberately fenced until the former
        # host agent confirms it has stopped managing the guest. A heartbeat
        # alone is not proof that the orphaned guest is safe to reuse.
        self.assertEqual(self.scheduler.schedule(host_id="host-expired"), [])
        self.assertTrue(self.scheduler.release(
            "nest-expired", assignment["lease_token"],
            "former host confirmed stopped", host_id="host-expired",
        ))
        retry = self.scheduler.schedule(host_id="host-expired")[0]
        self.assertEqual(retry["instance_id"], "nest-expired")


    def test_expired_starting_lease_is_not_requeued_without_stop_confirmation(self):
        self.scheduler.register_host(
            HostCapacity("phone-1", "android", 8, 8192, 10000, 4)
        )
        self.scheduler.enqueue("nest-a", "android", 1, 512, 100)
        assignment = self.scheduler.schedule()[0]
        self.clock.advance(31)
        self.assertEqual(self.scheduler.reap_expired_leases(), 1)
        self.assertFalse(self.scheduler.acknowledge_started(
            assignment["instance_id"], assignment["lease_token"]
        ))
        snapshot = self.scheduler.snapshot()
        self.assertEqual(snapshot["states"]["orphaned"], 1)
        self.assertEqual(snapshot["states"].get("queued", 0), 0)


    def test_running_instance_renews_lease_and_is_not_requeued(self):
        self.scheduler.register_host(
            HostCapacity("host-1", "android", 8, 8192, 10000, 4)
        )
        self.scheduler.enqueue("nest-live", "android", 1, 512, 100)
        assignment = self.scheduler.schedule()[0]
        self.assertTrue(self.scheduler.acknowledge_started(
            "nest-live", assignment["lease_token"]
        ))
        self.clock.advance(20)
        self.assertTrue(self.scheduler.renew_lease(
            "nest-live", assignment["lease_token"]
        ))
        self.clock.advance(20)
        self.assertEqual(self.scheduler.reap_expired_leases(), 0)
        self.assertEqual(self.scheduler.snapshot()["states"]["running"], 1)

    def test_running_lease_cannot_be_renewed_after_expiration(self):
        self.scheduler.register_host(
            HostCapacity("host-2", "android", 8, 8192, 10000, 4)
        )
        self.scheduler.enqueue("nest-expired", "android", 1, 512, 100)
        assignment = self.scheduler.schedule()[0]
        self.assertTrue(self.scheduler.acknowledge_started(
            "nest-expired", assignment["lease_token"]
        ))
        self.clock.advance(31)
        self.assertFalse(self.scheduler.renew_lease(
            "nest-expired", assignment["lease_token"]
        ))
        self.assertEqual(self.scheduler.reap_expired_leases(), 1)
        snapshot = self.scheduler.snapshot()
        self.assertEqual(snapshot["states"]["orphaned"], 1)
        # Expired running work remains reserved; a second host cannot claim it.
        self.scheduler.register_host(
            HostCapacity("host-3", "android", 8, 8192, 10000, 4)
        )
        self.scheduler.enqueue("nest-next", "android", 1, 512, 100)
        self.assertEqual(self.scheduler.schedule(host_id="host-3")[0]["instance_id"], "nest-next")
        # Only the original lease holder can release the orphan after stopping it.
        self.assertTrue(self.scheduler.release(
            "nest-expired", assignment["lease_token"], "old host confirmed stopped"
        ))
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)

    def test_lease_lifecycle_is_bound_to_assigned_host(self):
        self.scheduler.register_host(HostCapacity("owner", "android", 8, 8192, 10000, 4))
        self.scheduler.register_host(HostCapacity("other", "android", 8, 8192, 10000, 4))
        self.scheduler.enqueue("nest-owned", "android")
        assignment = self.scheduler.schedule(host_id="owner")[0]
        token = assignment["lease_token"]
        self.assertFalse(self.scheduler.acknowledge_started("nest-owned", token, host_id="other"))
        self.assertTrue(self.scheduler.acknowledge_started("nest-owned", token, host_id="owner"))
        self.assertFalse(self.scheduler.renew_lease("nest-owned", token, host_id="other"))
        self.assertFalse(self.scheduler.release("nest-owned", token, "wrong host", host_id="other"))
        self.assertTrue(self.scheduler.renew_lease("nest-owned", token, host_id="owner"))
        self.assertTrue(self.scheduler.release("nest-owned", token, host_id="owner"))

    def test_orphan_recovery_requires_explicit_stop_confirmation_and_matching_host(self):
        self.scheduler.register_host(HostCapacity("former-host", "android", 8, 8192, 10000, 4))
        self.scheduler.enqueue("nest-orphan", "android")
        assignment = self.scheduler.schedule(host_id="former-host")[0]
        self.assertTrue(self.scheduler.acknowledge_started(
            "nest-orphan", assignment["lease_token"], host_id="former-host"
        ))
        self.clock.advance(31)
        self.assertEqual(self.scheduler.reap_expired_leases(), 1)
        with self.assertRaises(ValueError):
            self.scheduler.recover_orphaned("nest-orphan", "former-host", False)
        self.assertFalse(self.scheduler.recover_orphaned(
            "nest-orphan", "different-host", True
        ))
        orphan_snapshot = self.scheduler.snapshot()
        self.assertEqual(orphan_snapshot["states"]["orphaned"], 1)
        self.assertEqual(orphan_snapshot["orphaned_instances"][0]["instance_id"], "nest-orphan")
        self.assertEqual(orphan_snapshot["orphaned_instances"][0]["host_id"], "former-host")
        orphan = orphan_snapshot["orphaned_instances"][0]
        self.assertEqual(orphan["former_host_health"], "online")
        self.assertEqual(orphan["former_host_heartbeat_age_seconds"], 31)
        self.assertEqual(orphan["quarantine_age_seconds"], 0)
        self.assertTrue(self.scheduler.recover_orphaned(
            "nest-orphan", "former-host", True
        ))
        snapshot = self.scheduler.snapshot()
        self.assertEqual(snapshot["states"]["queued"], 1)
        self.assertEqual(snapshot["states"].get("orphaned", 0), 0)

    def test_snapshot_reports_individual_guest_lifecycle_and_lease_details(self):
        self.scheduler.register_host(
            HostCapacity("status-host", "android", 8, 8192, 10000, 4)
        )
        self.scheduler.enqueue("guest-queued", "android")
        self.scheduler.enqueue("guest-running", "android")
        assignments = self.scheduler.schedule(limit=1, host_id="status-host")
        self.assertEqual(assignments[0]["instance_id"], "guest-queued")
        self.assertTrue(self.scheduler.acknowledge_started(
            "guest-queued", assignments[0]["lease_token"], host_id="status-host"
        ))
        # Requeue the first guest cleanly, then launch the second to exercise
        # the starting and running scheduler lifecycle independently.
        self.assertTrue(self.scheduler.release(
            "guest-queued", assignments[0]["lease_token"], host_id="status-host"
        ))
        self.scheduler.enqueue("guest-running", "android")
        assignment = self.scheduler.schedule(limit=1, host_id="status-host")[0]
        self.assertTrue(self.scheduler.acknowledge_started(
            "guest-running", assignment["lease_token"], host_id="status-host"
        ))
        self.clock.advance(31)
        self.assertEqual(self.scheduler.reap_expired_leases(), 1)
        snapshot = self.scheduler.snapshot()
        by_id = {guest["instance_id"]: guest for guest in snapshot["guest_statuses"]}
        self.assertEqual(by_id["guest-running"]["state"], "orphaned")
        self.assertEqual(by_id["guest-running"]["host_id"], "status-host")
        self.assertEqual(by_id["guest-running"]["lease_seconds_remaining"], 0)
        self.assertEqual(by_id["guest-queued"]["state"], "stopped")
        self.assertGreaterEqual(by_id["guest-running"]["state_age_seconds"], 0)

    def test_guest_health_observation_is_persisted_without_lease_secrets(self):
        self.scheduler.enqueue("health-guest", "android")
        self.assertTrue(self.scheduler.record_guest_health(
            "health-guest", "unresponsive", "ADB shell did not respond"
        ))
        self.clock.advance(12)
        guest = next(
            item for item in self.scheduler.snapshot()["guest_statuses"]
            if item["instance_id"] == "health-guest"
        )
        self.assertEqual(guest["runtime_health"], "unresponsive")
        self.assertEqual(guest["runtime_health_detail"], "ADB shell did not respond")
        self.assertEqual(guest["runtime_health_age_seconds"], 12)
        self.assertNotIn("lease_token", guest)
        with self.assertRaises(ValueError):
            self.scheduler.record_guest_health("health-guest", "secret-token")

    def test_snapshot_exposes_runtime_lifecycle_phases(self):
        self.scheduler.register_host(
            HostCapacity("phase-host", "android", 8, 8192, 10000, 4)
        )
        for guest_id in ("phase-queued", "phase-booting", "phase-healthy"):
            self.scheduler.enqueue(guest_id, "android")
        assignments = {
            item["instance_id"]: item
            for item in self.scheduler.schedule(limit=2, host_id="phase-host")
        }
        self.scheduler.record_guest_health(
            "phase-booting", "android_not_booted", "Boot is still in progress"
        )
        healthy_lease = assignments["phase-healthy"]
        self.assertTrue(self.scheduler.acknowledge_started(
            "phase-healthy", healthy_lease["lease_token"], host_id="phase-host"
        ))
        self.scheduler.record_guest_health("phase-healthy", "healthy")

        snapshot = self.scheduler.snapshot()
        phases = {
            item["instance_id"]: item["runtime_phase"]
            for item in snapshot["guest_statuses"]
        }
        self.assertEqual(phases["phase-queued"], "queued")
        self.assertEqual(phases["phase-booting"], "booting")
        self.assertEqual(phases["phase-healthy"], "healthy")
        self.assertEqual(snapshot["runtime_phase_summary"], {
            "queued": 1, "booting": 1, "healthy": 1,
        })

    def test_snapshot_summarizes_fleet_guest_health_and_staleness(self):
        for guest_id in ("health-good", "health-bad", "health-stale", "health-unchecked"):
            self.scheduler.enqueue(guest_id, "android")
        self.scheduler.record_guest_health("health-good", "healthy")
        self.scheduler.record_guest_health(
            "health-bad", "android_not_booted", "Android has not completed boot"
        )
        self.scheduler.record_guest_health("health-stale", "healthy")
        self.clock.advance(91)

        snapshot = self.scheduler.snapshot()
        summary = snapshot["guest_health_summary"]
        self.assertEqual(summary["total"], 4)
        self.assertEqual(summary["stale_after_seconds"], 90)
        self.assertEqual(summary["counts"], {
            "healthy": 0, "unhealthy": 0, "unchecked": 1, "stale": 3,
        })

        # A fresh check is classified independently from stale observations.
        self.scheduler.record_guest_health("health-good", "healthy")
        self.scheduler.record_guest_health("health-bad", "adb_unresponsive")
        refreshed = self.scheduler.snapshot()["guest_health_summary"]
        self.assertEqual(refreshed["counts"], {
            "healthy": 1, "unhealthy": 1, "unchecked": 1, "stale": 1,
        })

    def test_stale_host_is_not_scheduled(self):
        self.scheduler.register_host(
            HostCapacity("old-host", "android", 8, 8192, 10000, 4)
        )
        self.scheduler.enqueue("nest-a", "android")
        self.clock.advance(61)
        self.assertEqual(self.scheduler.schedule(), [])
        self.assertEqual(self.scheduler.snapshot()["states"]["queued"], 1)

    def test_blocked_host_is_never_scheduled_even_with_reported_capacity(self):
        self.scheduler.register_host(
            HostCapacity(
                "blocked-host", "android", 8, 8192, 10000, 4,
                readiness_status="blocked",
                readiness_blockers=("Android emulator prerequisites are missing.",),
            )
        )
        self.scheduler.enqueue("blocked-host-profile", "android")

        self.assertEqual(self.scheduler.schedule(host_id="blocked-host"), [])
        self.assertEqual(self.scheduler.schedule(), [])
        snapshot = self.scheduler.snapshot()
        self.assertEqual(snapshot["states"]["queued"], 1)
        blocked = next(item for item in snapshot["hosts"] if item["host_id"] == "blocked-host")
        self.assertEqual(blocked["readiness_status"], "blocked")
        self.assertEqual(
            blocked["readiness_blockers"],
            ["Android emulator prerequisites are missing."],
        )

    def test_snapshot_reports_fleet_capacity_and_host_health(self):
        self.scheduler.register_host(
            HostCapacity("host-live", "android", 8, 8192, 10000, 4)
        )
        self.scheduler.register_host(
            HostCapacity("host-stale", "android", 8, 8192, 10000, 4)
        )
        self.scheduler.enqueue("nest-a", "android")
        self.scheduler.enqueue("nest-b", "android")
        self.scheduler.schedule(limit=1, host_id="host-live")
        self.clock.advance(61)
        snapshot = self.scheduler.snapshot()
        self.assertEqual(snapshot["total_profiles"], 2)
        self.assertEqual(snapshot["active_profiles"], 1)
        self.assertEqual(snapshot["queued_profiles"], 1)
        self.assertEqual(snapshot["available_active_slots"], 159)
        self.assertEqual(snapshot["online_hosts"], 0)
        self.assertEqual(snapshot["offline_hosts"], 2)
        self.assertEqual(snapshot["hosts"][0]["health"], "offline")
        live = next(host for host in snapshot["hosts"] if host["host_id"] == "host-live")
        self.assertEqual(live["instances_used"], 1)
        self.assertEqual(live["cpu_used"], 1)
        self.assertEqual(live["memory_used"], 1024)
        self.assertEqual(live["cpu_available"], 7)
        self.assertEqual(live["memory_available_mb"], 7168)
        self.assertEqual(live["instance_slots_available"], 3)

    def test_active_instances_lists_only_running_valid_leases_on_fresh_hosts(self):
        self.scheduler.register_host(HostCapacity("host-a", "android", 8, 8192, 10000, 4))
        self.scheduler.enqueue("nest-running", "android")
        self.scheduler.enqueue("nest-starting", "android")
        assignments = self.scheduler.schedule(limit=2, host_id="host-a")
        running = next(item for item in assignments if item["instance_id"] == "nest-running")
        starting = next(item for item in assignments if item["instance_id"] == "nest-starting")
        self.assertTrue(self.scheduler.acknowledge_started(
            "nest-running", running["lease_token"], host_id="host-a"
        ))
        active = self.scheduler.active_instances()
        self.assertEqual([item["instance_id"] for item in active], ["nest-running"])
        self.assertEqual(active[0]["host_id"], "host-a")
        self.clock.advance(61)
        self.assertEqual(self.scheduler.active_instances(), [])

    def test_capacity_estimate_uses_lowest_resource_and_global_limits(self):
        self.scheduler.register_host(
            HostCapacity("estimate-host", "android", 8, 8192, 10000, 10)
        )
        self.scheduler.enqueue("already-running", "android", 2, 2048, 1000)
        assignment = self.scheduler.schedule(host_id="estimate-host")[0]
        self.assertTrue(self.scheduler.acknowledge_started(
            "already-running", assignment["lease_token"], host_id="estimate-host"
        ))
        estimate = self.scheduler.estimate_capacity(
            "android", cpu_slots=2, memory_mb=2048, storage_mb=1000
        )
        self.assertEqual(estimate["host_capacity_estimate"], 3)
        self.assertEqual(estimate["additional_guests_schedulable_estimate"], 3)
        self.assertTrue(estimate["is_estimate_only"])

    def test_capacity_estimate_excludes_offline_and_other_platform_hosts(self):
        self.scheduler.register_host(
            HostCapacity("linux-offline", "android", 8, 8192, 10000, 4)
        )
        self.scheduler.register_host(
            HostCapacity("ios-host", "ios", 8, 8192, 10000, 4)
        )
        self.clock.advance(61)
        estimate = self.scheduler.estimate_capacity("android")
        self.assertEqual(estimate["healthy_matching_hosts"], 0)
        self.assertEqual(estimate["additional_guests_schedulable_estimate"], 0)

    def test_host_lease_lookup_returns_only_unexpired_leases_for_that_host(self):
        self.scheduler.register_host(HostCapacity("host-a", "android", 8, 8192, 10000, 4))
        self.scheduler.register_host(HostCapacity("host-b", "android", 8, 8192, 10000, 4))
        self.scheduler.enqueue("nest-a", "android")
        self.scheduler.enqueue("nest-b", "android")
        assignment_a = self.scheduler.schedule(host_id="host-a")[0]
        assignment_b = self.scheduler.schedule(host_id="host-b")[0]
        self.assertTrue(self.scheduler.acknowledge_started(
            "nest-a", assignment_a["lease_token"], host_id="host-a"
        ))
        leases = self.scheduler.leases_for_host("host-a")
        self.assertEqual(len(leases), 1)
        self.assertEqual(leases[0]["instance_id"], "nest-a")
        self.assertEqual(leases[0]["state"], "running")
        self.assertEqual(leases[0]["lease_token"], assignment_a["lease_token"])
        self.assertNotEqual(leases[0]["lease_token"], assignment_b["lease_token"])
        self.assertEqual(self.scheduler.leases_for_host("host-b")[0]["instance_id"], "nest-b")
        self.clock.advance(31)
        self.assertEqual(self.scheduler.leases_for_host("host-a"), [])

    def test_active_limit_can_exceed_initial_160_and_stays_below_profile_capacity(self):
        expanded = InstanceScheduler(
            self.database, active_limit=240, total_capacity_limit=500,
            clock=self.clock,
        )
        snapshot = expanded.snapshot()
        self.assertEqual(snapshot["active_limit"], 240)
        self.assertEqual(snapshot["total_capacity_limit"], 500)
        self.assertEqual(snapshot["available_active_slots"], 240)
        self.assertEqual(snapshot["available_profile_slots"], 500)

    def test_active_limit_cannot_exceed_total_profile_capacity(self):
        with self.assertRaisesRegex(ValueError, "active_limit cannot exceed total_capacity_limit"):
            InstanceScheduler(
                self.database, active_limit=501, total_capacity_limit=500,
                clock=self.clock,
            )


    def test_lease_recovery_counters_persist_across_scheduler_reopen(self):
        self.scheduler.enqueue("recovery-nest", "android")
        self.scheduler.register_host(HostCapacity("recovery-host", "android", 4, 4096, 1000, 2))
        assignment = self.scheduler.schedule(host_id="recovery-host")[0]
        token = assignment["lease_token"]
        self.assertTrue(self.scheduler.set_lease_startup_time(
            "recovery-nest", token, self.clock()
        ))
        self.assertEqual(self.scheduler.record_lease_restart("recovery-nest", token), 1)
        reopened = InstanceScheduler(self.database, clock=self.clock)
        state = reopened.lease_recovery_state("recovery-nest", token)
        self.assertEqual(state["restart_attempts"], 1)
        self.assertEqual(state["startup_started_at"], self.clock())
        self.assertEqual(reopened.record_lease_restart("recovery-nest", token), 2)

    def test_lease_recovery_state_is_scoped_to_current_lease_token(self):
        self.scheduler.enqueue("token-nest", "android")
        self.scheduler.register_host(HostCapacity("token-host", "android", 4, 4096, 1000, 2))
        first = self.scheduler.schedule(host_id="token-host")[0]
        self.assertEqual(self.scheduler.record_lease_restart(
            "token-nest", first["lease_token"]), 1)
        self.assertEqual(self.scheduler.lease_recovery_state(
            "token-nest", "not-the-lease-token")["restart_attempts"], 0)


    def test_release_clears_persistent_recovery_metadata(self):
        self.scheduler.enqueue("cleanup-nest", "android")
        self.scheduler.register_host(HostCapacity("cleanup-host", "android", 4, 4096, 1000, 2))
        lease = self.scheduler.schedule(host_id="cleanup-host")[0]
        token = lease["lease_token"]
        self.assertEqual(self.scheduler.record_lease_restart("cleanup-nest", token), 1)
        self.assertTrue(self.scheduler.release("cleanup-nest", token, "guest failed", host_id="cleanup-host"))
        self.assertEqual(self.scheduler.lease_recovery_state("cleanup-nest", token)["restart_attempts"], 0)

    def test_expired_starting_lease_preserves_recovery_metadata_while_orphaned(self):
        self.scheduler.enqueue("expired-nest", "android")
        self.scheduler.register_host(HostCapacity("expired-host", "android", 4, 4096, 1000, 2))
        lease = self.scheduler.schedule(host_id="expired-host")[0]
        token = lease["lease_token"]
        self.assertEqual(self.scheduler.record_lease_restart("expired-nest", token), 1)
        self.clock.advance(self.scheduler.lease_seconds + 1)
        self.assertEqual(self.scheduler.reap_expired_leases(), 1)
        self.assertEqual(self.scheduler.lease_recovery_state("expired-nest", token)["restart_attempts"], 1)
        self.assertEqual(self.scheduler.snapshot()["states"]["orphaned"], 1)


    def test_scheduler_state_survives_reopen(self):
        self.scheduler.enqueue("nest-a", "android")
        reopened = InstanceScheduler(
            self.database, active_limit=160, clock=self.clock
        )
        self.assertEqual(reopened.snapshot()["states"]["queued"], 1)



    def test_schedule_automatically_quarantines_expired_starting_lease(self):
        self.scheduler.register_host(HostCapacity("reaper-host", "android", 8, 8192, 10000, 2))
        self.scheduler.enqueue("expired-start", "android")
        first = self.scheduler.schedule(host_id="reaper-host")[0]
        self.clock.advance(31)
        self.assertEqual(self.scheduler.schedule(host_id="reaper-host"), [])
        guest = next(item for item in self.scheduler.snapshot()["guest_statuses"]
                     if item["instance_id"] == "expired-start")
        self.assertEqual(guest["state"], "orphaned")
        self.assertEqual(guest["host_id"], "reaper-host")
        self.assertTrue(self.scheduler.release(
            "expired-start", first["lease_token"],
            "former host confirmed stopped", host_id="reaper-host",
        ))


    def test_schedule_orphans_expired_running_guest_before_capacity_check(self):
        self.scheduler.register_host(HostCapacity("reaper-host", "android", 8, 8192, 10000, 1))
        self.scheduler.enqueue("expired-running", "android")
        self.scheduler.enqueue("next-guest", "android")
        first = self.scheduler.schedule(host_id="reaper-host")[0]
        self.assertTrue(self.scheduler.acknowledge_started("expired-running", first["lease_token"], host_id="reaper-host"))
        self.clock.advance(31)
        self.assertEqual(self.scheduler.schedule(host_id="reaper-host"), [])
        snapshot = self.scheduler.snapshot()
        self.assertEqual(snapshot["states"]["orphaned"], 1)
        self.assertEqual(snapshot["states"]["queued"], 1)
        self.assertEqual(snapshot["orphaned_instances"][0]["instance_id"], "expired-running")

    def test_host_agent_ownership_is_exclusive_until_expiry(self):
        self.scheduler.register_host(
            HostCapacity("owned-host", "android", 8, 8192, 10000, 4)
        )
        self.assertTrue(self.scheduler.acquire_host_agent_ownership(
            "owned-host", "agent-one", ttl_seconds=10
        ))
        self.assertFalse(self.scheduler.acquire_host_agent_ownership(
            "owned-host", "agent-two", ttl_seconds=10
        ))
        self.assertTrue(self.scheduler.renew_host_agent_ownership(
            "owned-host", "agent-one", ttl_seconds=10
        ))
        self.clock.advance(11)
        self.assertFalse(self.scheduler.renew_host_agent_ownership(
            "owned-host", "agent-one", ttl_seconds=10
        ))
        self.assertTrue(self.scheduler.acquire_host_agent_ownership(
            "owned-host", "agent-two", ttl_seconds=10
        ))
        self.assertFalse(self.scheduler.release_host_agent_ownership(
            "owned-host", "agent-one"
        ))
        self.assertTrue(self.scheduler.release_host_agent_ownership(
            "owned-host", "agent-two"
        ))

    def test_host_agent_ownership_requires_registered_host_and_positive_ttl(self):
        self.assertFalse(self.scheduler.acquire_host_agent_ownership(
            "missing-host", "agent-one"
        ))
        with self.assertRaisesRegex(ValueError, "ttl must be positive"):
            self.scheduler.acquire_host_agent_ownership(
                "missing-host", "agent-one", ttl_seconds=0
            )

if __name__ == "__main__":
    unittest.main()
